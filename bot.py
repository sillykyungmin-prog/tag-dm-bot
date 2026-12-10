import asyncio
import io
import logging
import os

import asyncpg
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

from card_styles import minimal as render_minimal_card

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
DM_DELAY = float(os.getenv("DM_DELAY", "1.5"))          # DM 사이 간격(초)
SYNC_INTERVAL = int(os.getenv("SYNC_INTERVAL", "10"))   # 자동 점검 주기(분)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("tagbot")

intents = discord.Intents.default()
intents.members = True  # 개발자 포털에서 SERVER MEMBERS INTENT도 켜야 함


class TagBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.pool: asyncpg.Pool | None = None
        # {이 서버 id: {태그 서버 id: 역할 id}}
        self.tag_map: dict[int, dict[int, int]] = {}
        # 태그 로그 설정 {서버 id: {"equip": 장착 알림 채널 id|None, "release": 해제 알림 채널 id|None, "init": 기준 상태 기록 여부}}
        self.taglog: dict[int, dict] = {}
        # 현재 "이 서버 태그"를 달고 있는 멤버 {(서버 id, 유저 id): 태그 글자}
        self.tag_state: dict[tuple[int, int], str] = {}
        self.verifying: set[tuple[int, int]] = set()
        self.sending_guilds: set[int] = set()

    async def setup_hook(self):
        self.pool = await asyncpg.create_pool(DATABASE_URL)
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS tag_links (
                guild_id       BIGINT NOT NULL,
                tag_guild_id   BIGINT NOT NULL,
                tag_guild_name TEXT,
                role_id        BIGINT NOT NULL,
                PRIMARY KEY (guild_id, tag_guild_id)
            )
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS taglog_settings (
                guild_id    BIGINT PRIMARY KEY,
                channel_id  BIGINT,
                initialized BOOLEAN NOT NULL DEFAULT FALSE
            )
            """
        )
        # 장착/해제 채널 분리: 새 컬럼 추가 + 기존 단일 채널 설정을 양쪽으로 이전
        await self.pool.execute("ALTER TABLE taglog_settings ADD COLUMN IF NOT EXISTS equip_channel_id BIGINT")
        await self.pool.execute("ALTER TABLE taglog_settings ADD COLUMN IF NOT EXISTS release_channel_id BIGINT")
        await self.pool.execute(
            """
            UPDATE taglog_settings
               SET equip_channel_id = channel_id, release_channel_id = channel_id, channel_id = NULL
             WHERE channel_id IS NOT NULL
            """
        )
        await self.pool.execute(
            """
            CREATE TABLE IF NOT EXISTS tag_state (
                guild_id BIGINT NOT NULL,
                user_id  BIGINT NOT NULL,
                tag      TEXT   NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )

        for r in await self.pool.fetch("SELECT guild_id, tag_guild_id, role_id FROM tag_links"):
            self.tag_map.setdefault(r["guild_id"], {})[r["tag_guild_id"]] = r["role_id"]
        for r in await self.pool.fetch(
            "SELECT guild_id, equip_channel_id, release_channel_id, initialized FROM taglog_settings"
        ):
            self.taglog[r["guild_id"]] = {
                "equip": r["equip_channel_id"],
                "release": r["release_channel_id"],
                "init": r["initialized"],
            }
        for r in await self.pool.fetch("SELECT guild_id, user_id, tag FROM tag_state"):
            self.tag_state[(r["guild_id"], r["user_id"])] = r["tag"]
        log.info(
            "로드 완료: 태그-역할 %d서버, 태그로그 %d서버, 태그 상태 %d명",
            len(self.tag_map), len(self.taglog), len(self.tag_state),
        )

        await self.tree.sync()
        self.periodic_sweep.start()

    async def on_ready(self):
        log.info("로그인: %s (%s)", self.user, self.user.id)

    # ---------- 자동 부여/회수 + 태그 로그 트리거 ----------
    async def on_member_join(self, member: discord.Member):
        await handle_member(member)

    async def on_member_update(self, before: discord.Member, after: discord.Member):
        await handle_member(after, verify=True)

    async def on_user_update(self, before: discord.User, after: discord.User):
        for guild in self.guilds:
            member = guild.get_member(after.id)
            if member:
                await handle_member(member, verify=True)

    async def on_member_remove(self, member: discord.Member):
        await taglog_forget(member.guild.id, member.id)  # 서버를 나간 것은 '해제'로 알리지 않음

    @tasks.loop(minutes=SYNC_INTERVAL)
    async def periodic_sweep(self):
        for guild in self.guilds:
            try:
                await sweep_guild(guild)
            except Exception:
                log.exception("정기 점검 오류: %s", guild.id)

    @periodic_sweep.before_loop
    async def _before_sweep(self):
        await self.wait_until_ready()


client = TagBot()


# ================= 공통 함수 =================
def equipped_tag_guild_id(member: discord.Member) -> int | None:
    """멤버가 현재 (표시 중으로) 장착한 서버태그의 서버 id. 없으면 None."""
    pg = getattr(member, "primary_guild", None)
    if pg is None or not pg.id or pg.identity_enabled is False:
        return None
    return pg.id


def has_guild_tag(member: discord.Member, guild_id: int) -> bool:
    """멤버가 '이 서버'의 서버태그를 장착 중인지 확인 (/send용)."""
    return equipped_tag_guild_id(member) == guild_id


def current_own_tag(member: discord.Member) -> str | None:
    """멤버가 '이 서버'의 태그를 달고 있으면 그 글자, 아니면 None."""
    if equipped_tag_guild_id(member) != member.guild.id:
        return None
    return getattr(member.primary_guild, "tag", None) or None


async def handle_member(member: discord.Member, verify: bool = False):
    try:
        await apply_member(member)
    except Exception:
        log.exception("역할 처리 오류")
    try:
        await taglog_check(member, verify=verify)
    except Exception:
        log.exception("태그 로그 처리 오류")


async def apply_member(
    member: discord.Member,
    mapping: dict[int, int] | None = None,
    extra_managed: frozenset[int] = frozenset(),
) -> tuple[int, int]:
    """
    멤버의 장착 태그에 맞춰 역할을 맞춘다.
    - 장착한 태그에 등록된 역할이 없으면 부여
    - 등록된 역할(봇 관리 대상) 중 현재 태그와 맞지 않는 것은 회수
    반환: (부여한 수, 회수한 수)
    """
    if member.bot:
        return 0, 0
    if mapping is None:
        mapping = client.tag_map.get(member.guild.id) or {}
    if not mapping and not extra_managed:
        return 0, 0

    guild = member.guild
    desired_id = mapping.get(equipped_tag_guild_id(member))  # 없으면 None
    managed = set(mapping.values()) | set(extra_managed)
    current = {r.id for r in member.roles}

    to_add = []
    if desired_id and desired_id not in current:
        role = guild.get_role(desired_id)
        if role:
            to_add.append(role)

    to_remove = []
    for rid in managed & current:
        if rid == desired_id:
            continue
        role = guild.get_role(rid)
        if role:
            to_remove.append(role)

    added = removed = 0
    try:
        if to_add:
            await member.add_roles(*to_add, reason="서버태그 장착 - 자동 역할 부여")
            added = len(to_add)
            log.info("%s 역할 부여: %s", member, [r.name for r in to_add])
        if to_remove:
            await member.remove_roles(*to_remove, reason="서버태그 해제/변경 - 자동 역할 회수")
            removed = len(to_remove)
            log.info("%s 역할 회수: %s", member, [r.name for r in to_remove])
    except (discord.Forbidden, discord.HTTPException):
        log.warning("역할 변경 실패: member=%s", member.id)
    return added, removed


# ---------- 태그 로그 ----------
async def taglog_forget(guild_id: int, user_id: int):
    if client.tag_state.pop((guild_id, user_id), None) is not None:
        await client.pool.execute(
            "DELETE FROM tag_state WHERE guild_id = $1 AND user_id = $2", guild_id, user_id
        )


async def taglog_check(member: discord.Member, verify: bool = False):
    """
    저장된 마지막 상태와 현재 상태를 비교해 장착/해제를 감지하고 알림을 보낸다.
    verify=True면 '해제'로 보이는 경우 REST로 한 번 더 확인한 뒤 알린다(오탐 방지).
    """
    if member.bot:
        return
    cfg = client.taglog.get(member.guild.id)
    if cfg is None:  # /taglog를 한 번도 설정하지 않은 서버
        return

    guild = member.guild
    key = (guild.id, member.id)
    cur = current_own_tag(member)
    prev = client.tag_state.get(key)
    if cur == prev:
        return

    if cur is None and prev is not None and verify:
        if key in client.verifying:
            return
        client.verifying.add(key)
        try:
            member = await guild.fetch_member(member.id)
        except discord.HTTPException:
            return
        finally:
            client.verifying.discard(key)
        cur = current_own_tag(member)
        prev = client.tag_state.get(key)
        if cur == prev:
            return

    # 상태 갱신은 await 전에 동기적으로 (중복 알림 방지)
    if cur is None:
        client.tag_state.pop(key, None)
    else:
        client.tag_state[key] = cur

    if cur is None:
        await client.pool.execute(
            "DELETE FROM tag_state WHERE guild_id = $1 AND user_id = $2", guild.id, member.id
        )
    else:
        await client.pool.execute(
            """
            INSERT INTO tag_state (guild_id, user_id, tag) VALUES ($1, $2, $3)
            ON CONFLICT (guild_id, user_id) DO UPDATE SET tag = EXCLUDED.tag
            """,
            guild.id, member.id, cur,
        )

    if prev is not None and cur is not None:
        return  # 태그 글자만 바뀐 경우(서버 설정 변경)는 조용히 갱신
    kind = "equip" if cur else "release"
    if not (cfg["init"] and cfg.get(kind)):
        return  # 기준 상태 기록 중이거나 해당 알림이 꺼져 있음
    await send_taglog_card(member, kind, cur or prev)


async def send_taglog_card(member: discord.Member, kind: str, tag: str):
    guild = member.guild
    cfg = client.taglog.get(guild.id)
    channel_id = cfg.get(kind) if cfg else None
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel is None:
        log.warning("태그 로그 채널을 찾을 수 없음: guild=%s", guild.id)
        return
    try:
        avatar = await member.display_avatar.replace(size=256, static_format="png").read()
    except (discord.HTTPException, discord.NotFound):
        avatar = None
    png = await asyncio.to_thread(
        render_minimal_card, kind, member.display_name, member.name, member.id, tag, avatar
    )
    try:
        await channel.send(file=discord.File(io.BytesIO(png), filename=f"tag_{kind}.png"))
        log.info("태그 %s 알림: %s [%s]", "장착" if kind == "equip" else "해제", member, tag)
    except (discord.Forbidden, discord.HTTPException):
        log.warning("태그 로그 전송 실패: channel=%s", channel.id)


async def sweep_guild(
    guild: discord.Guild,
    extra_managed: frozenset[int] = frozenset(),
    roles: bool = True,
) -> tuple[int, int]:
    """서버 전체 멤버를 REST로 새로 받아 점검. (역할 부여 수, 회수 수) 반환."""
    mapping = client.tag_map.get(guild.id) or {}
    do_roles = roles and bool(mapping or extra_managed)
    do_log = guild.id in client.taglog
    if not do_roles and not do_log:
        return 0, 0

    total_add = total_remove = 0
    seen: set[int] = set()
    async for member in guild.fetch_members(limit=None):
        seen.add(member.id)
        if do_roles:
            a, r = await apply_member(member, mapping, extra_managed)
            total_add += a
            total_remove += r
        if do_log:
            try:
                await taglog_check(member)
            except Exception:
                log.exception("태그 로그 점검 오류")

    if do_log:  # 서버에 없는 멤버의 기록 정리
        stale = [k[1] for k in client.tag_state if k[0] == guild.id and k[1] not in seen]
        for uid in stale:
            client.tag_state.pop((guild.id, uid), None)
        if stale:
            await client.pool.execute(
                "DELETE FROM tag_state WHERE guild_id = $1 AND user_id = ANY($2::bigint[])",
                guild.id, stale,
            )
    return total_add, total_remove


async def resolve_tag_guild(text: str) -> tuple[int, str | None]:
    """초대 링크(또는 서버 ID 숫자)에서 태그 서버의 (id, 이름)을 얻는다."""
    text = text.strip()
    if text.isdigit():
        return int(text), None
    invite = await client.fetch_invite(text)
    g = invite.guild
    if g is None:
        raise ValueError("서버 초대 링크가 아닙니다.")
    return g.id, getattr(g, "name", None)


# ================= /send =================
class SendModal(discord.ui.Modal, title="서버태그 멤버에게 DM 보내기"):
    content = discord.ui.TextInput(
        label="메시지 내용",
        style=discord.TextStyle.paragraph,
        placeholder="서버태그를 장착한 멤버에게 전송할 내용을 입력하세요.",
        max_length=2000,
        required=True,
    )

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            return

        if guild.id in client.sending_guilds:
            await interaction.response.send_message(
                "이미 이 서버에서 전송이 진행 중입니다. 끝난 뒤 다시 시도해 주세요.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        client.sending_guilds.add(guild.id)

        try:
            if not guild.chunked:
                await guild.chunk()

            targets = [
                m for m in guild.members
                if not m.bot and has_guild_tag(m, guild.id)
            ]

            if not targets:
                await interaction.followup.send(
                    "서버태그를 장착한 멤버를 찾지 못했습니다.", ephemeral=True
                )
                return

            await interaction.followup.send(
                f"서버태그 장착 멤버 **{len(targets)}명**에게 전송을 시작합니다...",
                ephemeral=True,
            )

            embed = discord.Embed(description=str(self.content), color=discord.Color.blurple())
            embed.set_author(name=guild.name, icon_url=guild.icon.url if guild.icon else None)
            embed.set_footer(text=f"{guild.name} 서버태그 멤버에게 전송된 메시지입니다.")

            success, failed = 0, []
            for member in targets:
                try:
                    await member.send(embed=embed)
                    success += 1
                except (discord.Forbidden, discord.HTTPException):
                    failed.append(member)
                await asyncio.sleep(DM_DELAY)

            result = f"전송 완료\n성공: **{success}명**\n실패: **{len(failed)}명** (DM 차단 등)"
            if failed:
                names = ", ".join(m.display_name for m in failed[:20])
                if len(failed) > 20:
                    names += f" 외 {len(failed) - 20}명"
                result += f"\n실패 목록: {names}"

            try:
                await interaction.followup.send(result, ephemeral=True)
            except discord.HTTPException:
                try:
                    await interaction.user.send(result)
                except discord.HTTPException:
                    log.warning("결과 전달 실패: %s", result)
        except Exception:
            log.exception("전송 중 오류")
            try:
                await interaction.followup.send("전송 중 오류가 발생했습니다.", ephemeral=True)
            except discord.HTTPException:
                pass
        finally:
            client.sending_guilds.discard(guild.id)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        log.exception("모달 오류", exc_info=error)


@client.tree.command(name="send", description="서버태그를 장착한 멤버에게 DM을 보냅니다.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def send(interaction: discord.Interaction):
    await interaction.response.send_modal(SendModal())


# ================= /taglog, /taglog_off =================
KIND_COLUMN = {"equip": "equip_channel_id", "release": "release_channel_id"}
KIND_LABEL = {"equip": "장착", "release": "해제"}
SET_CHOICES = [
    app_commands.Choice(name="장착 알림", value="equip"),
    app_commands.Choice(name="해제 알림", value="release"),
    app_commands.Choice(name="장착+해제 모두", value="both"),
]
OFF_CHOICES = [
    app_commands.Choice(name="장착 알림", value="equip"),
    app_commands.Choice(name="해제 알림", value="release"),
    app_commands.Choice(name="전체", value="both"),
]


def taglog_summary(cfg: dict) -> str:
    return "\n".join(
        f"{KIND_LABEL[k]} 알림: " + (f"<#{cfg[k]}>" if cfg.get(k) else "꺼짐")
        for k in ("equip", "release")
    )


@client.tree.command(name="taglog", description="서버태그 장착/해제 알림을 받을 채널을 지정합니다.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(
    channel="알림 카드를 보낼 텍스트 채널",
    kind="어떤 알림을 이 채널로 보낼지 (비우면 장착+해제 모두)",
)
@app_commands.rename(kind="종류")
@app_commands.choices(kind=SET_CHOICES)
async def taglog_cmd(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    kind: app_commands.Choice[str] | None = None,
):
    guild = interaction.guild
    mode = kind.value if kind else "both"
    kinds = ["equip", "release"] if mode == "both" else [mode]

    perms = channel.permissions_for(guild.me)
    missing = [
        name for name, ok in (
            ("채널 보기", perms.view_channel),
            ("메시지 보내기", perms.send_messages),
            ("파일 첨부", perms.attach_files),
        ) if not ok
    ]
    if missing:
        await interaction.response.send_message(
            f"봇이 {channel.mention} 채널에서 필요한 권한이 없습니다: **{', '.join(missing)}**",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    cfg = client.taglog.get(guild.id)
    if cfg is None:
        cfg = {"equip": None, "release": None, "init": False}
        client.taglog[guild.id] = cfg
        await client.pool.execute(
            "INSERT INTO taglog_settings (guild_id) VALUES ($1) ON CONFLICT DO NOTHING", guild.id
        )

    if not cfg["init"]:
        # 처음 한 번: 알림 없이 현재 태그 장착 상태만 기록 (알림 폭주 방지)
        await interaction.followup.send("현재 태그 장착 상태를 기록하는 중입니다...", ephemeral=True)
        await sweep_guild(guild, roles=False)
        cfg["init"] = True
        await client.pool.execute(
            "UPDATE taglog_settings SET initialized = TRUE WHERE guild_id = $1", guild.id
        )

    for k in kinds:
        cfg[k] = channel.id
    sets = ", ".join(f"{KIND_COLUMN[k]} = $2" for k in kinds)
    await client.pool.execute(
        f"UPDATE taglog_settings SET {sets} WHERE guild_id = $1", guild.id, channel.id
    )

    what = "장착·해제" if mode == "both" else KIND_LABEL[mode]
    await interaction.followup.send(
        f"{channel.mention}(으)로 **{what}** 알림 채널을 지정했습니다.\n\n현재 설정\n{taglog_summary(cfg)}",
        ephemeral=True,
    )


@client.tree.command(name="taglog_off", description="서버태그 장착/해제 알림을 끕니다.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(kind="끌 알림 (비우면 전체)")
@app_commands.rename(kind="종류")
@app_commands.choices(kind=OFF_CHOICES)
async def taglog_off_cmd(
    interaction: discord.Interaction,
    kind: app_commands.Choice[str] | None = None,
):
    cfg = client.taglog.get(interaction.guild.id)
    if cfg is None or not (cfg.get("equip") or cfg.get("release")):
        await interaction.response.send_message("지정된 태그 로그 채널이 없습니다.", ephemeral=True)
        return

    mode = kind.value if kind else "both"
    kinds = ["equip", "release"] if mode == "both" else [mode]
    for k in kinds:
        cfg[k] = None
    sets = ", ".join(f"{KIND_COLUMN[k]} = NULL" for k in kinds)
    await client.pool.execute(
        f"UPDATE taglog_settings SET {sets} WHERE guild_id = $1", interaction.guild.id
    )

    what = "장착·해제" if mode == "both" else KIND_LABEL[mode]
    await interaction.response.send_message(
        f"**{what}** 알림을 껐습니다. (꺼져 있는 동안의 변경은 기록만 하고 알리지 않습니다.)\n\n현재 설정\n{taglog_summary(cfg)}",
        ephemeral=True,
    )


# ================= /set, /unset, /setlist, /syncroles =================
@client.tree.command(name="set", description="태그 서버(초대 링크)와 부여할 역할을 쌍으로 등록합니다.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(
    server="태그를 발급하는 서버의 초대 링크 (예: https://discord.gg/abcd) 또는 서버 ID",
    role="해당 서버태그 장착자에게 부여할 역할",
)
async def set_cmd(interaction: discord.Interaction, server: str, role: discord.Role):
    guild = interaction.guild
    me = guild.me

    if role.is_default() or role.managed:
        await interaction.response.send_message(
            "@everyone 또는 봇/연동 전용 역할은 지정할 수 없습니다.", ephemeral=True
        )
        return
    if not me.guild_permissions.manage_roles:
        await interaction.response.send_message(
            "봇에게 **역할 관리(Manage Roles)** 권한이 없습니다. 서버 설정에서 봇 역할에 권한을 주세요.",
            ephemeral=True,
        )
        return
    if role >= me.top_role:
        await interaction.response.send_message(
            f"{role.mention} 역할이 봇의 최상위 역할보다 높거나 같아 부여할 수 없습니다.\n"
            "서버 설정 → 역할에서 **봇 역할을 해당 역할보다 위로** 올려 주세요.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    try:
        tag_guild_id, tag_guild_name = await resolve_tag_guild(server)
    except (discord.NotFound, discord.HTTPException, ValueError):
        await interaction.followup.send(
            "서버를 확인하지 못했습니다. 만료되지 않은 **초대 링크**인지 확인하거나, 서버 ID(숫자)를 입력해 주세요.",
            ephemeral=True,
        )
        return

    mapping = client.tag_map.setdefault(guild.id, {})
    old_role_id = mapping.get(tag_guild_id)

    await client.pool.execute(
        """
        INSERT INTO tag_links (guild_id, tag_guild_id, tag_guild_name, role_id)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (guild_id, tag_guild_id)
        DO UPDATE SET tag_guild_name = COALESCE(EXCLUDED.tag_guild_name, tag_links.tag_guild_name),
                      role_id = EXCLUDED.role_id
        """,
        guild.id, tag_guild_id, tag_guild_name, role.id,
    )
    mapping[tag_guild_id] = role.id

    label = tag_guild_name or str(tag_guild_id)
    await interaction.followup.send(
        f"등록 완료: **{label}** (`{tag_guild_id}`) 서버태그 → {role.mention}\n멤버에게 적용하는 중입니다...",
        ephemeral=True,
    )

    # 같은 태그 서버에 다른 역할을 다시 지정한 경우, 이전 역할도 정리 대상으로 포함
    extra = frozenset({old_role_id}) if old_role_id and old_role_id != role.id else frozenset()
    added, removed = await sweep_guild(guild, extra)
    await interaction.followup.send(
        f"적용 결과: 부여 **{added}건**, 회수 **{removed}건**", ephemeral=True
    )


async def registered_autocomplete(interaction: discord.Interaction, current: str):
    if interaction.guild is None:
        return []
    rows = await client.pool.fetch(
        "SELECT tag_guild_id, tag_guild_name FROM tag_links WHERE guild_id = $1",
        interaction.guild.id,
    )
    choices = []
    for r in rows:
        label = f"{r['tag_guild_name'] or '서버'} ({r['tag_guild_id']})"
        if current.lower() in label.lower():
            choices.append(app_commands.Choice(name=label[:100], value=str(r["tag_guild_id"])))
    return choices[:25]


@client.tree.command(name="unset", description="등록된 태그 서버-역할 쌍을 삭제합니다.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(server="삭제할 항목 (목록에서 선택, 또는 초대 링크/서버 ID)")
@app_commands.autocomplete(server=registered_autocomplete)
async def unset_cmd(interaction: discord.Interaction, server: str):
    await interaction.response.defer(ephemeral=True)
    try:
        tag_guild_id, _ = await resolve_tag_guild(server)
    except (discord.NotFound, discord.HTTPException, ValueError):
        await interaction.followup.send("서버를 확인하지 못했습니다.", ephemeral=True)
        return

    result = await client.pool.execute(
        "DELETE FROM tag_links WHERE guild_id = $1 AND tag_guild_id = $2",
        interaction.guild.id, tag_guild_id,
    )
    client.tag_map.get(interaction.guild.id, {}).pop(tag_guild_id, None)
    if result.endswith("0"):
        await interaction.followup.send("등록되지 않은 서버입니다.", ephemeral=True)
    else:
        await interaction.followup.send(
            "등록을 삭제했습니다. 이 항목의 역할은 더 이상 자동 관리되지 않으며, 이미 가진 멤버의 역할은 그대로 유지됩니다.",
            ephemeral=True,
        )


@client.tree.command(name="setlist", description="등록된 태그 서버-역할 목록을 봅니다.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setlist_cmd(interaction: discord.Interaction):
    rows = await client.pool.fetch(
        "SELECT tag_guild_id, tag_guild_name, role_id FROM tag_links WHERE guild_id = $1",
        interaction.guild.id,
    )
    if not rows:
        await interaction.response.send_message("등록된 항목이 없습니다. `/set`으로 등록해 주세요.", ephemeral=True)
        return
    lines = [
        f"**{r['tag_guild_name'] or '서버'}** (`{r['tag_guild_id']}`) → <@&{r['role_id']}>"
        for r in rows
    ]
    await interaction.response.send_message("\n".join(lines)[:2000], ephemeral=True)


@client.tree.command(name="syncroles", description="모든 멤버를 점검해 태그에 맞게 역할을 지금 바로 부여/회수합니다.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def syncroles_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    added, removed = await sweep_guild(interaction.guild)
    await interaction.followup.send(f"부여 **{added}건**, 회수 **{removed}건**", ephemeral=True)


# ================= 공통 에러 처리 =================
@client.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "관리자만 사용할 수 있습니다."
    else:
        log.exception("명령어 오류", exc_info=error)
        msg = "오류가 발생했습니다."
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_TOKEN 환경변수가 설정되지 않았습니다.")
    if not DATABASE_URL:
        raise SystemExit("DATABASE_URL 환경변수가 설정되지 않았습니다. Railway에서 PostgreSQL을 연결하세요.")
    client.run(TOKEN)

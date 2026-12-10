import asyncio
import csv
import io
import logging
import math
import os
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from dotenv import load_dotenv

import logic
from names import NAMES

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
EDIT_DELAY = float(os.getenv("EDIT_DELAY", "0.3"))  # 별명 변경 사이 간격(초)
SECONDS_PER_EDIT = 1.2                              # 예상 소요시간 계산용
MAX_COUNT = 1000

KST = timezone(timedelta(hours=9))
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("batchbot")

intents = discord.Intents.default()
intents.members = True  # 개발자 포털에서 SERVER MEMBERS INTENT도 켜야 함


class BatchBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.running: set[int] = set()  # 일괄 변경이 진행 중인 서버

    async def setup_hook(self):
        await self.tree.sync()

    async def on_ready(self):
        log.info("로그인: %s (%s)", self.user, self.user.id)


client = BatchBot()


# ───────────────────────── 대상 고르기 ─────────────────────────
def is_locked(guild: discord.Guild, m: discord.Member) -> bool:
    """봇이 별명을 바꿀 수 없는 멤버 (서버 주인, 봇보다 높거나 같은 역할)."""
    me = guild.me
    return m.id == guild.owner_id or m.id == me.id or m.top_role >= me.top_role


def pick_recent(guild: discord.Guild, members, count: int) -> tuple[list[discord.Member], int]:
    """가입이 최근인 순서로, 변경 가능한 사람 count명을 고른다. (선택된 목록, 건너뛴 변경불가 인원)"""
    candidates = sorted(
        (m for m in members if not m.bot),
        key=lambda m: m.joined_at or EPOCH,
        reverse=True,
    )
    chosen: list[discord.Member] = []
    skipped = 0
    for m in candidates:
        if is_locked(guild, m):
            skipped += 1
            continue
        chosen.append(m)
        if len(chosen) == count:
            break
    return chosen, skipped


def joined_text(m: discord.Member) -> str:
    return m.joined_at.astimezone(KST).strftime("%m/%d %H:%M") if m.joined_at else "?"


# ───────────────────────── 확인 화면 ─────────────────────────
class BatchView(discord.ui.View):
    def __init__(self, guild: discord.Guild, invoker_id: int, chosen: list[discord.Member], skipped: int):
        super().__init__(timeout=600)
        self.guild = guild
        self.invoker_id = invoker_id
        self.chosen = chosen
        self.skipped = skipped
        self.names = logic.draw_names(NAMES, len(chosen))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.invoker_id:
            await interaction.response.send_message("명령어를 실행한 사람만 조작할 수 있습니다.", ephemeral=True)
            return False
        return True

    def embed(self) -> discord.Embed:
        n = len(self.chosen)
        minutes = max(1, math.ceil(n * SECONDS_PER_EDIT / 60))
        e = discord.Embed(title="최근 가입자 별명 랜덤 변경", color=discord.Color.orange())
        e.description = (
            f"최근에 가입한 **{n}명**의 별명을 랜덤 한글 이름으로 바꿉니다.\n"
            f"예상 소요 약 **{minutes}분**"
        )
        sample = list(zip(self.chosen, self.names))[:10]
        e.add_field(
            name=f"미리보기 (최근 가입자 앞 {len(sample)}명)",
            value="\n".join(f"{m.display_name} (가입 {joined_text(m)}) → **{new}**" for m, new in sample)[:1000],
            inline=False,
        )
        notes = []
        if self.skipped:
            notes.append(f"봇보다 높은 역할/서버 주인 {self.skipped}명은 건너뛰고 다음 가입자로 채웠습니다.")
        if n > len(NAMES):
            notes.append(f"이름 목록이 {len(NAMES)}개라서 {len(NAMES)}명을 넘으면 같은 이름이 중복됩니다.")
        if notes:
            e.add_field(name="참고", value="\n".join(notes), inline=False)
        e.set_footer(text="'이름 다시 뽑기'를 누르면 새로 추첨합니다. 실행하면 되돌릴 수 없으니 확인해 주세요.")
        return e

    @discord.ui.button(label="실행", style=discord.ButtonStyle.danger)
    async def go(self, interaction: discord.Interaction, button: discord.ui.Button):
        gid = self.guild.id
        if gid in client.running:
            await interaction.response.edit_message(content="이 서버에서 이미 일괄 변경이 진행 중입니다.", embed=None, view=None)
            return
        client.running.add(gid)
        await interaction.response.edit_message(content="진행 중... 0%", embed=None, view=None)
        try:
            await run_batch(list(zip(self.chosen, self.names)), interaction)
        except Exception:
            log.exception("일괄 변경 오류")
            await deliver(interaction, content="처리 중 오류가 발생했습니다. 서버 로그를 확인해 주세요.")
        finally:
            client.running.discard(gid)

    @discord.ui.button(label="이름 다시 뽑기", style=discord.ButtonStyle.secondary)
    async def reroll(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.names = logic.draw_names(NAMES, len(self.chosen))
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="취소했습니다.", embed=None, view=None)


# ───────────────────────── 실행 ─────────────────────────
async def deliver(interaction: discord.Interaction, *, content=None, embed=None, file=None):
    """결과 전달. 인터랙션 토큰(15분)이 만료됐으면 DM으로 보낸다."""
    try:
        await interaction.edit_original_response(content=content, embed=embed)
        if file:
            await interaction.followup.send(file=file, ephemeral=True)
    except discord.HTTPException:
        try:
            await interaction.user.send(content=content, embed=embed, file=file)
        except discord.HTTPException:
            log.warning("결과 전달 실패")


async def run_batch(pairs: list[tuple[discord.Member, str]], interaction: discord.Interaction):
    todo = [(m, new) for m, new in pairs if m.nick != new]
    total = len(todo)
    reason = f"/batch by {interaction.user} ({interaction.user.id})"
    results: dict[int, str] = {}
    ok = failed = 0
    progress_ok = True

    for i, (m, new) in enumerate(todo, 1):
        try:
            await m.edit(nick=new, reason=reason)
            results[m.id] = "성공"
            ok += 1
        except discord.Forbidden:
            results[m.id] = "실패: 권한 부족"
            failed += 1
        except discord.HTTPException as e:
            results[m.id] = f"실패: HTTP {e.status}"
            failed += 1
        await asyncio.sleep(EDIT_DELAY)

        if progress_ok and (i % 25 == 0 or i == total):
            try:
                await interaction.edit_original_response(content=f"진행 중... {i}/{total} ({i * 100 // total}%)")
            except discord.HTTPException:
                progress_ok = False  # 토큰 만료 → 마지막 결과는 DM으로

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID", "아이디", "가입일시", "이전 별명", "새 별명", "결과"])
    for m, new in pairs:
        w.writerow([m.id, m.name, joined_text(m), m.nick or "", new, results.get(m.id, "변경 없음")])
    file = discord.File(io.BytesIO(buf.getvalue().encode("utf-8-sig")), filename="batch_result.csv")

    e = discord.Embed(title="일괄 변경 완료", color=discord.Color.green() if not failed else discord.Color.orange())
    e.description = f"성공 **{ok}명** · 실패 **{failed}명**" + (
        f" · 변경 없음 {len(pairs) - total}명" if len(pairs) != total else ""
    )
    fails = [(m, results[m.id]) for m, _ in todo if results.get(m.id, "").startswith("실패")][:10]
    if fails:
        e.add_field(
            name="실패 (일부)",
            value="\n".join(f"{m.display_name}: {r}" for m, r in fails)[:1000],
            inline=False,
        )
    e.set_footer(text="전체 결과(이전 별명 포함)는 첨부된 batch_result.csv에서 확인할 수 있습니다.")
    await deliver(interaction, content=None, embed=e, file=file)


# ───────────────────────── /batch ─────────────────────────
@client.tree.command(name="batch", description="최근에 가입한 멤버의 별명을 랜덤 한글 이름으로 바꿉니다.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_nicknames=True)
@app_commands.checks.has_permissions(manage_nicknames=True)
@app_commands.describe(count="변경할 인원 수 (가장 최근에 가입한 사람부터)")
async def batch(interaction: discord.Interaction, count: app_commands.Range[int, 1, MAX_COUNT]):
    guild = interaction.guild
    if not guild.me.guild_permissions.manage_nicknames:
        await interaction.response.send_message(
            "봇에게 **닉네임 관리(Manage Nicknames)** 권한이 없습니다. 서버 설정에서 봇 역할에 권한을 주세요.",
            ephemeral=True,
        )
        return
    if guild.id in client.running:
        await interaction.response.send_message("이 서버에서 일괄 변경이 진행 중입니다.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    members = [m async for m in guild.fetch_members(limit=None)]
    chosen, skipped = pick_recent(guild, members, count)
    if not chosen:
        await interaction.followup.send("변경할 수 있는 멤버가 없습니다.", ephemeral=True)
        return

    view = BatchView(guild, interaction.user.id, chosen, skipped)
    await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True)


@client.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "닉네임 관리 권한이 있는 사람만 사용할 수 있습니다."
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
    client.run(TOKEN)

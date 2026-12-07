import asyncio
import logging
import os

import discord
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
DM_DELAY = float(os.getenv("DM_DELAY", "1.5"))  # DM 사이 간격(초). 너무 줄이면 레이트리밋/스팸 감지 위험

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("tagbot")

intents = discord.Intents.default()
intents.members = True  # 개발자 포털에서 SERVER MEMBERS INTENT도 켜야 함


class TagBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.sending_guilds: set[int] = set()  # 중복 전송 방지

    async def setup_hook(self):
        await self.tree.sync()

    async def on_ready(self):
        log.info("로그인: %s (%s)", self.user, self.user.id)


client = TagBot()


def has_guild_tag(member: discord.Member, guild_id: int) -> bool:
    """멤버가 '이 서버'의 서버태그를 장착 중인지 확인."""
    pg = getattr(member, "primary_guild", None)
    if pg is None:
        return False
    return pg.id == guild_id and pg.identity_enabled is not False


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

            embed = discord.Embed(
                description=str(self.content),
                color=discord.Color.blurple(),
            )
            embed.set_author(
                name=guild.name,
                icon_url=guild.icon.url if guild.icon else None,
            )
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
                # 인터랙션 토큰(15분)이 만료된 경우 명령어 실행자에게 DM으로 알림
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
async def send(interaction: discord.Interaction):
    # 서버 설정에서 권한이 바뀌어도 안전하도록 한 번 더 확인
    if not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("관리자만 사용할 수 있습니다.", ephemeral=True)
        return
    await interaction.response.send_modal(SendModal())


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_TOKEN 환경변수가 설정되지 않았습니다.")
    client.run(TOKEN)

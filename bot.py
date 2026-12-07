import asyncio
from datetime import datetime
import json
import logging
import re

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

import config
from llm_client import Assistant
from mc_watcher import watch
from rcon_client import Minecraft

RCON_TAG = re.compile(r"\[RCON:\s*([^\]\r\n]+)\]", re.IGNORECASE)
NO_MENTIONS = discord.AllowedMentions.none()


def bar(value, limit):
    cells = min(10, max(0, int(10 * value / limit)))
    return "█" * cells + "░" * (10 - cells)


def load_state():
    try:
        return json.loads((config.STATE_DIR / "status.json").read_text())
    except (FileNotFoundError, ValueError):
        return {}


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=NO_MENTIONS)
        self.tree = app_commands.CommandTree(self)
        self.state = load_state()
        self.status_message = None

    async def setup_hook(self):
        guild = discord.Object(id=config.GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        self.minecraft = Minecraft(self.session)
        self.assistant = Assistant(self.session)
        self.status_loop.start()
        self.watcher = asyncio.create_task(self.run_watcher())

    async def close(self):
        self.status_loop.cancel()
        if hasattr(self, "watcher"):
            self.watcher.cancel()
            await asyncio.gather(self.watcher, return_exceptions=True)
        if hasattr(self, "session"):
            await self.session.close()
        await super().close()

    async def channel(self, channel_id):
        channel = self.get_channel(channel_id) or await self.fetch_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != config.GUILD_ID:
            raise ValueError("Канал должен принадлежать настроенному Discord-серверу")
        return channel

    async def run_watcher(self):
        await self.wait_until_ready()
        await watch(self.minecraft, self.assistant, self.send_to_discord)

    async def send_to_discord(self, content):
        channel = await self.channel(config.CHAT_CHANNEL_ID)
        await channel.send(discord.utils.escape_markdown(content[:1000]))

    async def command_result(self, member, command, source):
        try:
            return (await self.minecraft.admin_command(member, command, source))[:1500] or "Готово."
        except PermissionError as error:
            return str(error)
        except Exception as error:
            logging.warning("RCON: %s", type(error).__name__)
            return "Minecraft RCON временно недоступен."

    async def on_message(self, message):
        if message.author.bot or not message.guild or message.guild.id != config.GUILD_ID:
            return
        content = message.content
        if content.startswith(("!ai ", "/ai ")):
            try:
                answer = await self.assistant.answer(("discord", message.channel.id), content[4:])
                if match := RCON_TAG.search(answer):
                    result = await self.command_result(message.author, match[1], "llm")
                    answer = f"{RCON_TAG.sub('', answer).strip()}\n{result}".strip()
            except Exception as error:
                logging.warning("Discord ИИ: %s", type(error).__name__)
                answer = "Помощник временно недоступен."
            await message.reply(answer, mention_author=False)
        elif content.startswith(("!", "/")):
            result = await self.command_result(message.author, content[1:], "prefix")
            await message.reply(result, mention_author=False)
        elif message.channel.id == config.CHAT_CHANNEL_ID and content:
            try:
                await self.minecraft.tellraw("@a", f"[Discord] {message.author.display_name}: {content}")
            except Exception as error:
                logging.warning("Discord → Minecraft: %s", type(error).__name__)
                await message.reply("Игровой чат временно недоступен.", mention_author=False)

    async def build_status(self):
        count, names, metrics = 0, [], None
        try:
            report = await self.minecraft.resources()
            if report["current_state"] == "running":
                resources = report["resources"]
                values = [float(resources[field]) for field in ("cpu_absolute", "memory_bytes", "disk_bytes")]
                metrics = [
                    ("CPU", values[0], 700, "%"),
                    ("ОЗУ", values[1] / 2**20, config.RAM_MIB, " МиБ"),
                    ("Диск", values[2] / 10**9, config.DISK_BYTES / 10**9, " ГБ"),
                ]
                count, names = await self.minecraft.players()
        except Exception as error:
            metrics = None
            logging.warning("Опрос Minecraft: %s", type(error).__name__)
        now = datetime.now(config.TIMEZONE)
        date = now.date().isoformat()
        peak = max(count, self.state.get("peak", 0) if self.state.get("date") == date else 0)
        self.state.update(date=date, peak=peak)
        embed = discord.Embed(
            title=f"Aeronafftik · {'ОНЛАЙН' if metrics else 'ОФЛАЙН'}",
            color=discord.Color.green() if metrics else discord.Color.red(),
            timestamp=now,
        )
        embed.add_field(name="Игроки", value=f"{count}\n" + (", ".join(names)[:990] or "—"), inline=False)
        embed.add_field(name="Пик за сутки", value=str(peak), inline=False)
        for label, value, limit, unit in metrics or []:
            embed.add_field(name=label, value=f"`{bar(value, limit)}` {value:.1f} / {limit:g}{unit}", inline=False)
        embed.set_footer(text="Последний опрос")
        return embed

    @tasks.loop(seconds=45)
    async def status_loop(self):
        embed = await self.build_status()
        try:
            channel = await self.channel(config.STATUS_CHANNEL_ID)
            if self.status_message is None and self.state.get("channel_id") == channel.id:
                try:
                    self.status_message = channel.get_partial_message(self.state["message_id"])
                    await self.status_message.edit(embed=embed)
                except discord.NotFound:
                    self.status_message = None
            elif self.status_message is not None:
                try:
                    await self.status_message.edit(embed=embed)
                except discord.NotFound:
                    self.status_message = None
            if self.status_message is None:
                self.status_message = await channel.send(embed=embed)
            self.state.update(message_id=self.status_message.id, channel_id=channel.id)
        except Exception as error:
            logging.warning("Статус Discord: %s", type(error).__name__)
        try:
            config.STATE_DIR.mkdir(parents=True, exist_ok=True)
            temporary = config.STATE_DIR / "status.tmp"
            temporary.write_text(json.dumps(self.state))
            temporary.replace(config.STATE_DIR / "status.json")
        except OSError as error:
            logging.warning("Запись пика: %s", type(error).__name__)

    @status_loop.before_loop
    async def before_status(self):
        await self.wait_until_ready()


bot = Bot()


@bot.tree.command(name="rcon", description="Выполнить разрешённую команду Minecraft")
async def rcon(interaction: discord.Interaction, command: str):
    await interaction.response.defer(ephemeral=True)
    result = await bot.command_result(interaction.user, command, "slash")
    await interaction.followup.send(result, ephemeral=True, allowed_mentions=NO_MENTIONS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    bot.run(config.DISCORD_TOKEN, log_handler=None)

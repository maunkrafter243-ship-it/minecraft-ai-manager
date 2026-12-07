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
from llm_client import CAPABILITIES, Assistant, support_fallback
from mc_watcher import watch
from minecraft_status import players as status_players
from tickets import Tickets
from rcon_client import PLAYER, Minecraft, MinecraftChatError
from security import GIVE_REQUEST, START_REQUEST, is_admin, gamemode_request, tick_request, world_request

RCON_TAG = re.compile(r"\[RCON:\s*([^\]\r\n]+)\]", re.IGNORECASE)
ACTION_SPLIT = re.compile(r"(?:,?\s+и\s+|[;\n]+)(?=(?:сделай|напиши|включи|поставь|установи|выдай|дай|запусти)\b)", re.I)
COMPLIMENT = re.compile(r"напиши(?:,)? что я красавчик", re.I)
GOOD_DAY_NEWS = re.compile(r"напиши в новости(?:,)? что сегодня хороший день(?: только красиво)?", re.I)


def requested_actions(prompt):
    parts = ACTION_SPLIT.split(prompt.strip())
    return [part.strip(" .!?") for part in parts]


def has_action(text):
    return bool(START_REQUEST.fullmatch(text) or GIVE_REQUEST.fullmatch(text) or gamemode_request(text) or tick_request(text) is not None or world_request(text) or GOOD_DAY_NEWS.fullmatch(text) or COMPLIMENT.fullmatch(text))


ANNOUNCEMENT_REQUEST = re.compile(
    r"(?:скажи|напиши|объяви)\s+(?:на сервере(?: Minecraft)?|в Minecraft|в майнкрафте)\s*[: ]\s*(.+)",
    re.I,
)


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
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.tickets = await asyncio.to_thread(Tickets, config.STATE_DIR / "tickets.sqlite3")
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
        await watch(self.minecraft, self.assistant, self.send_to_discord, self.game_report)

    async def send_to_discord(self, content):
        channel = await self.channel(config.CHAT_CHANNEL_ID)
        await channel.send(discord.utils.escape_markdown(content[:1000]))

    async def game_report(self, player, text):
        number, _ = await asyncio.to_thread(self.tickets.register, f"minecraft:{player.lower()}", player)
        await self.send_to_discord(f"Жалоба #{number} из Minecraft · {player}: {text}")
        return number

    async def announce_in_game(self, member, text):
        if not is_admin(member):
            return "Объявления в Minecraft доступны администратору."
        text = " ".join(text.split())
        if not 1 <= len(text) <= 320:
            return "Введи текст объявления длиной от 1 до 320 символов."
        if re.fullmatch(r"[\w -]{1,40}\s+ге(?:й|и)[.!?]*", text, re.I):
            return "Для общего чата напиши объявление по делу, без выпадов в адрес игроков."
        try:
            reply = await self.minecraft.announce(text)
        except (MinecraftChatError, ValueError) as error:
            return f"Minecraft не отправил объявление: {error}"
        except Exception as error:
            logging.warning("Объявление Minecraft: %s", type(error).__name__)
            return "Отправку объявления через RCON подтвердить не удалось."
        logging.info("Объявление Minecraft запрошено участником %s", member.id)
        if reply:
            return f"Ответ Minecraft на say: {reply[:450]}"
        return "Команда say отправлена. Minecraft вернул пустой ответ, показ в чате не подтверждён."

    async def command_result(self, member, command, source, success=None):
        if announcement := re.fullmatch(r"/?say\s+(.+)", command.strip(), re.I):
            return await self.announce_in_game(member, announcement[1])
        try:
            result = await self.minecraft.admin_command(member, command, source)
            if success and re.fullmatch(r"Set the time to [0-9]+[.!]?", result.strip(), re.I):
                return success
            if result.strip().rstrip(".").casefold() == "no player was found":
                return "Minecraft не нашёл игрока. Проверь точный игровой ник и находится ли игрок на сервере."
            return result.strip()[:1500] or "Minecraft не вернул подтверждение выполнения."
        except PermissionError as error:
            return str(error)
        except Exception as error:
            logging.warning("RCON: %s", type(error).__name__)
            return "Minecraft RCON временно недоступен."

    @staticmethod
    def in_support(channel):
        parent = channel.parent if isinstance(channel, discord.Thread) else channel
        return getattr(parent, "category_id", None) == config.SUPPORT_CATEGORY_ID

    @staticmethod
    def can_reply(channel):
        permissions = channel.permissions_for(channel.guild.me)
        can_send = (
            permissions.send_messages_in_threads
            if isinstance(channel, discord.Thread)
            else permissions.send_messages
        )
        return permissions.view_channel and can_send

    async def welcome_ticket(self, channel):
        if channel.guild.id != config.GUILD_ID or not self.in_support(channel) or not self.can_reply(channel):
            return
        try:
            await channel.send(
                "Привет! Опиши, что случилось, когда началась проблема и какой текст ошибки видишь. "
                "Если уже пробовал что-то исправить, напиши что именно."
            )
        except discord.HTTPException as error:
            logging.warning("Приветствие заявки: HTTP %s", error.status)

    async def on_guild_channel_create(self, channel):
        if isinstance(channel, discord.TextChannel):
            await self.welcome_ticket(channel)

    async def on_thread_create(self, thread):
        await self.welcome_ticket(thread)

    async def register_support_message(self, message):
        number, created = await asyncio.to_thread(
            self.tickets.register, f"discord:{message.channel.id}", message.jump_url
        )
        if created:
            await message.channel.send(f"Заявка #{number} добавлена в очередь поддержки.")
        return created

    def ticket_form(self, message):
        if not message.author.bot or message.author.id == self.user.id:
            return ""
        for embed in message.embeds:
            footer = embed.footer.text or ""
            if not footer.casefold().startswith("ticket king"):
                continue
            description = embed.description or ""
            if "тикет открыт" in f"{embed.title or ''} {description}".casefold():
                fields = "\n".join(f"{field.name}: {field.value}" for field in embed.fields)
                # Put the answers first so the opening banner never displaces them.
                return "\n".join(filter(None, (fields, description))).strip()[:1600]
        return ""

    async def support_context(self, channel):
        try:
            async for message in channel.history(limit=25, oldest_first=True):
                if form := self.ticket_form(message):
                    break
            else:
                return ""
            recent = []
            async for message in channel.history(limit=6):
                if message.content and (not message.author.bot or message.author.id == self.user.id):
                    label = "Помощник" if message.author.bot else "Участник"
                    recent.append(f"{label}: {message.content[:160]}")
            return f"{form[:850]}\n\nПоследние реплики:\n" + "\n".join(reversed(recent))[-600:]
        except discord.HTTPException as error:
            logging.warning("История заявки %s: HTTP %s", channel.id, error.status)
        return ""

    async def on_ticket_form(self, message):
        if not self.in_support(message.channel) or not self.can_reply(message.channel):
            return
        if (form := self.ticket_form(message)) and await self.register_support_message(message):
            try:
                answer = await self.assistant.answer(
                    ("ticket", message.channel.id),
                    "Ответь автору этой заявки. Предложи первый шаг или уточни один недостающий факт.",
                    support=True, context=form,
                )
                answer = RCON_TAG.sub("", answer).strip() or support_fallback(form)
            except Exception as error:
                logging.warning("Первый ответ в заявке: %s", type(error).__name__)
                answer = support_fallback(form)
            await message.reply(answer, mention_author=False)

    async def on_message(self, message):
        if not message.guild or message.guild.id != config.GUILD_ID:
            return
        if message.author.bot:
            if message.author.id != self.user.id:
                await self.on_ticket_form(message)
            return

        channel = message.channel
        support = self.in_support(channel)
        mention = re.compile(rf"<@!?{self.user.id}>")
        directly_mentioned = bool(mention.search(message.content))
        addressed = support or channel.id == config.AI_CHANNEL_ID or directly_mentioned
        prompt = mention.sub("", message.content).strip()
        if not support and not directly_mentioned:
            if re.fullmatch(r"[A-Za-z0-9_]{1,16}:\s+.+", prompt, re.S):
                return
            if prompt.casefold().strip(" !?.,…") in {"ой", "ага", "ок", "окей", "понял", "поняла"}:
                return
        if channel.id == config.CHAT_CHANNEL_ID and prompt and not prompt.startswith(("!", "/")) and not ANNOUNCEMENT_REQUEST.fullmatch(prompt):
            try:
                await self.minecraft.tellraw("@a", f"[Discord] {message.author.display_name}: {prompt}")
            except Exception as error:
                logging.warning("Discord → Minecraft: %s", type(error).__name__)

        if not addressed:
            return
        if not self.can_reply(channel):
            if directly_mentioned:
                logging.warning("Discord: нет права отвечать в канале %s", channel.id)
            return
        if prompt.startswith(("!ai ", "/ai ")):
            prompt = prompt[4:].strip()
        elif prompt.startswith(("!", "/")):
            result = await self.command_result(message.author, prompt[1:], "prefix")
            await message.reply(result, mention_author=False)
            return
        if not prompt:
            if support and message.attachments:
                await message.reply("Опиши, пожалуйста, что на вложении и с чем нужна помощь.", mention_author=False)
            return

        if support:
            await self.register_support_message(message)
        if ANNOUNCEMENT_REQUEST.fullmatch(prompt) or any(map(has_action, requested_actions(prompt))):
            answer = await self.ai_answer(channel.id, message.author, prompt, support=support)
        else:
            async with channel.typing():
                answer = await self.ai_answer(channel.id, message.author, prompt, support=support)
        try:
            await message.reply(answer, mention_author=False)
        except discord.Forbidden:
            await channel.send(answer)

    async def publish_good_day(self, member):
        if not is_admin(member):
            return "Публикация в новости требует прав администратора."
        try:
            if config.NEWS_CHANNEL_ID:
                channel = await self.channel(config.NEWS_CHANNEL_ID)
            else:
                channels = [
                    channel for channel in member.guild.text_channels
                    if re.search(r"(?<!\w)новости(?!\w)", channel.name, re.I)
                ]
                if len(channels) != 1:
                    return "Укажи ID канала новостей в NEWS_CHANNEL_ID."
                channel = channels[0]
            embed = discord.Embed(
                title="☀️ Хороший день на Aeronafftik",
                description="Пусть сегодня взлетит всё, что вы строите. Хорошей игры и удачных полётов!",
                color=discord.Color.gold(),
            )
            post = await channel.send(embed=embed)
            logging.info("Новость опубликована по запросу участника %s", member.id)
            return f"Опубликовал [новость]({post.jump_url})."
        except (discord.HTTPException, ValueError) as error:
            logging.warning("Публикация новости: %s", type(error).__name__)
            return "Публикация не удалась. Проверь канал и права бота на отправку сообщений и эмбедов."

    async def start_result(self, member):
        try:
            return await self.minecraft.start_if_offline(member)
        except PermissionError as error:
            return str(error)
        except Exception as error:
            logging.warning("Запуск Minecraft: %s", error)
            return "Запуск не подтверждён. Проверь состояние и права ключа Panel API."

    async def ai_answer(self, channel_id, member, prompt, *, support=False):
        if announcement := ANNOUNCEMENT_REQUEST.fullmatch(prompt.strip()):
            return await self.announce_in_game(member, announcement[1])
        if re.match(r"^(?:выдай|выдать|дай)\s+(?:игроку\s+|[A-Za-z0-9_]{1,16}\s+[a-z0-9_.-]+:)", prompt.strip(), re.I) and not any(
            GIVE_REQUEST.fullmatch(part) for part in requested_actions(prompt)
        ):
            return "Формат: выдай игроку <ник> предмет <namespace:id> [число от 1 до 64]."
        parts = requested_actions(prompt)
        if any(map(has_action, parts)):
            results = []
            for part in dict.fromkeys(parts):
                if START_REQUEST.fullmatch(part):
                    results.append(await self.start_result(member))
                elif grant := GIVE_REQUEST.fullmatch(part):
                    player, item, count = grant.groups()
                    results.append(await self.command_result(
                        member, f"give {player} {item} {count or 1}", "give-request"
                    ))
                elif game_mode := gamemode_request(part):
                    mode, player = game_mode
                    results.append(await self.command_result(
                        member, f"gamemode {mode} {player}", "gamemode-request"
                    ))
                elif (rate := tick_request(part)) is not None:
                    if 1 <= rate <= 100:
                        result = await self.command_result(member, f"tick rate {rate}", "tick-request")
                        results.append(result)
                    else:
                        results.append("Укажи тикрейт от 1 до 100.")
                elif action := world_request(part):
                    command, success = action
                    results.append(await self.command_result(member, command, "world-request", success))
                elif GOOD_DAY_NEWS.fullmatch(part):
                    results.append(await self.publish_good_day(member))
                elif COMPLIMENT.fullmatch(part):
                    results.append("Ты красавчик 😎")
                else:
                    results.append(f"Уточни, что сделать: {discord.utils.escape_markdown(part[:150])}")
            return "\n".join(results)[:1900]
        try:
            context = ""
            if support:
                channel = self.get_channel(channel_id)
                if channel is not None and self.in_support(channel):
                    context = await self.support_context(channel)
            key = ("ticket", channel_id) if support else ("discord", channel_id, member.id)
            answer = await self.assistant.answer(key, prompt, support=support, context=context)
            return RCON_TAG.sub("", answer).strip() or "Уточни, чем помочь."
        except Exception as error:
            status = getattr(error, "status", None)
            logging.warning("Discord ИИ: %s, HTTP=%s", type(error).__name__, status)
            if support:
                return support_fallback(context, latest=prompt)
            return "Помощник временно недоступен. Попробуй позже."

    async def build_status(self):
        count, names, report = None, [], None
        try:
            report = await self.minecraft.resources()
        except Exception as error:
            logging.warning("Опрос панели: %s", error)
        state = report["state"] if report else None
        players_issue = "связь или порт"
        if state in (None, "running"):
            try:
                count, names = await self.minecraft.players()
            except Exception as error:
                if isinstance(error, ValueError):
                    players_issue = str(error)
                elif isinstance(error, ConnectionError) and "аутентификацию" in str(error):
                    players_issue = "пароль отклонён"
                elif isinstance(error, TimeoutError):
                    players_issue = "таймаут"
                logging.warning("Опрос игроков RCON: %s (%s)", players_issue, type(error).__name__)
        elif state in ("offline", "stopped"):
            count = 0
        running = state == "running" or count is not None and state is None
        now = datetime.now(config.TIMEZONE)
        date = now.date().isoformat()
        peak = max(count or 0, self.state.get("peak", 0) if self.state.get("date") == date else 0)
        self.state.update(date=date, peak=peak)
        if running:
            label, color = "ОНЛАЙН", discord.Color.green()
        elif state in ("offline", "stopped"):
            label, color = "ОФЛАЙН", discord.Color.red()
        elif state in ("starting", "stopping"):
            label = "ЗАПУСКАЕТСЯ" if state == "starting" else "ОСТАНАВЛИВАЕТСЯ"
            color = discord.Color.orange()
        else:
            label, color = "СТАТУС НЕИЗВЕСТЕН", discord.Color.orange()
        embed = discord.Embed(title=f"Aeronafftik · {label}", color=color, timestamp=now)
        if count is None:
            players = f"Нет данных о количестве ({players_issue})" if running else "Нет данных"
        else:
            players = f"{count} · " + ", ".join(names)[:990] if names else str(count)
        embed.add_field(name="Игроки", value=players, inline=False)
        embed.add_field(name="Пик за сутки", value=str(peak), inline=False)
        if running and report:
            for field, name, scale, limit, unit in (
                ("cpu", "CPU", 1, config.CPU_PERCENT, "%"),
                ("memory", "ОЗУ", 2**30, config.RAM_MIB / 1024, " ГиБ"),
                ("disk", "Диск", 2**30, config.DISK_GIB, " ГиБ"),
            ):
                value = report[field]
                if value is not None:
                    value /= scale
                    embed.add_field(
                        name=name, value=f"`{bar(value, limit)}` {value:.2f} / {limit:g}{unit}"
                    )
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


@bot.tree.command(name="capabilities", description="Список возможностей и команд Aeronafftik")
async def capabilities(interaction: discord.Interaction):
    await interaction.response.send_message(CAPABILITIES.strip(), ephemeral=True)


@bot.tree.command(name="ai", description="Задать вопрос помощнику Aeronafftik")
@app_commands.describe(question="Что хочешь спросить?")
async def ai(interaction: discord.Interaction, question: str = ""):
    if not question.strip():
        await interaction.response.send_message(
            "Добавь вопрос в поле question. Если поля нет, обнови Discord (Ctrl+R на ПК).",
            ephemeral=True,
        )
        return
    await interaction.response.defer(thinking=True)
    answer = await bot.ai_answer(interaction.channel_id, interaction.user, question, support=bot.in_support(interaction.channel))
    await interaction.followup.send(answer, allowed_mentions=NO_MENTIONS)


tech = app_commands.Group(name="tech", description="Диагностика и очередь техподдержки")
bot.tree.add_command(tech)


@tech.command(name="start", description="Запустить Minecraft, если панель подтверждает, что он выключен")
async def tech_start(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await interaction.followup.send(await bot.start_result(interaction.user), ephemeral=True)


@tech.command(name="survival", description="Включить выживание конкретному игроку Minecraft")
@app_commands.describe(player="Точный ник игрока Minecraft")
async def tech_survival(interaction: discord.Interaction, player: str):
    if not re.fullmatch(r"[A-Za-z0-9_]{1,16}", player):
        await interaction.response.send_message("Укажи точный ник игрока Minecraft.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    result = await bot.command_result(interaction.user, f"gamemode survival {player}", "tech-survival")
    await interaction.followup.send(result, ephemeral=True)


@tech.command(name="say", description="Отправить объявление в общий чат Minecraft")
@app_commands.describe(text="Текст объявления, до 320 символов")
async def tech_say(interaction: discord.Interaction, text: str):
    await interaction.response.defer(ephemeral=True, thinking=True)
    await interaction.followup.send(await bot.announce_in_game(interaction.user, text), ephemeral=True)


@tech.command(name="chat_test", description="Отправить тестовое сообщение игроку Minecraft")
@app_commands.describe(player="Точный ник игрока, который сейчас в Minecraft")
async def tech_chat_test(interaction: discord.Interaction, player: str):
    if not is_admin(interaction.user):
        await interaction.response.send_message("Команда доступна администратору.", ephemeral=True)
        return
    if not PLAYER.fullmatch(player):
        await interaction.response.send_message("Укажи точный игровой ник.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        reply = await bot.minecraft.tellraw(player, "[Aeronafftik] Проверка связи. Если видишь это, ответ в Minecraft дошёл.")
    except MinecraftChatError as error:
        result = f"Minecraft отклонил сообщение: {error}"
    except Exception as error:
        logging.warning("Проверка чата Minecraft: %s", type(error).__name__)
        result = f"Отправка по RCON не подтверждена ({type(error).__name__})."
    else:
        if reply:
            result = f"Ответ Minecraft: {reply[:500]}. Проверь, появилось ли сообщение в игровом чате."
        else:
            result = "Minecraft вернул пустой ответ на tellraw. Проверь, появилось ли тестовое сообщение в игровом чате."
    await interaction.followup.send(result, ephemeral=True)


@tech.command(name="status", description="Проверить панель, игровой порт, RCON и модель")
async def tech_status(interaction: discord.Interaction):
    if not is_admin(interaction.user):
        await interaction.response.send_message("Команда доступна сотрудникам с правами администратора.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)

    async def model_health():
        url = config.LLM_URL.removesuffix("/v1/chat/completions") + "/health"
        async with bot.session.get(url) as response:
            response.raise_for_status()

    panel, game, rcon, model = await asyncio.gather(
        bot.minecraft.resources(),
        status_players(config.MC_STATUS_HOST, config.MC_STATUS_PORT),
        bot.minecraft.admin_command(interaction.user, "list", "tech-status"),
        model_health(),
        return_exceptions=True,
    )
    panel_status = "Нет ответа" if isinstance(panel, Exception) else panel["state"] or "Метрики доступны"
    game_status = "Нет данных" if isinstance(game, Exception) else f"Игроков: {game[0]}"
    rcon_status = "Нет ответа" if isinstance(rcon, Exception) else "Команда list получила ответ"
    model_status = "Недоступна" if isinstance(model, Exception) else "Готова"
    await interaction.followup.send(
        f"**Панель** · {panel_status}\n**Minecraft Java** · {game_status}\n"
        f"**RCON** · {rcon_status}\n**Модель** · {model_status}",
        ephemeral=True,
    )


@tech.command(name="tickets", description="Показать активные заявки")
async def tech_tickets(interaction: discord.Interaction):
    if not is_admin(interaction.user):
        await interaction.response.send_message("Очередь доступна администраторам.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    rows = await asyncio.to_thread(bot.tickets.active)
    labels = {"open": "Новая", "working": "В работе"}
    text = "\n".join(f"#{number} · {labels[status]} · {subject}" for number, subject, status in rows)
    await interaction.followup.send(text or "Активных заявок нет.", ephemeral=True)


@tech.command(name="ticket", description="Взять заявку в работу или закрыть её")
@app_commands.choices(status=[
    app_commands.Choice(name="В работе", value="working"),
    app_commands.Choice(name="Закрыта", value="closed"),
])
async def tech_ticket(interaction: discord.Interaction, number: int, status: app_commands.Choice[str]):
    if not is_admin(interaction.user):
        await interaction.response.send_message("Менять статус могут администраторы.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    changed = await asyncio.to_thread(bot.tickets.update, number, status.value, interaction.user.id)
    text = f"Заявка #{number} · {status.name}" if changed else "Активная заявка с таким номером и другим статусом не найдена."
    await interaction.followup.send(text, ephemeral=True)


@bot.tree.error
async def command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CommandSignatureMismatch):
        message = "У Discord старая версия команды. Обнови Discord (Ctrl+R на ПК) и выбери команду заново."
    else:
        logging.warning("Команда Discord: %s", type(error).__name__)
        message = "Команда временно недоступна."
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


@bot.tree.command(name="rcon", description="Выполнить разрешённую команду Minecraft")
async def rcon(interaction: discord.Interaction, command: str):
    await interaction.response.defer(ephemeral=True)
    result = await bot.command_result(interaction.user, command, "slash")
    await interaction.followup.send(result, ephemeral=True, allowed_mentions=NO_MENTIONS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    bot.run(config.DISCORD_TOKEN, log_handler=None)

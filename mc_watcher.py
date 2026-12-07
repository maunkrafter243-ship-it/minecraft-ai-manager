import asyncio
import logging
import re
import time
import textwrap

from security import gamemode_request, tick_request, world_request

CHAT = re.compile(r"(?:^|: )(?:\[Not Secure\] )?<([A-Za-z0-9_]{1,16})> (.+)$")
EVENT = re.compile(r"(?:^|: )([A-Za-z0-9_]{1,16}) (joined|left) the game$")


REPORT = re.compile(
    r"^!(?:report|жалоба)\s+|\b(?:жалоб[аыу]|грифер\w*|читер\w*|"
    r"лаг(?:ает|ают|и|учий)|лаганул\w*|фриз(?:ит|ы|итcя)|краш\w*|"
    r"не могу (?:зайти|подключиться)|не пускает|таймаут|вылета(?:ет|ю)|"
    r"(?:сервер|мир) (?:завис\w*|упал|тормозит|не отвечает)|"
    r"(?:пропал\w*|исчез\w*) (?:весь )?(?:инвентар\w*|дирижабл\w*|предмет\w*)|"
    r"низк\w* (?:tps|тпс)|высок\w* пинг)\b",
    re.I,
)
SERVER_LOG = re.compile(
    r"^\[(?P<time>\d\d:\d\d:\d\d)\] \[[^\]\r\n]+/(?P<level>WARN|ERROR|FATAL)\]"
    r"(?: \[[^\]\r\n]*\])?: ?(?P<body>.*)$"
)
EXCEPTION_NAME = re.compile(r"\b([A-Za-z][A-Za-z0-9]*(?:Exception|Error))\b")


def server_alert(line):
    match = SERVER_LOG.match(line)
    if not match:
        return None
    clock, level, body = match.groups()
    if "can't keep up" in body.casefold() or "running behind" in body.casefold():
        issue = "Сервер отстаёт по тикам"
    elif level in {"ERROR", "FATAL"}:
        exception = EXCEPTION_NAME.search(body)
        issue = f"Ошибка {exception[1]}" if exception else "Ошибка в журнале сервера"
    else:
        return None
    return issue, f"Minecraft · {level} · {clock} · {issue}"


class LogCursor:
    def __init__(self):
        self.previous = None

    def update(self, snapshot):
        complete = snapshot.rpartition("\n")[0]
        if "\n" in snapshot:
            complete += "\n"
        previous, self.previous = self.previous, complete
        if previous is None:
            return []
        if complete.startswith(previous):
            return complete[len(previous):].splitlines()
        logging.info("Игровой лог сменился")
        return complete.splitlines()[-100:]


async def watch(minecraft, assistant, send_to_discord, game_report):
    cursor = LogCursor()
    questions = asyncio.Queue(maxsize=3)
    reports = asyncio.Queue(maxsize=20)
    alert_after = 0

    async def poll():
        nonlocal alert_after
        while True:
            try:
                for line in cursor.update(await minecraft.latest_log()):
                    if match := CHAT.search(line):
                        player, message = match.groups()
                        if REPORT.search(message):
                            if not reports.full():
                                reports.put_nowait((player, message))
                            else:
                                logging.warning("Очередь жалоб Minecraft заполнена")
                            continue
                        try:
                            async with asyncio.timeout(3):
                                await send_to_discord(f"{player}: {message}")
                        except Exception as error:
                            logging.warning("Пересылка чата Minecraft: %s", type(error).__name__)
                        address = re.match(r"^(?:!ai\s+|бот[, :]\s*|aeronafftik[, :]\s*)", message, re.I)
                        if address and not questions.full():
                            questions.put_nowait((player, message[address.end():]))
                    elif (alert := server_alert(line)) and time.monotonic() >= alert_after:
                        await send_to_discord(alert[1] + ". Подробности в журнале Minecraft.")
                        alert_after = time.monotonic() + 60
                    elif match := EVENT.search(line):
                        player, event = match.groups()
                        action = "вошёл на сервер" if event == "joined" else "вышел с сервера"
                        await send_to_discord(f"{player} {action}")
            except Exception as error:
                logging.warning("Игровой мост: %s", type(error).__name__)
            await asyncio.sleep(5)

    async def answer_questions():
        while True:
            player, prompt = await questions.get()
            try:
                if world_request(prompt) or tick_request(prompt) is not None or gamemode_request(prompt):
                    answer = "Настройки сервера может изменить администратор через /ai в Discord."
                else:
                    answer = await assistant.answer(("minecraft", player.lower()), prompt)
            except Exception as error:
                logging.warning("Игровой ИИ: %s", type(error).__name__)
                answer = "Помощник временно недоступен."
            try:
                for part in textwrap.wrap(answer, width=350, replace_whitespace=False):
                    await minecraft.tellraw(player, part)
            except Exception as error:
                logging.warning("Игровой ответ: %s", type(error).__name__)

    async def acknowledge_reports():
        while True:
            player, message = await reports.get()
            details = "Уточни, пожалуйста, где это случилось и лагает ли у других игроков."
            try:
                async with asyncio.timeout(4):
                    number = await game_report(player, message)
            except Exception as error:
                logging.warning("Доставка жалобы в Discord: %s", type(error).__name__)
                answer = "Вижу жалобу. Доставку в Discord подтвердить не удалось. " + details
            else:
                answer = f"Заявка #{number} передана в Discord. " + details
            try:
                await minecraft.tellraw(player, answer)
            except Exception as error:
                logging.warning("Ответ Minecraft игроку %s: %s", player, type(error).__name__)
            finally:
                reports.task_done()

    async with asyncio.TaskGroup() as group:
        group.create_task(poll())
        group.create_task(answer_questions())
        group.create_task(acknowledge_reports())

import asyncio
import logging
import re

from security import gamemode_request, tick_request, world_request

CHAT = re.compile(r"(?:^|: )(?:\[Not Secure\] )?<([A-Za-z0-9_]{1,16})> (.+)$")
EVENT = re.compile(r"(?:^|: )([A-Za-z0-9_]{1,16}) (joined|left) the game$")


REPORT = re.compile(
    r"^!(?:report|жалоба)\s+|\b(?:жалоб[аыу]|грифер\w*|читер\w*|"
    r"лаг(?:ает|ают|и)|краш\w*|не могу зайти|сервер завис)\b",
    re.I,
)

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

    async def poll():
        while True:
            try:
                for line in cursor.update(await minecraft.latest_log()):
                    if match := CHAT.search(line):
                        player, message = match.groups()
                        if REPORT.search(message):
                            number = await game_report(player, message)
                            if not reports.full():
                                reports.put_nowait((player, number))
                            continue
                        await send_to_discord(f"{player}: {message}")
                        address = re.match(r"^(?:!ai\s+|бот[, :]\s*|aeronafftik[, :]\s*)", message, re.I)
                        if address and not questions.full():
                            questions.put_nowait((player, message[address.end():]))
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
                await minecraft.tellraw(player, answer)
            except Exception as error:
                logging.warning("Игровой ответ: %s", type(error).__name__)

    async def acknowledge_reports():
        while True:
            player, number = await reports.get()
            try:
                await minecraft.tellraw(player, f"Заявка #{number} передана в Discord. Если можешь, уточни где и когда это случилось.")
            except Exception as error:
                logging.warning("Подтверждение жалобы: %s", type(error).__name__)

    async with asyncio.TaskGroup() as group:
        group.create_task(poll())
        group.create_task(answer_questions())
        group.create_task(acknowledge_reports())

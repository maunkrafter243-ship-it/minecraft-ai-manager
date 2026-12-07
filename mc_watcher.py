import asyncio
import logging
import re

from security import world_request

CHAT = re.compile(r"(?:^|: )(?:\[Not Secure\] )?<([A-Za-z0-9_]{1,16})> (.+)$")
EVENT = re.compile(r"(?:^|: )([A-Za-z0-9_]{1,16}) (joined|left) the game$")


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


async def watch(minecraft, assistant, send_to_discord):
    cursor = LogCursor()
    questions = asyncio.Queue(maxsize=3)

    async def poll():
        while True:
            try:
                for line in cursor.update(await minecraft.latest_log()):
                    if match := CHAT.search(line):
                        player, message = match.groups()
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
                if world_request(prompt):
                    answer = "Изменить время может администратор через /ai в Discord."
                else:
                    answer = await assistant.answer(("minecraft", player.lower()), prompt)
            except Exception as error:
                logging.warning("Игровой ИИ: %s", type(error).__name__)
                answer = "Помощник временно недоступен."
            try:
                await minecraft.tellraw(player, answer)
            except Exception as error:
                logging.warning("Игровой ответ: %s", type(error).__name__)

    async with asyncio.TaskGroup() as group:
        group.create_task(poll())
        group.create_task(answer_questions())

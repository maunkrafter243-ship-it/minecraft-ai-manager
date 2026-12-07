import asyncio
import json
import logging
import math
import re
import struct
import time

import config
import minecraft_status
from security import access_level, validate_rcon_call

COLOR = re.compile(r"§[0-9a-fk-orx]", re.IGNORECASE)
PLAYER = re.compile(r"[A-Za-z0-9_]{1,16}")


class MinecraftChatError(RuntimeError):
    """Minecraft explicitly rejected the chat command."""


CHAT_REJECTION = re.compile(
    r"no (?:player|entity) was found|unknown or incomplete command|unknown command|"
    r"incorrect argument|invalid (?:chat component|json)|expected .+ at position|"
    r"player .+ (?:not found|is offline)|no players? (?:found|matched)",
    re.I,
)

class Minecraft:
    def __init__(self, http):
        self.http = http
        self.lock = asyncio.Lock()
        self.power_lock = asyncio.Lock()
        self.start_requested_until = 0

    @staticmethod
    async def _packet(reader):
        (size,) = struct.unpack("<i", await reader.readexactly(4))
        if not 10 <= size <= 65_536:
            raise ValueError("Недопустимый размер ответа RCON")
        payload = await reader.readexactly(size)
        request_id, packet_type = struct.unpack_from("<ii", payload)
        if payload[-2:] != b"\0\0":
            raise ValueError("Некорректный ответ RCON")
        return request_id, packet_type, payload[8:-2]

    @staticmethod
    async def _request(writer, request_id, packet_type, text):
        payload = struct.pack("<ii", request_id, packet_type) + text.encode() + b"\0\0"
        writer.write(struct.pack("<i", len(payload)) + payload)
        await writer.drain()

    async def _send(self, command):
        async with asyncio.timeout(7), self.lock:
            reader, writer = await asyncio.open_connection(config.RCON_HOST, config.RCON_PORT)
            try:
                await self._request(writer, 1, 3, config.RCON_PASSWORD)
                request_id, packet_type, _ = await self._packet(reader)
                if (request_id, packet_type) == (1, 0):
                    request_id, packet_type, _ = await self._packet(reader)
                if (request_id, packet_type) != (1, 2):
                    raise ConnectionError("Minecraft отклонил RCON-аутентификацию")
                await self._request(writer, 2, 2, command)
                parts = bytearray()
                while True:
                    request_id, packet_type, body = await self._packet(reader)
                    if (request_id, packet_type) != (2, 0) or len(parts) > 65_536:
                        raise ValueError("Некорректный RCON-ответ на команду")
                    parts.extend(body)
                    if len(body) < 4096:
                        return parts.decode("utf-8", "replace")
            finally:
                writer.close()

    async def admin_command(self, member, raw, source):
        reply = await self._send(validate_rcon_call(member, raw, source))
        return COLOR.sub("", reply)

    async def announce(self, text):
        # The say command expands player selectors on the console. Keep these literal.
        plain = COLOR.sub("", text)
        plain = "".join(char for char in plain if char.isprintable())
        plain = re.sub(r"@(?=[paresn]\b|[paresn]\[)", "＠", plain).strip()
        if not plain:
            raise ValueError("Текст объявления пуст.")
        reply = COLOR.sub("", await self._send(f"say [Aeronafftik] {plain}")).strip()
        if CHAT_REJECTION.search(reply):
            logging.warning("Minecraft отклонил say: %r", reply[:240])
            raise MinecraftChatError(reply[:240])
        return reply

    async def tellraw(self, target, text):
        if target != "@a" and not PLAYER.fullmatch(target):
            raise ValueError("Недопустимый получатель Minecraft")
        clean = COLOR.sub("", text)
        payload = json.dumps({"text": clean[:350], "color": "aqua"}, ensure_ascii=True)
        reply = COLOR.sub("", await self._send(f"tellraw {target} {payload}")).strip()
        if CHAT_REJECTION.search(reply):
            logging.warning("Minecraft отклонил tellraw для %s: %r", target, reply[:240])
            raise MinecraftChatError(reply[:240])
        return reply

    async def players(self):
        try:
            return await minecraft_status.players(config.MC_STATUS_HOST, config.MC_STATUS_PORT)
        except (OSError, EOFError, ValueError) as error:
            logging.warning("Игровой статус Minecraft: %s (%s). Проверяю RCON.", type(error).__name__, error)

        reply = COLOR.sub("", await self._send("list"))
        match = re.fullmatch(
            r"There are (\d+) of (?:a max(?:imum)? of )?\d+ players online[.:]?(?:\s*:\s*)?\s*(.*)",
            reply.strip(), re.IGNORECASE | re.DOTALL,
        )
        if not match:
            logging.warning("RCON ответил, но формат list неизвестен: %r", reply[:240])
            raise ValueError("формат списка игроков")
        return int(match[1]), [name.strip() for name in match[2].split(",") if name.strip()]

    async def panel(self, endpoint):
        base = f"{config.PANEL_URL}/api/client/servers/{config.SERVER_ID}"
        headers = {"Authorization": f"Bearer {config.PANEL_API_KEY}", "Accept": "application/json"}
        async with self.http.get(f"{base}/{endpoint}", headers=headers, allow_redirects=False) as response:
            if response.status != 200:
                raise RuntimeError(f"Panel API HTTP {response.status}")
            data = await response.content.read(4_000_001)
            # read(n) may return a partial chunk.
            chunks = bytearray(data)
            async for chunk in response.content.iter_chunked(65536):
                chunks.extend(chunk)
                if len(chunks) > 4_000_000:
                    raise ValueError("Ответ Panel API превышает лимит")
            if len(chunks) > 4_000_000:
                raise ValueError("Ответ Panel API превышает лимит")
            return bytes(chunks)

    async def start_if_offline(self, member):
        if access_level(member) not in {"admin", "operator"}:
            raise PermissionError("Твоя роль не разрешает запуск сервера.")
        async with self.power_lock:
            if time.monotonic() < self.start_requested_until:
                return "Запуск уже запрошен. Дождись обновления статуса."
            state = (await self.resources())["state"]
            if state not in {"offline", "stopped"}:
                if state is None:
                    return "Панель не подтвердила, что сервер выключен."
                return "Панель сообщает, что сервер работает или меняет состояние."
            url = f"{config.PANEL_URL}/api/client/servers/{config.SERVER_ID}/power"
            headers = {"Authorization": f"Bearer {config.PANEL_API_KEY}"}
            async with self.http.post(
                url, headers=headers, json={"signal": "start"}, allow_redirects=False
            ) as response:
                if response.status not in {200, 202, 204}:
                    raise RuntimeError(f"Panel API HTTP {response.status}")
            self.start_requested_until = time.monotonic() + 60
            logging.info("Запуск Minecraft запрошен участником %s", member.id)
            return "Панель приняла запрос на запуск. Готовность сервера появится в статусе."

    async def resources(self):
        data = json.loads(await self.panel("resources"))
        attributes = data.get("attributes", data.get("data", data))
        attributes = attributes.get("attributes", attributes)
        resources = attributes.get("resources", attributes)
        state = next((
            value.lower()
            for section in (attributes, resources, data)
            for key in ("current_state", "state", "status")
            if isinstance(value := section.get(key), str)
            and value.lower() in {"running", "offline", "stopped", "starting", "stopping"}
        ), None)
        if state is None:
            logging.info("Panel API: состояние отсутствует, проверяю игровой статус")

        def metric(*keys):
            for key in keys:
                value = resources.get(key)
                if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
                    return value
            return None

        return {
            "state": state,
            "cpu": metric("cpu_absolute", "cpu_percent", "cpu"),
            "memory": metric("memory_bytes", "memory"),
            "disk": metric("disk_bytes", "disk"),
        }

    async def latest_log(self):
        return (await self.panel("files/contents?file=%2Flogs%2Flatest.log")).decode("utf-8", "replace")

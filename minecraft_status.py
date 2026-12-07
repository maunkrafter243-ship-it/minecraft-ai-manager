"""Read the player count from the Minecraft Java Server List Ping protocol."""

import asyncio
import json
import struct
from io import BytesIO


def encode_varint(value):
    encoded = bytearray()
    while value >= 128:
        encoded.append((value & 127) | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def frame(payload):
    return encode_varint(len(payload)) + payload


async def read_varint(read_byte):
    value = 0
    for shift in range(0, 35, 7):
        byte = await read_byte(1)
        if not byte:
            raise ValueError("Неполный VarInt в статусе Minecraft")
        value |= (byte[0] & 127) << shift
        if byte[0] < 128:
            return value
    raise ValueError("Недопустимый VarInt в статусе Minecraft")


async def players(host, port):
    address = host.encode("utf-8")
    # 767 is the Java 1.21 / 1.21.1 protocol version.
    handshake = b"\x00" + encode_varint(767) + frame(address) + struct.pack(">H", port) + b"\x01"
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_connection(host, port)
        try:
            writer.write(frame(handshake) + frame(b"\x00"))
            await writer.drain()
            length = await read_varint(reader.readexactly)
            if not 2 <= length <= 2_097_152:
                raise ValueError("Недопустимый размер статуса Minecraft")
            packet = BytesIO(await reader.readexactly(length))
        finally:
            writer.close()

    async def read_packet(size):
        return packet.read(size)

    if await read_varint(read_packet) != 0:
        raise ValueError("Неизвестный тип пакета статуса Minecraft")
    length = await read_varint(read_packet)
    if length != len(packet.getbuffer()) - packet.tell():
        raise ValueError("Некорректная длина JSON статуса Minecraft")
    response = json.loads(packet.read())
    player_data = response.get("players") if isinstance(response, dict) else None
    count = player_data.get("online") if isinstance(player_data, dict) else None
    if type(count) is not int or count < 0:
        raise ValueError("Статус Minecraft не сообщает число игроков")
    sample = player_data.get("sample")
    names = []
    if isinstance(sample, list):
        names = [
            entry["name"] for entry in sample
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        ]
    return count, names if len(names) == count else []

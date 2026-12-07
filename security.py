import logging
import re

import config

ADMIN_ROLE_ID = 1578441334153543812
OPERATOR_ROLE_ID = 1556988843771564169
PLAYER_NAME = r"[A-Za-z0-9_]{1,16}"
ITEM_ID = r"[a-z0-9_.-]+:[a-z0-9_./-]+"
ITEM_COUNT = r"(?:[1-9]|[1-5][0-9]|6[0-4])"
SURVIVAL = re.compile(rf"gamemode survival {PLAYER_NAME}")
START_REQUEST = re.compile(r"(?:запусти|включи) сервер[.!]?", re.I)
GIVE_REQUEST = re.compile(
    rf"(?:выдай|дай|выдать)\s+(?:игроку\s+)?({PLAYER_NAME})\s+(?:предмет\s+)?({ITEM_ID})(?:\s+({ITEM_COUNT}))?[.!]?",
    re.I,
)

ALLOWED = re.compile(
    rf"list|time (?:query (?:day|daytime|gametime)|set (?:day|night))|"
    rf"tick rate (?:[1-9][0-9]?|100)|gamemode (?:survival|creative|spectator) {PLAYER_NAME}|"
    rf"give {PLAYER_NAME} {ITEM_ID}(?: {ITEM_COUNT})?"
)


def access_level(member):
    guild = getattr(member, "guild", None)
    if not guild or guild.id != config.GUILD_ID or member.bot:
        return "none"
    roles = {role.id for role in member.roles}
    if member.id == guild.owner_id or ADMIN_ROLE_ID in roles:
        return "admin"
    return "operator" if OPERATOR_ROLE_ID in roles else "none"


def is_admin(member):
    return access_level(member) == "admin"


def validate_rcon_call(member, raw, source):
    command = raw.strip(" ").removeprefix("/")
    level = access_level(member)
    if (level == "admin" and ALLOWED.fullmatch(command)) or (
        level == "operator" and SURVIVAL.fullmatch(command)
    ):
        return command
    logging.warning("RCON отказ: источник=%s, участник=%s", source, getattr(member, "id", None))
    raise PermissionError("Твоя роль не разрешает эту команду или команда не поддерживается.")


WORLD_REQUESTS = {
    "сделай день": ("time set day", "Сделал день в Minecraft."),
    "сделай ночь": ("time set night", "Сделал ночь в Minecraft."),
}


def world_request(text):
    return WORLD_REQUESTS.get(" ".join(text.casefold().strip(" .!?").split()))


TICK_REQUEST = re.compile(
    r"(?:привет[ ,!.]+)?(?:сделай|поставь|установи|измени)\s+"
    r"(?:tick[ -]?rate|тик[ -]?рейт)\s+(?:на\s+)?([0-9]{1,5})[.! ]*",
    re.IGNORECASE,
)


def tick_request(text):
    match = TICK_REQUEST.fullmatch(text.strip().casefold())
    return int(match[1]) if match else None


GAMEMODE_REQUEST = re.compile(
    r"(?:включи|поставь|установи|сделай|переключи)\s+(?:игроку\s+)?([A-Za-z0-9_]{1,16})\s+"
    r"(?:режим(?:\s+игры)?\s+)?(выживания|выживание|survival|креатив(?:а)?|творчества|creative|наблюдателя|наблюдатель|spectator)[.!?]?",
    re.IGNORECASE,
)


def gamemode_request(text):
    match = GAMEMODE_REQUEST.fullmatch(text.strip())
    if match:
        mode_name = match[2].casefold()
        if mode_name in {"выживания", "выживание", "survival"}:
            mode = "survival"
        elif mode_name in {"наблюдателя", "наблюдатель", "spectator"}:
            mode = "spectator"
        else:
            mode = "creative"
        return mode, match[1]
    return None

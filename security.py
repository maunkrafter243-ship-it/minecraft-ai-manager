import logging
import re

import config

# Любая команда за пределами этого списка запрещена, включая варианты с namespace.
ALLOWED = re.compile(r"(?:list|time (?:query (?:day|daytime|gametime)|set (?:day|night))|tick rate (?:[1-9][0-9]?|100)|gamemode (?:survival|creative|spectator) [A-Za-z0-9_]{1,16})", re.ASCII)


def is_admin(member):
    guild = getattr(member, "guild", None)
    if not guild or guild.id != config.GUILD_ID or member.bot:
        return False
    permissions = member.guild_permissions
    roles = {role.id for role in member.roles if role.id != guild.id}
    return (
        permissions.administrator or permissions.manage_guild
        or member.id in config.ADMIN_USER_IDS or bool(roles & config.ADMIN_ROLE_IDS)
    )


def validate_rcon_call(member, raw, source):
    if is_admin(member):
        command = raw.strip(" ").removeprefix("/")
        if ALLOWED.fullmatch(command):
            return command
    logging.warning("RCON отказ: источник=%s, участник=%s", source, getattr(member, "id", None))
    raise PermissionError("Команда недоступна или требует прав администратора.")


WORLD_REQUESTS = {
    "сделай день": ("time set day", "Сделал день в Minecraft."),
    "сделай ночь": ("time set night", "Сделал ночь в Minecraft."),
}


def world_request(text):
    return WORLD_REQUESTS.get(" ".join(text.casefold().strip(" .!?").split()))


TICK_REQUEST = re.compile(
    r"(?:привет[ ,!.]+)?(?:сделай|поставь|установи|измени)\s+"
    r"(?:tick[ -]?rate|тик[ -]?рейт)\s+(?:на\s+)?([0-9]{1,5})[.! ]*",
    re.IGNORECASE | re.ASCII,
)


def tick_request(text):
    match = TICK_REQUEST.fullmatch(text.strip().casefold())
    return int(match[1]) if match else None


GAMEMODE_REQUEST = re.compile(
    r"(?:включи|поставь|установи)\s+(?:игроку\s+)?([A-Za-z0-9_]{1,16})\s+"
    r"(?:режим(?:\s+игры)?\s+)?(выживания|креатив(?:а)?|творчества|наблюдателя|spectator)[.!?]?",
    re.IGNORECASE | re.ASCII,
)


def gamemode_request(text):
    match = GAMEMODE_REQUEST.fullmatch(text.strip())
    if match:
        mode_name = match[2].casefold()
        if mode_name == "выживания":
            mode = "survival"
        elif mode_name in {"наблюдателя", "spectator"}:
            mode = "spectator"
        else:
            mode = "creative"
        return mode, match[1]
    return None

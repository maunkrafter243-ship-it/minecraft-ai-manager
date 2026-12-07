import logging
import re

import config

# Любая команда за пределами этого списка запрещена, включая варианты с namespace.
ALLOWED = re.compile(r"(?:list|time (?:query (?:day|daytime|gametime)|set (?:day|night)))", re.ASCII)


def validate_rcon_call(member, raw, source):
    guild = getattr(member, "guild", None)
    if member and guild and guild.id == config.GUILD_ID and not member.bot:
        permissions = member.guild_permissions
        roles = {role.id for role in member.roles if role.id != guild.id}
        authorized = (
            permissions.administrator or permissions.manage_guild
            or member.id in config.ADMIN_USER_IDS
            or bool(roles & config.ADMIN_ROLE_IDS)
        )
        if authorized:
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

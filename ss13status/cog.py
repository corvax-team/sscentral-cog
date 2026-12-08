import asyncio
import json
import logging
import os
from dataclasses import dataclass

import discord
from discord.ext import tasks
from redbot.core import Config, app_commands, commands

from .byond import topic
from .guildsync import start_guild_sync

log = logging.getLogger("red.ss13status")

CONFIG_ID = 0x55135747
UPDATE_SECONDS = 60
MAX_EMBEDS = 10


@dataclass
class Server:
    name: str
    port: int
    addresses: list
    hidden: list


@dataclass
class Settings:
    host: str
    channel_id: int
    guild_id: int
    servers: list

    @classmethod
    def from_env(cls):
        return cls(
            host=os.environ.get("SS13STATUS_HOST", "127.0.0.1"),
            channel_id=int(os.environ.get("SS13STATUS_CHANNEL", "0")),
            guild_id=int(os.environ.get("SSCENTRAL_GUILD_ID") or "0"),
            servers=_servers_from_env(),
        )


def _servers_from_env():
    raw = os.environ.get("SS13STATUS_SERVERS", "")
    if raw:
        return [Server(s["name"], int(s["port"]), s.get("addresses", []), s.get("hide", [])) for s in json.loads(raw)]
    addresses = os.environ.get("SS13STATUS_ADDRESSES", "")
    return [
        Server(
            os.environ.get("SS13STATUS_NAME", "SS13"),
            int(os.environ.get("SS13STATUS_PORT", "1337")),
            [a.strip() for a in addresses.split(";") if a.strip()],
            [],
        )
    ]


class StatusCard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.settings = Settings.from_env()
        self.config = Config.get_conf(self, identifier=CONFIG_ID, force_registration=True)
        self.config.register_global(message_id=0, message_ids={}, slash_hash="")
        self.messages = {}
        self.sync_task = None

    async def cog_load(self):
        self.refresh.start()

    def start_sync(self):
        self.sync_task = start_guild_sync(self.bot, self.settings.guild_id, self.config.slash_hash)

    async def cog_unload(self):
        self.refresh.cancel()
        if self.sync_task:
            self.sync_task.cancel()

    @app_commands.command()
    async def status(self, interaction: discord.Interaction):
        """Состояние серверов"""
        await interaction.response.defer(thinking=True)
        built = await asyncio.gather(*(self._build_embed(server) for server in self.settings.servers))
        embeds = [embed for embed, _ in built]
        for start in range(0, len(embeds), MAX_EMBEDS):
            await interaction.followup.send(embeds=embeds[start : start + MAX_EMBEDS])

    @tasks.loop(seconds=UPDATE_SECONDS)
    async def refresh(self):
        online = []
        for server in self.settings.servers:
            embed, players = await self._build_embed(server)
            await self._update_card(server, embed)
            if players is not None:
                online.append((server.name, players))
        await self._update_presence(online)

    @refresh.before_loop
    async def _wait_ready(self):
        await self.bot.wait_until_red_ready()

    async def _build_embed(self, server):
        try:
            data = await topic(self.settings.host, server.port, "?status")
        except (OSError, asyncio.TimeoutError):
            data = None
        if not data:
            embed = discord.Embed(title=server.name, color=0x95A5A6)
            embed.add_field(name="Состояние", value="Сервер недоступен или перезапускается", inline=False)
            return _with_addresses(embed, server), None

        players = int(data.get("players", 0))
        embed = discord.Embed(title=server.name, color=0x2ECC71)
        embed.add_field(name="Онлайн", value=_plural(players, "игрок", "игрока", "игроков"))
        embed.add_field(name="Карта", value=data.get("map_name", "?"))
        embed.add_field(name="Раунд", value=_round_text(data))
        if "security" not in server.hidden:
            embed.add_field(name="Уровень", value=_security(data.get("security_level")))
        if "shuttle" not in server.hidden:
            embed.add_field(name="Шаттл", value=_shuttle(data.get("shuttle_mode"), data.get("shuttle_timer")))
        embed.add_field(name="Админы онлайн", value=data.get("admins", "0"))
        return _with_addresses(embed, server), players

    async def _update_card(self, server, embed):
        channel = self.bot.get_channel(self.settings.channel_id)
        if not channel:
            return
        if server.name not in self.messages:
            self.messages[server.name] = await self._find_card(channel, server)
        message = self.messages[server.name]
        try:
            if message:
                await message.edit(embed=embed)
            else:
                message = await channel.send(embed=embed)
                self.messages[server.name] = message
                async with self.config.message_ids() as ids:
                    ids[server.name] = message.id
        except discord.NotFound:
            del self.messages[server.name]
        except discord.HTTPException as error:
            log.warning("status card update for %s failed: %s", server.name, error)

    async def _find_card(self, channel, server):
        ids = await self.config.message_ids()
        message_id = ids.get(server.name)
        # the single-server card predates per-server ids, adopt it for the first server
        if not message_id and server is self.settings.servers[0]:
            message_id = await self.config.message_id()
        if not message_id:
            return None
        try:
            return await channel.fetch_message(message_id)
        except discord.HTTPException:
            return None

    async def _update_presence(self, online):
        if online:
            text = ", ".join(f"{_plural(players, 'игрок', 'игрока', 'игроков')} на {name}" for name, players in online)
        else:
            text = "серверы недоступны"
        try:
            await self.bot.change_presence(activity=discord.Game(name=text))
        except discord.HTTPException:
            pass


def _with_addresses(embed, server):
    if server.addresses:
        embed.add_field(name="Подключение", value="\n".join(server.addresses), inline=False)
    embed.set_footer(text="Обновляется раз в минуту")
    return embed


def _round_text(data):
    round_id = data.get("round_id")
    seconds = int(float(data.get("round_duration", 0)))
    state = data.get("gamestate")
    if state in ("0", "1"):
        return "лобби"
    if state == "2":
        return "запускается"
    if state == "4":
        return "завершён"
    hours, minutes = divmod(seconds // 60, 60)
    duration = f"{hours} ч {minutes} мин" if hours else f"{minutes} мин"
    return f"#{round_id}, идёт {duration}" if round_id else f"идёт {duration}"


def _security(level):
    names = {"green": "зелёный", "blue": "синий", "red": "красный", "delta": "дельта"}
    return names.get((level or "").lower(), level or "?")


def _shuttle(mode, timer):
    if not mode or mode in ("idle", "recalled"):
        return "не вызван"
    seconds = int(float(timer or 0))
    clock = f"{seconds // 60}:{seconds % 60:02d}"
    if mode in ("igniting", "escape", "endgame: game over"):
        return f"улетел ({clock})" if mode != "endgame: game over" else "раунд окончен"
    if mode == "docked":
        return f"на станции, отлёт через {clock}"
    if mode == "stranded":
        return "не может прибыть"
    return f"вызван, прибытие через {clock}"


def _plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"

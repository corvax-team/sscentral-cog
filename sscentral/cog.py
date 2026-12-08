import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Optional

import aiohttp
import discord
from aiohttp import web
from redbot.core import app_commands, commands

from .admins import R_ADMIN, AdminDb, Refused, is_known_rank
from .api import Api
from .bans import (
    MAX_REMOVE_IDS, SERVER_ROLE, BanDb, ban_line, failure_text, match_roles, parse_term, plural, sync_text,
    term_text,
)
from .choices import (
    MAX_CHOICES, TtlCache, announced_pairs, ban_group_pairs, ckey_pairs, complete_segment, fit, group_bans,
    parse_ids, time_pairs,
)
from .dbfeed import DbFeed
from .gamedb import GameDb
from .gametopic import GameServer, TopicError
from .guildsync import start_guild_sync
from .store import LinkConflict, Store, canonical_ckey
from .tickets import TicketRelay

log = logging.getLogger("red.sscentral")

APPLY_NOTE = "В игре применится в следующем раунде или после Reload Admins"
NOT_STAFF = "Команда для администрации: нужен привязанный к Discord ckey с правом ADMIN в игре"
OWNER_ONLY = "Тиры меняет только владелец бота"
NO_MENTIONS = discord.AllowedMentions.none()
PUBLIC_DEFER = "sscentral_public_defer"
AUTOCOMPLETE_SECONDS = 2.5
ROLES_REFRESH_SECONDS = 600
CKEY = "ckey игрока"
DAYS = "Срок в днях, 0 значит бессрочно"


@dataclass
class Settings:
    api_token: str
    client_id: str
    client_secret: str
    public_url: str
    guild_id: int
    server_type: str
    port: int
    bans_channel_id: int
    bans_show_admin: bool
    tickets_channel_id: int
    db_feeds: list

    @property
    def redirect_uri(self):
        return f"{self.public_url}/oauth/callback"

    @classmethod
    def from_env(cls):
        return cls(
            api_token=_required("SSCENTRAL_API_TOKEN"),
            client_id=_required("SSCENTRAL_CLIENT_ID"),
            client_secret=_required("SSCENTRAL_CLIENT_SECRET"),
            public_url=_required("SSCENTRAL_PUBLIC_URL").rstrip("/"),
            guild_id=int(_required("SSCENTRAL_GUILD_ID")),
            server_type=os.environ.get("SSCENTRAL_SERVER_TYPE", "default"),
            port=int(os.environ.get("SSCENTRAL_PORT", "8440")),
            bans_channel_id=int(os.environ.get("SSCENTRAL_BANS_CHANNEL", "0")),
            bans_show_admin=os.environ.get("SSCENTRAL_BANS_SHOW_ADMIN", "false").lower() == "true",
            tickets_channel_id=int(os.environ.get("SSCENTRAL_TICKETS_CHANNEL", "0")),
            db_feeds=json.loads(os.environ.get("SSCENTRAL_DB_FEEDS") or "[]"),
        )


class SSCentral(commands.Cog):
    central = app_commands.Group(
        name="central",
        description="Управление SS Central",
        guild_only=True,
    )
    whitelist = app_commands.Group(name="whitelist", description="Вайтлист", parent=central)
    tier = app_commands.Group(name="tier", description="Тиры подписки", parent=central)
    admin = app_commands.Group(name="admin", description="Администрация сервера", parent=central)
    ban = app_commands.Group(name="ban", description="Баны игроков", parent=central)

    def __init__(self, bot):
        self.bot = bot
        self.settings = Settings.from_env()
        self.store = Store(self)
        self.tickets = TicketRelay(bot, self.settings.tickets_channel_id)
        self.gamedb = GameDb()
        self.admindb = AdminDb()
        self.game = GameServer()
        self.bandb = BanDb(self.admindb, self.game.port)
        self.session = None
        self.runner = None
        self.feed_tasks = []
        self.sync_task = None
        self.background = set()
        self.lookups = TtlCache(30)
        self.active_bans = TtlCache(15)
        self.roles_checked = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession()
        api = Api(self.bot, self.store, self.settings, self.session, self.announce_ban, self.tickets.handle)
        self.runner = web.AppRunner(api.build_app())
        await self.runner.setup()
        await web.TCPSite(self.runner, "0.0.0.0", self.settings.port).start()
        await self.gamedb.connect()
        await self.admindb.connect()
        if self.gamedb.pool:
            for feed in self.settings.db_feeds:
                on_ticket = self.tickets.handle if feed.get("tickets", True) else None
                relay = DbFeed(self.gamedb, feed["server"], feed["database"], self.announce_ban, on_ticket)
                self.feed_tasks.append(asyncio.create_task(relay.run()))

    def start_sync(self):
        self.sync_task = start_guild_sync(self.bot, self.settings.guild_id, self.store.config.slash_hash)

    async def cog_unload(self):
        for task in [*self.feed_tasks, *self.background, self.sync_task]:
            if task:
                task.cancel()
        if self.runner:
            await self.runner.cleanup()
        if self.session:
            await self.session.close()
        await self.gamedb.close()
        await self.admindb.close()

    async def interaction_check(self, interaction):
        if await self._is_staff(interaction):
            return True
        raise app_commands.UserFeedbackCheckFailure(NOT_STAFF)

    @central.command()
    @app_commands.describe(member="Участник Discord", ckey=CKEY)
    async def link(self, interaction: discord.Interaction, member: discord.Member, ckey: str):
        """Привязать Discord к ckey"""
        ckey = canonical_ckey(ckey)
        try:
            await self.store.link(ckey, member.id)
        except LinkConflict as conflict:
            taken = "Этот ckey" if str(conflict) == "ckey" else "Этот Discord"
            await self._refuse(interaction, f"{taken} уже привязан, сначала сделайте unlink")
            return
        await self._reply(interaction, f"{member.mention} привязан к `{ckey}`")

    @central.command()
    @app_commands.describe(ckey="Привязанный ckey")
    async def unlink(self, interaction: discord.Interaction, ckey: str):
        """Отвязать Discord от ckey"""
        ckey = canonical_ckey(ckey)
        if not await self.store.unlink(ckey):
            await self._refuse(interaction, f"`{ckey}` не был привязан")
            return
        await self._reply(interaction, f"`{ckey}` отвязан")

    @central.command()
    @app_commands.describe(member="Участник Discord", ckey="Привязанный ckey")
    async def whois(
        self, interaction: discord.Interaction, member: Optional[discord.Member] = None, ckey: Optional[str] = None
    ):
        """Показать привязку, вайтлист и тир игрока"""
        if (member is None) == (ckey is None):
            await self._refuse(interaction, "Укажите либо участника, либо ckey")
            return
        if member:
            player = await self.store.player_by_discord(member.id)
        else:
            player = await self.store.player_by_ckey(canonical_ckey(ckey))
        if not player:
            await self._refuse(interaction, "Привязка не найдена")
            return
        await self._reply(interaction, await self._describe(player), private=True)

    @whitelist.command(name="add")
    @app_commands.describe(ckey=CKEY, days=DAYS)
    async def whitelist_add(self, interaction: discord.Interaction, ckey: str, days: app_commands.Range[int, 0] = 0):
        """Добавить в вайтлист, 0 дней значит бессрочно"""
        ckey = canonical_ckey(ckey)
        admin = await self._ckey_of(interaction.user)
        await self.store.add_whitelist(ckey, admin, self.settings.server_type, days)
        await self._reply(interaction, f"`{ckey}` добавлен в вайтлист {_term(days)}")

    @whitelist.command(name="remove")
    @app_commands.describe(ckey="ckey из вайтлиста", reason="Причина", days=DAYS)
    async def whitelist_remove(
        self, interaction: discord.Interaction, ckey: str, reason: str, days: app_commands.Range[int, 0] = 0
    ):
        """Выписать из вайтлиста, 0 дней значит бессрочно"""
        ckey = canonical_ckey(ckey)
        admin = await self._ckey_of(interaction.user)
        await self.store.add_whitelist_ban(ckey, admin, self.settings.server_type, days, reason)
        await self._reply(interaction, f"`{ckey}` выписан из вайтлиста {_term(days)}")

    @whitelist.command(name="list")
    async def whitelist_list(self, interaction: discord.Interaction):
        """Показать активный вайтлист"""
        entries = await self.store.whitelist(self.settings.server_type)
        ckeys = sorted({e["player_ckey"] for e in entries})
        await self._reply(interaction, _listing("Вайтлист", ckeys), private=True)

    @tier.command(name="set")
    @app_commands.describe(ckey=CKEY, tier="Номер тира", days=DAYS)
    async def tier_set(
        self, interaction: discord.Interaction, ckey: str, tier: int, days: app_commands.Range[int, 0] = 0
    ):
        """Выдать тир, 0 дней значит бессрочно, только владелец бота"""
        if not await self._owner(interaction):
            return
        ckey = canonical_ckey(ckey)
        await self.store.set_tier(ckey, tier, days)
        await self._reply(interaction, f"`{ckey}` получил тир {tier} {_term(days)}")

    @tier.command(name="clear")
    @app_commands.describe(ckey="ckey с тиром")
    async def tier_clear(self, interaction: discord.Interaction, ckey: str):
        """Снять тир, только владелец бота"""
        if not await self._owner(interaction):
            return
        ckey = canonical_ckey(ckey)
        if not await self.store.clear_tier(ckey):
            await self._refuse(interaction, f"У `{ckey}` нет активного тира")
            return
        await self._reply(interaction, f"Тир `{ckey}` снят")

    @tier.command(name="list")
    async def tier_list(self, interaction: discord.Interaction):
        """Показать активные тиры"""
        entries = await self.store.donates()
        lines = [f"{e['player_ckey']}: {e['tier']}" for e in entries]
        await self._reply(interaction, _listing("Тиры", sorted(lines)), private=True)

    @central.command()
    @app_commands.describe(ckey=CKEY)
    async def bans(self, interaction: discord.Interaction, ckey: str):
        """Показать баны игрока, полученные от сервера"""
        ckey = canonical_ckey(ckey)
        entries = await self.store.bans(ckey)
        lines = [_ban_line(e) for e in entries[-15:]]
        await self._reply(interaction, _listing(f"Баны {ckey}", lines), private=True)

    @central.command()
    @app_commands.describe(ckey=CKEY)
    async def notes(self, interaction: discord.Interaction, ckey: str):
        """Заметки администрации об игроке"""
        if not await self._gamedb_ready(interaction):
            return
        await self._defer(interaction, private=True)
        ckey = canonical_ckey(ckey)
        notes = await self.gamedb.notes(ckey)
        if not notes:
            await self._reply(interaction, f"У `{ckey}` нет заметок", private=True)
            return
        embed = discord.Embed(title=f"Заметки: {ckey}", color=0x9B59B6)
        for note in notes:
            when = note["timestamp"].strftime("%d.%m.%Y %H:%M")
            flags = f" [{_severity(note['severity'])}]" if note["severity"] and note["severity"] != "none" else ""
            secret = " (скрытая)" if note["secret"] else ""
            embed.add_field(name=f"{when} {note['adminckey']}{flags}{secret}", value=note["text"][:1000], inline=False)
        embed.set_footer(text=f"Последние {len(notes)}")
        await self._reply(interaction, embed=embed, private=True)

    @central.command()
    @app_commands.describe(ckey=CKEY)
    async def player(self, interaction: discord.Interaction, ckey: str):
        """Сводка по игроку из базы сервера"""
        if not await self._gamedb_ready(interaction):
            return
        await self._defer(interaction, private=True)
        ckey = canonical_ckey(ckey)
        info = await self.gamedb.player(ckey)
        if not info:
            await self._reply(interaction, f"`{ckey}` ни разу не заходил на сервер", private=True)
            return
        counts = await self.gamedb.counts(ckey)
        playtime = await self.gamedb.playtime(ckey)
        living = sum(r["minutes"] for r in playtime if r["job"] == "Living")
        roles = _roles_block(playtime)
        link = await self.store.player_by_ckey(ckey)
        embed = discord.Embed(title=f"Игрок: {ckey}", color=0x3498DB)
        embed.add_field(name="BYOND", value=info["byond_key"] or ckey)
        embed.add_field(name="Discord", value=f"<@{link['discord_id']}>" if link else "не привязан")
        embed.add_field(name="Аккаунт создан", value=str(info["accountjoindate"] or "?"))
        embed.add_field(name="Первый вход", value=f"{info['firstseen']:%d.%m.%Y} (раунд {info['firstseen_round_id']})")
        embed.add_field(name="Последний вход", value=f"{info['lastseen']:%d.%m.%Y} (раунд {info['lastseen_round_id']})")
        embed.add_field(name="Наиграно", value=f"{living // 60} ч")
        embed.add_field(name="Заметки", value=str(counts["notes"]))
        embed.add_field(name="Баны", value=f"{counts['active_bans']} активных, {counts['total_bans']} всего")
        if roles:
            embed.add_field(name="Роли", value=roles, inline=False)
        await self._reply(interaction, embed=embed, private=True)

    @central.command()
    @app_commands.describe(ckey=CKEY)
    async def alts(self, interaction: discord.Interaction, ckey: str):
        """Другие ckey с тех же подключений"""
        if not await self._gamedb_ready(interaction):
            return
        await self._defer(interaction, private=True)
        ckey = canonical_ckey(ckey)
        rows = await self.gamedb.alts(ckey)
        if not rows:
            await self._reply(interaction, f"Совпадений по подключениям для `{ckey}` нет", private=True)
            return
        lines = []
        for row in rows:
            how = " и ".join(x for x, ok in (("IP", row["same_ip"]), ("CID", row["same_cid"])) if ok)
            lines.append(f"{row['ckey']}: {how}, последний раз {row['last_seen']:%d.%m.%Y}")
        await self._reply(interaction, _listing(f"Возможные альты {ckey}", lines), private=True)

    @admin.command(name="list")
    async def admin_list(self, interaction: discord.Interaction):
        """Администраторы и их ранги"""
        if not await self._admindb_ready(interaction):
            return
        await self._defer(interaction, private=True)
        admins = await self.admindb.admins()
        ranks = await self.admindb.ranks()
        lines = [_admin_line(admin, ranks) for admin in admins]
        await self._reply(interaction, _listing("Администрация", lines), private=True)

    @admin.command(name="ranks")
    async def admin_ranks(self, interaction: discord.Interaction):
        """Ранги, которые можно выдать"""
        if not await self._admindb_ready(interaction):
            return
        await self._defer(interaction, private=True)
        ranks = await self.admindb.ranks()
        await self._reply(interaction, _listing("Ранги", sorted(ranks)), private=True)

    @admin.command(name="set")
    @app_commands.describe(ckey=CKEY, rank="Ранг, несколько рангов через +")
    async def admin_set(self, interaction: discord.Interaction, ckey: str, rank: str):
        """Выдать или сменить ранг, несколько рангов через +"""
        if not await self._admindb_ready(interaction):
            return
        await self._defer(interaction)
        ckey = canonical_ckey(ckey)
        editor = await self._linked_ckey(interaction.user)
        try:
            old_rank, new_rank = await self.admindb.set_rank(editor, ckey, rank)
        except Refused as refusal:
            await self._refuse(interaction, str(refusal))
            return
        self.lookups.clear()
        change = f"ранг сменён с {old_rank} на {new_rank}" if old_rank else f"выдан ранг {new_rank}"
        await self._reply(interaction, f"`{ckey}`: {change}. {await self._admins_applied_note(editor)}")

    @admin.command(name="remove")
    @app_commands.describe(ckey="ckey администратора")
    async def admin_remove(self, interaction: discord.Interaction, ckey: str):
        """Убрать из администрации"""
        if not await self._admindb_ready(interaction):
            return
        await self._defer(interaction)
        ckey = canonical_ckey(ckey)
        editor = await self._linked_ckey(interaction.user)
        try:
            old_rank = await self.admindb.remove(editor, ckey)
        except Refused as refusal:
            await self._refuse(interaction, str(refusal))
            return
        self.lookups.clear()
        note = await self._admins_applied_note(editor)
        await self._reply(interaction, f"`{ckey}` убран из администрации, был {old_rank}. {note}")

    @ban.command(name="add")
    @app_commands.describe(ckey=CKEY, time="Срок: 30m, 12h, 3d, 2w или perma", reason="Причина бана")
    async def ban_add(self, interaction: discord.Interaction, ckey: str, time: str, reason: str):
        """Забанить на сервере, срок 30m, 12h, 3d, 2w или perma"""
        await self._place_ban(interaction, ckey, time, None, reason)

    @ban.command(name="job")
    @app_commands.describe(
        ckey=CKEY, time="Срок: 30m, 12h, 3d, 2w или perma", roles="Роли через запятую", reason="Причина бана"
    )
    async def ban_job(self, interaction: discord.Interaction, ckey: str, time: str, roles: str, reason: str):
        """Забанить в ролях, роли через запятую"""
        await self._place_ban(interaction, ckey, time, roles, reason)

    @ban.command(name="remove")
    @app_commands.describe(ids="Бан из списка или id через пробел или запятую")
    async def ban_remove(self, interaction: discord.Interaction, ids: str):
        """Снять баны по id"""
        if not await self._admindb_ready(interaction):
            return
        numbers = parse_ids(ids)
        if not numbers or any(i <= 0 for i in numbers) or len(numbers) > MAX_REMOVE_IDS:
            text = f"Укажите от 1 до {MAX_REMOVE_IDS} id банов, например: /central ban remove 12 13"
            await self._refuse(interaction, text)
            return
        await self._defer(interaction)
        editor = await self._linked_ckey(interaction.user)
        try:
            lifted = await self.bandb.remove(editor, numbers, await self.game.round_id())
        except Refused as refusal:
            await self._refuse(interaction, str(refusal))
            return
        self.active_bans.clear()
        names = ", ".join(f"#{row['id']} `{row['ckey']}` ({row['role'] or SERVER_ROLE})" for row in lifted)
        outcome = await self._ban_outcome([row["id"] for row in lifted], editor, "Снятие")
        await self._reply(interaction, f"Сняты баны: {names}. {outcome}")

    @ban.command(name="list")
    @app_commands.describe(ckey=CKEY)
    async def ban_list(self, interaction: discord.Interaction, ckey: str):
        """Активные баны игрока"""
        if not await self._admindb_ready(interaction):
            return
        await self._defer(interaction, private=True)
        ckey = canonical_ckey(ckey)
        rows = await self.bandb.active(ckey)
        await self._reply(interaction, _listing(f"Активные баны {ckey}", [ban_line(row) for row in rows]), private=True)

    @central.command()
    @app_commands.describe(ban_id="id бана или all")
    async def reannounce(self, interaction: discord.Interaction, ban_id: str):
        """Повторно отправить бан в канал банов, id бана или all"""
        entries = await self.store.bans()
        if ban_id != "all":
            entries = [e for e in entries if str(e["id"]) == ban_id]
        if not entries:
            await self._refuse(interaction, "Бан не найден")
            return
        await self._defer(interaction)
        for entry in entries:
            await self.announce_ban(entry)
        await self._reply(interaction, f"Отправлено: {len(entries)}")

    @link.autocomplete("ckey")
    @whitelist_add.autocomplete("ckey")
    @tier_set.autocomplete("ckey")
    @notes.autocomplete("ckey")
    @player.autocomplete("ckey")
    @alts.autocomplete("ckey")
    @admin_set.autocomplete("ckey")
    @ban_add.autocomplete("ckey")
    @ban_job.autocomplete("ckey")
    async def _player_choices(self, interaction, current):
        return await self._complete(interaction, self._player_pairs, current)

    @unlink.autocomplete("ckey")
    @whois.autocomplete("ckey")
    async def _linked_choices(self, interaction, current):
        return await self._complete(interaction, self._linked_pairs, current)

    @whitelist_remove.autocomplete("ckey")
    async def _whitelisted_choices(self, interaction, current):
        return await self._complete(interaction, self._whitelisted_pairs, current)

    @tier_clear.autocomplete("ckey")
    async def _tiered_choices(self, interaction, current):
        return await self._complete(interaction, self._tiered_pairs, current)

    @bans.autocomplete("ckey")
    async def _reported_choices(self, interaction, current):
        return await self._complete(interaction, self._reported_pairs, current)

    @admin_remove.autocomplete("ckey")
    async def _admin_choices(self, interaction, current):
        return await self._complete(interaction, self._admin_pairs, current)

    @admin_set.autocomplete("rank")
    async def _rank_choices(self, interaction, current):
        return await self._complete(interaction, self._rank_pairs, current)

    @ban_add.autocomplete("time")
    @ban_job.autocomplete("time")
    async def _time_choices(self, interaction, current):
        return await self._complete(interaction, self._time_pairs, current)

    @ban_job.autocomplete("roles")
    async def _role_choices(self, interaction, current):
        return await self._complete(interaction, self._role_pairs, current)

    @ban_remove.autocomplete("ids")
    async def _ban_group_choices(self, interaction, current):
        return await self._complete(interaction, self._ban_group_pairs, current)

    @ban_list.autocomplete("ckey")
    async def _banned_choices(self, interaction, current):
        return await self._complete(interaction, self._banned_pairs, current)

    @reannounce.autocomplete("ban_id")
    async def _announced_choices(self, interaction, current):
        return await self._complete(interaction, self._announced_pairs, current)

    async def _complete(self, interaction, produce, current):
        # a slow source keeps loading into its cache after the answer deadline
        task = asyncio.ensure_future(self._staff_pairs(interaction, produce, current))
        try:
            pairs = await asyncio.wait_for(asyncio.shield(task), AUTOCOMPLETE_SECONDS)
        except Exception:
            task.add_done_callback(_consume)
            log.debug("autocomplete for %s gave up", interaction.command, exc_info=True)
            return []
        return [app_commands.Choice(name=name, value=value) for name, value in fit(pairs)]

    async def _staff_pairs(self, interaction, produce, current):
        if not await self._is_staff(interaction):
            return []
        return await produce(current)

    async def _player_pairs(self, current):
        prefix = canonical_ckey(current)
        ckeys = []
        if self.gamedb.pool:
            try:
                ckeys = await self.lookups.get(
                    ("players", prefix), lambda: self.gamedb.ckeys_starting(prefix, MAX_CHOICES)
                )
            except Exception as error:
                log.debug("player lookup failed: %s", error)
        if not ckeys:
            ckeys = sorted(await self.store.config.players())
        return ckey_pairs(prefix, ckeys)

    async def _linked_pairs(self, current):
        return ckey_pairs(canonical_ckey(current), sorted(await self.store.config.players()))

    async def _whitelisted_pairs(self, current):
        entries = await self.store.whitelist(self.settings.server_type)
        return ckey_pairs(canonical_ckey(current), sorted({e["player_ckey"] for e in entries}))

    async def _tiered_pairs(self, current):
        entries = await self.store.donates()
        return ckey_pairs(canonical_ckey(current), sorted({e["player_ckey"] for e in entries}))

    async def _reported_pairs(self, current):
        entries = await self.store.bans()
        return ckey_pairs(canonical_ckey(current), sorted({e["player_ckey"] for e in entries}))

    async def _admin_pairs(self, current):
        if not self.admindb.pool:
            return []
        admins = await self.lookups.get(("admins",), self.admindb.admins)
        return ckey_pairs(canonical_ckey(current), [admin["ckey"] for admin in admins])

    async def _rank_pairs(self, current):
        if not self.admindb.pool:
            return []
        ranks = await self.lookups.get(("ranks",), self.admindb.ranks)
        return complete_segment(current, sorted(ranks), "+", "+")

    async def _time_pairs(self, current):
        return time_pairs(current)

    async def _role_pairs(self, current):
        roles = await self.store.ban_roles()
        refresh = self._refresh_roles_when_stale()
        if not roles and refresh:
            await asyncio.shield(refresh)
            roles = await self.store.ban_roles()
        return complete_segment(current, roles, ",", ", ")

    def _refresh_roles_when_stale(self):
        now = monotonic()
        if self.roles_checked is not None and now - self.roles_checked < ROLES_REFRESH_SECONDS:
            return None
        self.roles_checked = now
        task = asyncio.create_task(self._refresh_roles())
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    async def _refresh_roles(self):
        try:
            await self.store.set_ban_roles(await self.game.ban_roles())
        except TopicError as error:
            log.debug("ban roles refresh failed: %s", error.kind)

    async def _ban_group_pairs(self, current):
        if not self.admindb.pool:
            return []
        rows = await self.active_bans.get(("recent",), self.bandb.recent_active)
        return ban_group_pairs(current, group_bans(rows))

    async def _banned_pairs(self, current):
        prefix = canonical_ckey(current)
        banned = []
        if self.admindb.pool:
            banned = await self.active_bans.get(
                ("ckeys", prefix), lambda: self.bandb.active_ckeys(prefix, MAX_CHOICES)
            )
        return ckey_pairs(prefix, banned) + await self._player_pairs(current)

    async def _announced_pairs(self, current):
        return announced_pairs(current, await self.store.bans())

    async def _is_staff(self, interaction):
        user = interaction.user
        if await self.bot.is_owner(user):
            return True
        if not isinstance(user, discord.Member):
            return False
        if interaction.permissions.manage_guild or await self.bot.is_admin(user):
            return True
        return await self.lookups.get(("staff", user.id), lambda: self._is_game_admin(user))

    async def _is_game_admin(self, member):
        ckey = await self._linked_ckey(member)
        if not ckey or not self.admindb.pool:
            return False
        try:
            return bool(await self.admindb.rights_of(ckey) & R_ADMIN)
        except Exception:
            log.warning("game admin check failed", exc_info=True)
            return False

    async def _refuse(self, interaction, text):
        await self._reply(interaction, text, private=True)

    async def _reply(self, interaction, content=None, *, embed=None, private=False):
        message = {"allowed_mentions": NO_MENTIONS}
        if content is not None:
            message["content"] = content
        if embed is not None:
            message["embed"] = embed
        if not interaction.response.is_done():
            await interaction.response.send_message(ephemeral=private, **message)
            return
        if private and interaction.extras.pop(PUBLIC_DEFER, False):
            # the first followup would replace the public "thinking" message and ignore ephemeral
            await interaction.delete_original_response()
        await interaction.followup.send(ephemeral=private, **message)

    async def _defer(self, interaction, private=False):
        interaction.extras[PUBLIC_DEFER] = not private
        await interaction.response.defer(ephemeral=private, thinking=True)

    async def _owner(self, interaction):
        if await self.bot.is_owner(interaction.user):
            return True
        await self._refuse(interaction, OWNER_ONLY)
        return False

    async def _gamedb_ready(self, interaction):
        if self.gamedb.pool:
            return True
        await self._refuse(interaction, "База сервера не подключена")
        return False

    async def _admindb_ready(self, interaction):
        if self.admindb.pool:
            return True
        await self._refuse(interaction, "Доступ к администрации в базе не настроен")
        return False

    async def _linked_ckey(self, member):
        player = await self.store.player_by_discord(member.id)
        return player["ckey"] if player else None

    async def _admins_applied_note(self, editor):
        try:
            await self.game.reload_admins(editor)
        except TopicError as error:
            log.warning("admin reload failed: %s", error.kind)
            return APPLY_NOTE
        return "Применено в игре"

    async def _place_ban(self, interaction, ckey, time, roles, reason):
        if not await self._admindb_ready(interaction):
            return
        await self._defer(interaction)
        ckey = canonical_ckey(ckey)
        editor = await self._linked_ckey(interaction.user)
        try:
            term = parse_term(time)
            names = [SERVER_ROLE] if roles is None else match_roles(roles, await self._known_roles())
            ids = await self.bandb.add(editor, ckey, names, term, reason, await self.game.round_id())
        except Refused as refusal:
            await self._refuse(interaction, str(refusal))
            return
        self.active_bans.clear()
        where = "на сервере" if roles is None else "в ролях " + ", ".join(names)
        numbers = ", ".join(f"#{i}" for i in ids)
        label = "Бан" if len(ids) == 1 else "Баны"
        outcome = await self._ban_outcome(ids, editor, "Бан")
        await self._reply(interaction, f"`{ckey}` забанен {where} {term_text(term)}. {label} {numbers}. {outcome}")

    async def _known_roles(self):
        try:
            roles = await self.game.ban_roles()
        except TopicError:
            roles = await self.store.ban_roles()
            if not roles:
                raise Refused("Список ролей игры недоступен: сервер не ответил, а сохранённого списка ещё нет") from None
            return roles
        await self.store.set_ban_roles(roles)
        return roles

    async def _ban_outcome(self, ids, editor, effect):
        try:
            return sync_text(await self.game.sync_bans(ids, editor))
        except TopicError as error:
            log.warning("ban sync failed: %s", error.kind)
            return failure_text(error.kind, error.detail, effect)

    async def announce_ban(self, ban):
        channel = self.bot.get_channel(self.settings.bans_channel_id)
        if not channel:
            return
        try:
            await channel.send(embed=_ban_embed(ban, self.settings.bans_show_admin))
        except discord.HTTPException as error:
            log.warning("ban announce failed: %s", error)

    async def _describe(self, player):
        ckey = player["ckey"]
        whitelisted = await self.store.whitelist(self.settings.server_type, ckey)
        tiers = [e["tier"] for e in await self.store.donates(ckey)]
        bans = await self.store.bans(ckey)
        return (
            f"ckey: `{ckey}`\n"
            f"Discord: <@{player['discord_id']}>\n"
            f"Вайтлист: {'да' if whitelisted else 'нет'}\n"
            f"Тир: {max(tiers) if tiers else 'нет'}\n"
            f"Банов: {len(bans)}"
        )

    async def _ckey_of(self, member):
        player = await self.store.player_by_discord(member.id)
        return player["ckey"] if player else canonical_ckey(member.name)


def _consume(task):
    if not task.cancelled():
        task.exception()


def _required(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


def _term(days):
    return f"на {days} дн." if days else "бессрочно"


def _listing(title, lines):
    if not lines:
        return f"{title}: пусто"
    body = "\n".join(lines)
    return f"{title} ({len(lines)}):\n```\n{body[:1800]}\n```"


def _ban_embed(ban, show_admin):
    hours = ban.get("duration_hours")
    permanent = hours is None
    job = ban.get("job")
    if job:
        kind = "Джоббан"
    elif permanent:
        kind = "Перманентный бан"
    else:
        kind = "Временный бан"
    issued = _moscow(ban["issue_time"])

    lines = [f"**Нарушитель**: `{ban['player_ckey']}`"]
    if show_admin:
        lines.append(f"**Администратор**: `{ban['admin_ckey']}`")
    if permanent:
        lines += ["", f"**Выдан**: {issued}"]
    else:
        lines += ["", f"**Выдан**: {issued} по {_moscow(ban['expiration_time'])}", f"**Длительность**: {_hours_text(hours)}"]
    if job:
        lines.append(f"**Роли**: {job.replace(',', ', ')}")
    lines += ["", f"**Причина**: {(ban.get('reason') or 'не указана')[:1500]}"]
    if ban.get("round_id"):
        lines.append(f"**Раунд**: {ban['round_id']}")

    embed = discord.Embed(title=f"{kind} #{ban['id']}", description="\n".join(lines), color=_ban_color(job, hours))
    if ban.get("server"):
        embed.set_footer(text=ban["server"])
    return embed


def _ban_color(job, hours):
    if job:
        return 0x3498DB
    if hours is None:
        return 0x992D22
    if float(hours) >= 24 * 30:
        return 0xE74C3C
    if float(hours) >= 24 * 7:
        return 0xE67E22
    return 0xF1C40F


def _moscow(iso):
    moment = datetime.fromisoformat(iso).astimezone(timezone(timedelta(hours=3)))
    return moment.strftime("%d.%m.%Y %H:%M")


def _hours_text(hours):
    hours = float(hours)
    if hours < 24:
        return plural(round(hours), "час", "часа", "часов")
    return plural(round(hours / 24), "день", "дня", "дней")


def _severity(value):
    return {"high": "серьёзная", "medium": "средняя", "minor": "мелкая"}.get(value, value)


def _roles_block(playtime, limit=12):
    rows = [r for r in playtime if r["job"] not in ("Living", "Ghost") and r["minutes"] > 0][:limit]
    if not rows:
        return None
    width = max(len(r["job"]) for r in rows)
    lines = [f"{r['job']:<{width}}  {r['minutes'] // 60:>3} ч {r['minutes'] % 60:>2} мин" for r in rows]
    return "```\n" + "\n".join(lines) + "\n```"


def _admin_line(admin, ranks):
    line = f"{admin['ckey']}: {admin['rank']}"
    if not is_known_rank(admin["rank"], ranks):
        line += " (такого ранга нет, в игре не загружается)"
    return line


def _ban_line(entry):
    expires = entry.get("expiration_time") or "навсегда"
    return f"{entry['issue_time'][:10]} {entry.get('bantype', '')} до {expires[:10]}: {entry.get('reason', '')[:80]}"

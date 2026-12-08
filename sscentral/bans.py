import os
import re
from dataclasses import dataclass
from typing import Optional

from .admins import R_BAN, Refused, combined_flags
from .gametopic import BAD, GAME, NOKEY, OFFLINE, SILENT

SERVER_ROLE = "Server"
MAX_REASON_LENGTH = 600
MAX_NOTE_LENGTH = 2048
MAX_MINUTES = 366 * 24 * 60
MAX_REMOVE_IDS = 20
LIST_LIMIT = 20
RECENT_LIMIT = 200
UNITS = {
    "m": ("MINUTE", 1, ("минуту", "минуты", "минут")),
    "h": ("HOUR", 60, ("час", "часа", "часов")),
    "d": ("DAY", 1440, ("день", "дня", "дней")),
    "w": ("WEEK", 10080, ("неделю", "недели", "недель")),
}
TIME_HINT = "Срок: число и буква m, h, d или w (минуты, часы, дни, недели) либо perma, например 3d"


@dataclass(frozen=True)
class Term:
    amount: Optional[int]
    letter: Optional[str]

    @property
    def permanent(self):
        return self.amount is None

    @property
    def sql_unit(self):
        return UNITS[self.letter][0]


class BanDb:
    def __init__(self, admindb, port):
        self.admindb = admindb
        self.port = port
        self.server_ip = os.environ.get("SSCENTRAL_GAME_SERVER_IP", "")
        self.sql_name = os.environ.get("SSCENTRAL_GAME_SQL_NAME", "crimson")

    async def add(self, editor, target, roles, term, reason, round_id):
        reason = clean_reason(reason)
        note = note_text(roles, term, reason)
        severity = "high" if roles == [SERVER_ROLE] else "medium"
        ranks = await self.admindb.ranks()
        async with self.admindb.transaction() as cur:
            await self._require_rights(cur, editor, ranks)
            await self._require_bannable(cur, editor, target)
            ids = []
            for role in roles:
                ids.append(await self._insert_ban(cur, editor, target, role, term, reason, round_id))
            await self._insert_note(cur, editor, target, note, severity, round_id)
        return ids

    async def remove(self, editor, ban_ids, round_id):
        ranks = await self.admindb.ranks()
        lifted = []
        async with self.admindb.transaction() as cur:
            await self._require_rights(cur, editor, ranks)
            for ban_id in ban_ids:
                row = await self._lock_ban(cur, ban_id)
                require_liftable(ban_id, row)
                await self._lift(cur, editor, row, round_id)
                lifted.append(row)
        return lifted

    async def active(self, target):
        async with self.admindb.cursor() as cur:
            await cur.execute(
                "SELECT id, role, bantime, expiration_time, a_ckey, reason FROM ban "
                "WHERE ckey = %s AND unbanned_datetime IS NULL "
                "AND (expiration_time IS NULL OR expiration_time > NOW()) "
                "ORDER BY id DESC LIMIT %s",
                (target, LIST_LIMIT),
            )
            return await cur.fetchall()

    async def active_ckeys(self, prefix, limit):
        async with self.admindb.cursor() as cur:
            await cur.execute(
                "SELECT DISTINCT ckey FROM ban WHERE ckey LIKE %s AND unbanned_datetime IS NULL "
                "AND (expiration_time IS NULL OR expiration_time > NOW()) ORDER BY ckey LIMIT %s",
                (prefix + "%", limit),
            )
            return [row["ckey"] for row in await cur.fetchall()]

    async def recent_active(self, limit=RECENT_LIMIT):
        async with self.admindb.cursor() as cur:
            await cur.execute(
                "SELECT id, ckey, role, bantime, expiration_time, a_ckey, reason FROM ban "
                "WHERE unbanned_datetime IS NULL AND applies_to_admins = 0 "
                "AND (expiration_time IS NULL OR expiration_time > NOW()) "
                "ORDER BY id DESC LIMIT %s",
                (limit,),
            )
            return await cur.fetchall()

    async def _require_rights(self, cur, editor, ranks):
        rank = await self.admindb.rank_of(cur, editor) if editor else None
        require_ban_rights(editor, rank, ranks)

    async def _require_bannable(self, cur, editor, target):
        target_rank = await self.admindb.rank_of(cur, target) if target else None
        await cur.execute("SELECT 1 FROM player WHERE ckey = %s", (target,))
        seen = await cur.fetchone() is not None
        require_bannable(editor, target, target_rank, seen)

    async def _insert_ban(self, cur, editor, target, role, term, reason, round_id):
        expiration, expiration_params = _expiration_sql(term)
        await cur.execute(
            "INSERT INTO ban (bantime, server_ip, server_port, round_id, role, expiration_time, "
            "applies_to_admins, reason, ckey, ip, computerid, a_ckey, a_ip, a_computerid, who, adminwho) "
            f"SELECT NOW(), COALESCE(INET_ATON(%s), 0), %s, %s, %s, {expiration}, "
            "0, %s, p.ckey, p.ip, p.computerid, %s, 0, '', '', '' "
            "FROM player p WHERE p.ckey = %s",
            (self.server_ip, self.port, round_id, role, *expiration_params, reason, editor, target),
        )
        if cur.rowcount != 1:
            raise Refused(f"`{target}` не найден в базе игроков")
        return cur.lastrowid

    async def _insert_note(self, cur, editor, target, text, severity, round_id):
        await cur.execute(
            "INSERT INTO messages (type, targetckey, adminckey, text, timestamp, server, server_ip, "
            "server_port, round_id, secret, expire_timestamp, severity, playtime) "
            "VALUES ('note', %s, %s, %s, NOW(), %s, COALESCE(INET_ATON(%s), 0), %s, %s, 0, NULL, %s, "
            "(SELECT `minutes` FROM role_time WHERE ckey = %s AND job = 'Living'))",
            (target, editor, text, self.sql_name, self.server_ip, self.port, round_id, severity, target),
        )

    async def _lock_ban(self, cur, ban_id):
        await cur.execute(
            "SELECT id, ckey, role, applies_to_admins, "
            "(unbanned_datetime IS NULL AND (expiration_time IS NULL OR expiration_time > NOW())) AS active "
            "FROM ban WHERE id = %s FOR UPDATE",
            (ban_id,),
        )
        return await cur.fetchone()

    async def _lift(self, cur, editor, row, round_id):
        prefix, suffix = unban_edit_parts(editor, row["ckey"], row["role"], round_id)
        await cur.execute(
            "UPDATE ban SET unbanned_datetime = NOW(), unbanned_ckey = %s, unbanned_ip = NULL, "
            "unbanned_computerid = NULL, unbanned_round_id = %s, "
            "edits = CONCAT(IFNULL(edits, ''), %s, DATE_FORMAT(NOW(), '%%Y-%%m-%%d %%H:%%i:%%s'), %s) "
            "WHERE id = %s",
            (editor, round_id, prefix, suffix, row["id"]),
        )


def _expiration_sql(term):
    if term.permanent:
        return "NULL", ()
    return f"NOW() + INTERVAL %s {term.sql_unit}", (term.amount,)


def parse_term(text):
    word = text.strip().lower()
    if word == "perma":
        return Term(None, None)
    match = re.fullmatch(r"([0-9]{1,6})([mhdw])", word)
    if not match or int(match[1]) == 0:
        raise Refused(TIME_HINT)
    amount, letter = int(match[1]), match[2]
    if amount * UNITS[letter][1] > MAX_MINUTES:
        raise Refused("Срок не больше года, для большего используйте perma")
    return Term(amount, letter)


def clean_reason(reason):
    reason = reason.strip()
    if not reason:
        raise Refused("Нужна причина бана")
    if len(reason) > MAX_REASON_LENGTH:
        raise Refused(f"Причина длиннее {MAX_REASON_LENGTH} символов, сократите её")
    return reason


def match_roles(text, valid):
    by_lower = {name.lower(): name for name in valid}
    chosen, unknown = [], []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        name = by_lower.get(part.lower())
        if not name:
            unknown.append(part)
        elif name not in chosen:
            chosen.append(name)
    if unknown:
        listing = ", ".join(sorted(valid))[:1200]
        raise Refused(f"Нет таких ролей: {', '.join(unknown)[:200]}. Есть: {listing}")
    if not chosen:
        raise Refused("Укажите хотя бы одну роль")
    return chosen


def note_text(roles, term, reason):
    where = "the server" if roles == [SERVER_ROLE] else f" Roles: {', '.join(roles)}"
    length = "permanently" if term.permanent else f"for {_english_term(term)}"
    text = f"Banned from {where} {length} - {reason}"
    if len(text) > MAX_NOTE_LENGTH:
        raise Refused("Слишком много ролей для одной заметки, разбейте на несколько банов")
    return text


def _english_term(term):
    unit = term.sql_unit.lower()
    return f"{term.amount} {unit}{'s' if term.amount > 1 else ''}"


def require_ban_rights(editor, rank, ranks):
    if not editor:
        raise Refused("Ваш Discord не привязан к ckey")
    rights, _ = combined_flags(rank or "", ranks)
    if not rights & R_BAN:
        raise Refused(f"У `{editor}` нет права BAN")


def require_bannable(editor, target, target_rank, seen):
    if not target:
        raise Refused("Нужен ckey игрока")
    if target == editor:
        raise Refused("Себя банить через бота нельзя")
    if target_rank is not None:
        raise Refused(f"`{target}` в администрации, таких игроков банят только из игры")
    if not seen:
        raise Refused(f"`{target}` ни разу не заходил на сервер, проверьте ckey")


def require_liftable(ban_id, row):
    if not row:
        raise Refused(f"Бана #{ban_id} нет")
    if row["applies_to_admins"]:
        raise Refused(f"Бан #{ban_id} действует и на администрацию, снять его можно только из игры")
    if not row["active"]:
        raise Refused(f"Бан #{ban_id} уже снят или истёк")


def unban_edit_parts(editor, ckey, role, round_id):
    prefix = f"{editor} unbanned {ckey} from {role or SERVER_ROLE} on "
    suffix = f" during round #{round_id}<hr>" if round_id else "<hr>"
    return prefix, suffix


def ban_line(row):
    until = f"до {row['expiration_time']:%d.%m.%Y %H:%M}" if row["expiration_time"] else "навсегда"
    reason = " ".join(str(row["reason"]).split()).replace("`", "'")[:80]
    role = row["role"] or SERVER_ROLE
    return f"#{row['id']} {role} | {row['bantime']:%d.%m.%Y %H:%M} | {until} | {row['a_ckey']} | {reason}"


def term_text(term):
    if term.permanent:
        return "навсегда"
    return "на " + plural(term.amount, *UNITS[term.letter][2])


def plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"


def sync_text(reply):
    kicked = [str(c) for c in reply.get("kicked") or []]
    notified = [str(c) for c in reply.get("notified") or []]
    parts = []
    if kicked:
        parts.append("Кикнуты: " + ", ".join(f"`{c}`" for c in kicked))
    if notified:
        parts.append("Уведомлены: " + ", ".join(f"`{c}`" for c in notified))
    return ". ".join(parts) if parts else "Игроков онлайн это не затронуло"


def failure_text(kind, detail, effect):
    reasons = {
        OFFLINE: "Сервер выключен",
        SILENT: "Сервер не ответил",
        GAME: f"Игра ответила ошибкой: {detail}",
        BAD: "Игра ответила непонятно",
        NOKEY: "Связь с игрой не настроена",
    }
    return f"{reasons.get(kind, 'Сервер недоступен')}. {effect} применится при следующем входе игрока"

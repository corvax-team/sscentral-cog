import os
from contextlib import asynccontextmanager

import aiomysql

R_ADMIN = 1 << 1
R_BAN = 1 << 2
R_PERMISSIONS = 1 << 7
R_DBRANKS = 1 << 14
RANK_COLUMN_LENGTH = 32


class Refused(Exception):
    pass


class AdminDb:
    def __init__(self):
        self.pool = None
        self.host = os.environ.get("SSCENTRAL_DB_HOST")
        self.port = int(os.environ.get("SSCENTRAL_DB_PORT", "3306"))
        self.name = os.environ.get("SSCENTRAL_DB_NAME", "")
        self.user = os.environ.get("SSCENTRAL_ADMIN_DB_USER", "")
        self.password = os.environ.get("SSCENTRAL_ADMIN_DB_PASSWORD", "")

    @property
    def enabled(self):
        return bool(self.host and self.name and self.user)

    async def connect(self):
        if self.enabled:
            self.pool = await aiomysql.create_pool(
                host=self.host, port=self.port, db=self.name, user=self.user,
                password=self.password, charset="utf8mb4", autocommit=True, minsize=0, maxsize=2,
            )

    async def close(self):
        if self.pool:
            self.pool.close()
            await self.pool.wait_closed()

    async def admins(self):
        async with self.cursor() as cur:
            await cur.execute("SELECT ckey, `rank` FROM admin ORDER BY `rank`, ckey")
            return await cur.fetchall()

    async def ranks(self):
        async with self.cursor() as cur:
            await cur.execute("SELECT `rank`, flags, exclude_flags, can_edit_flags FROM admin_ranks ORDER BY `rank`")
            return {row["rank"]: row for row in await cur.fetchall()}

    async def rights_of(self, ckey):
        ranks = await self.ranks()
        async with self.cursor() as cur:
            await cur.execute("SELECT `rank` FROM admin WHERE ckey = %s", (ckey,))
            row = await cur.fetchone()
        return combined_flags(row["rank"], ranks)[0] if row else 0

    async def set_rank(self, editor, target, wanted):
        ranks = await self.ranks()
        new_rank = resolve_rank(wanted, ranks)
        async with self.transaction() as cur:
            editable = await self._editable_flags(cur, editor, target, ranks)
            old_rank = await self.rank_of(cur, target)
            require_editable(editable, new_rank, ranks)
            if old_rank is None:
                await cur.execute("INSERT INTO admin (ckey, `rank`) VALUES (%s, %s)", (target, new_rank))
                await self._log(cur, editor, "add admin", target, f"New admin added via Discord: {target}")
            else:
                require_editable(editable, old_rank, ranks)
                await cur.execute("UPDATE admin SET `rank` = %s WHERE ckey = %s", (new_rank, target))
            await self._log(
                cur, editor, "change admin rank", target,
                f"Rank of {target} changed from {old_rank or 'none'} to {new_rank} via Discord",
            )
        return old_rank, new_rank

    async def remove(self, editor, target):
        ranks = await self.ranks()
        async with self.transaction() as cur:
            editable = await self._editable_flags(cur, editor, target, ranks)
            old_rank = await self.rank_of(cur, target)
            if old_rank is None:
                raise Refused(f"`{target}` нет в списке администрации")
            require_editable(editable, old_rank, ranks)
            await cur.execute("DELETE FROM admin WHERE ckey = %s", (target,))
            await self._log(cur, editor, "remove admin", target, f"Admin removed via Discord: {target}")
        return old_rank

    async def _editable_flags(self, cur, editor, target, ranks):
        if not editor:
            raise Refused("Ваш Discord не привязан к ckey")
        if editor == target:
            raise Refused("Свой ранг через бота менять нельзя")
        rights, can_edit = combined_flags(await self.rank_of(cur, editor) or "", ranks)
        if not (rights & R_PERMISSIONS and rights & R_DBRANKS):
            raise Refused(f"У `{editor}` нет прав PERMISSIONS и DBRANKS")
        return can_edit

    async def rank_of(self, cur, ckey):
        await cur.execute("SELECT `rank` FROM admin WHERE ckey = %s FOR UPDATE", (ckey,))
        row = await cur.fetchone()
        return row["rank"] if row else None

    async def _log(self, cur, editor, operation, target, text):
        await cur.execute(
            "INSERT INTO admin_log (datetime, round_id, adminckey, adminip, operation, target, log) "
            "VALUES (NOW(), NULL, %s, 0, %s, %s, %s)",
            (editor, operation, target, text),
        )

    @asynccontextmanager
    async def cursor(self):
        async with self.pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                yield cur

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as conn:
            await conn.begin()
            try:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    yield cur
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise


def resolve_rank(wanted, ranks):
    by_lower = {name.lower(): name for name in ranks}
    names = []
    for part in wanted.split("+"):
        name = by_lower.get(part.strip().lower())
        if not name:
            raise Refused(f"Ранга `{part.strip()}` нет. Есть: {', '.join(sorted(ranks))}")
        if name not in names:
            names.append(name)
    rank = "+".join(names)
    if len(rank) > RANK_COLUMN_LENGTH:
        raise Refused(f"Сочетание рангов длиннее {RANK_COLUMN_LENGTH} символов не влезет в базу")
    return rank


def combined_flags(rank, ranks):
    rights = can_edit = 0
    for name in rank.split("+"):
        row = ranks.get(name)
        if row:
            rights |= row["flags"] & ~row["exclude_flags"]
            can_edit |= row["can_edit_flags"]
    return rights, can_edit


def require_editable(can_edit, rank, ranks):
    rights, _ = combined_flags(rank, ranks)
    if rights & can_edit != rights:
        raise Refused(f"Ранг `{rank}` выше ваших прав на редактирование")


def is_known_rank(rank, ranks):
    return all(name in ranks for name in rank.split("+"))

import asyncio
from contextlib import asynccontextmanager

import pytest

from sscentral.admins import R_BAN, Refused
from sscentral.bans import BanDb, Term

RANKS = {"Moderator": {"flags": R_BAN, "exclude_flags": 0, "can_edit_flags": 0}}


class FakeCursor:
    rowcount = 1
    lastrowid = 40

    def __init__(self):
        self.calls = []

    async def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        assert sql.replace("%%", "").count("%s") == len(params)
        self.lastrowid += 1

    async def fetchone(self):
        return {"id": 5, "ckey": "bob", "role": "Server", "applies_to_admins": 0, "active": 1}


class FakeAdminDb:
    def __init__(self, rank_of):
        self.cur = FakeCursor()
        self.ranks_by_ckey = rank_of

    async def ranks(self):
        return RANKS

    async def rank_of(self, cur, ckey):
        return self.ranks_by_ckey.get(ckey)

    @asynccontextmanager
    async def transaction(self):
        yield self.cur


def make(monkeypatch, ranks):
    monkeypatch.setenv("SSCENTRAL_GAME_SERVER_IP", "10.0.0.5")
    admindb = FakeAdminDb(ranks)
    return BanDb(admindb, 1347), admindb.cur


def test_add_role_ban_writes_one_row_per_role_and_one_note(monkeypatch):
    bandb, cur = make(monkeypatch, {"mod": "Moderator"})
    ids = asyncio.run(bandb.add("mod", "bob", ["Prince", "Sheriff"], Term(3, "d"), "bad rp", 77))
    assert ids == [42, 43]
    bans = [c for c in cur.calls if c[0].startswith("INSERT INTO ban")]
    notes = [c for c in cur.calls if c[0].startswith("INSERT INTO messages")]
    assert len(bans) == 2 and len(notes) == 1
    assert "INTERVAL %s DAY" in bans[0][0]
    assert bans[0][1] == ("10.0.0.5", 1347, 77, "Prince", 3, "bad rp", "mod", "bob")
    assert notes[0][1][2] == "Banned from  Roles: Prince, Sheriff for 3 days - bad rp"
    assert notes[0][1][-2] == "medium"


def test_add_perma_server_ban(monkeypatch):
    bandb, cur = make(monkeypatch, {"mod": "Moderator"})
    asyncio.run(bandb.add("mod", "bob", ["Server"], Term(None, None), "grief", None))
    sql, params = next(c for c in cur.calls if c[0].startswith("INSERT INTO ban"))
    assert "NULL, 0, %s" in sql and "INTERVAL" not in sql
    assert params == ("10.0.0.5", 1347, None, "Server", "grief", "mod", "bob")
    assert cur.calls[-1][1][-2] == "high"


def test_add_refused_without_rights_writes_nothing(monkeypatch):
    bandb, cur = make(monkeypatch, {"mod": "Nobody"})
    with pytest.raises(Refused):
        asyncio.run(bandb.add("mod", "bob", ["Server"], Term(None, None), "grief", None))
    assert not [c for c in cur.calls if c[0].startswith("INSERT")]


def test_remove_updates_each_ban(monkeypatch):
    bandb, cur = make(monkeypatch, {"mod": "Moderator"})
    lifted = asyncio.run(bandb.remove("mod", [5, 6], 9))
    assert len(lifted) == 2
    updates = [c for c in cur.calls if c[0].startswith("UPDATE ban")]
    assert len(updates) == 2
    assert updates[0][1] == ("mod", 9, "mod unbanned bob from Server on ", " during round #9<hr>", 5)

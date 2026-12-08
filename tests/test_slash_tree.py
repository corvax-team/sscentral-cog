import asyncio

import pytest

discord = pytest.importorskip("discord")
pytest.importorskip("redbot")

from discord import app_commands

from ss13status.cog import StatusCard
from sscentral.admins import Refused
from sscentral.choices import TtlCache
from sscentral.cog import SSCentral
from sscentral.guildsync import payload_hash

GUILD = discord.Object(id=1)
STRING, INTEGER, USER = 3, 4, 6
EXPECTED = {
    "whitelist add": {"ckey": (STRING, True, True), "days": (INTEGER, False, False)},
    "whitelist remove": {"ckey": (STRING, True, True), "reason": (STRING, True, False), "days": (INTEGER, False, False)},
    "whitelist list": {},
    "tier set": {"ckey": (STRING, True, True), "tier": (INTEGER, True, False), "days": (INTEGER, False, False)},
    "tier clear": {"ckey": (STRING, True, True)},
    "tier list": {},
    "admin list": {},
    "admin ranks": {},
    "admin set": {"ckey": (STRING, True, True), "rank": (STRING, True, True)},
    "admin remove": {"ckey": (STRING, True, True)},
    "ban add": {"ckey": (STRING, True, True), "time": (STRING, True, True), "reason": (STRING, True, False)},
    "ban job": {
        "ckey": (STRING, True, True), "time": (STRING, True, True), "roles": (STRING, True, True),
        "reason": (STRING, True, False),
    },
    "ban remove": {"ids": (STRING, True, True)},
    "ban list": {"ckey": (STRING, True, True)},
    "link": {"member": (USER, True, False), "ckey": (STRING, True, True)},
    "unlink": {"ckey": (STRING, True, True)},
    "whois": {"member": (USER, False, False), "ckey": (STRING, False, True)},
    "bans": {"ckey": (STRING, True, True)},
    "notes": {"ckey": (STRING, True, True)},
    "player": {"ckey": (STRING, True, True)},
    "alts": {"ckey": (STRING, True, True)},
    "reannounce": {"ban_id": (STRING, True, True)},
}


def build_tree(commands):
    tree = app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
    for command in commands:
        tree.add_command(command, guild=GUILD)
    return tree


def leaves(payload, path=()):
    for option in payload.get("options", []):
        if option["type"] in (1, 2):
            yield from leaves(option, (*path, option["name"]))
    if payload["type"] == 1 and path:
        yield " ".join(path), {o["name"]: o for o in payload.get("options", []) if o["type"] not in (1, 2)}


def text_length(payload):
    return len(payload["name"]) + len(payload.get("description", "")) + sum(
        text_length(option) for option in payload.get("options", [])
    )


def test_central_structure():
    tree = build_tree([SSCentral.central])
    payload = SSCentral.central.to_dict(tree)
    assert payload["name"] == "central"
    assert payload["dm_permission"] is False
    assert int(payload["default_member_permissions"]) == discord.Permissions(manage_guild=True).value
    found = {path: {name: (o["type"], o["required"], o.get("autocomplete", False)) for name, o in options.items()}
             for path, options in leaves(payload)}
    assert found == EXPECTED
    assert text_length(payload) < 4000


def test_every_option_has_a_description():
    payload = SSCentral.central.to_dict(build_tree([SSCentral.central]))
    for _, options in leaves(payload):
        for option in options.values():
            assert option["description"] and option["description"] != "\u2026"


def test_status_is_public():
    payload = StatusCard.status.to_dict(build_tree([StatusCard.status]))
    assert payload["name"] == "status" and payload["options"] == []
    assert payload["default_member_permissions"] is None


def test_payload_hash_is_stable_and_order_free():
    first = asyncio.run(payload_hash(build_tree([SSCentral.central, StatusCard.status]), GUILD))
    again = asyncio.run(payload_hash(build_tree([StatusCard.status, SSCentral.central]), GUILD))
    alone = asyncio.run(payload_hash(build_tree([SSCentral.central]), GUILD))
    assert first == again
    assert first != alone
    assert len(first) == 64


class FakeResponse:
    def __init__(self, calls):
        self.calls = calls
        self.done = False

    def is_done(self):
        return self.done

    async def defer(self, ephemeral, thinking):
        self.done = True
        self.calls.append(("defer", ephemeral))

    async def send_message(self, ephemeral, **message):
        self.done = True
        self.calls.append(("send", ephemeral, message.get("content")))


class FakeFollowup:
    def __init__(self, calls):
        self.calls = calls

    async def send(self, ephemeral, **message):
        self.calls.append(("followup", ephemeral, message.get("content")))


class FakeInteraction:
    def __init__(self, staff=True):
        self.calls = []
        self.extras = {}
        self.response = FakeResponse(self.calls)
        self.followup = FakeFollowup(self.calls)
        self.user = discord.Object(id=5)
        self.command = None
        self.staff = staff

    async def delete_original_response(self):
        self.calls.append(("delete",))


class FakeBot:
    async def is_owner(self, user):
        return False


class FakeAdminDb:
    pool = object()

    async def ranks(self):
        raise OSError("db down")

    async def set_rank(self, editor, target, wanted):
        raise Refused("Ранг `Host` выше ваших прав на редактирование")


class FakeStore:
    async def player_by_discord(self, discord_id):
        return None


def make_cog():
    cog = SSCentral.__new__(SSCentral)
    cog.bot = FakeBot()
    cog.admindb = FakeAdminDb()
    cog.store = FakeStore()
    cog.lookups = TtlCache(30)

    async def staff(interaction):
        return interaction.staff

    cog._is_staff = staff
    return cog


def test_refusal_after_public_defer_is_ephemeral():
    cog = make_cog()
    interaction = FakeInteraction()
    asyncio.run(SSCentral.admin_set.callback(cog, interaction, "bob", "Admin"))
    assert interaction.calls == [
        ("defer", False), ("delete",), ("followup", True, "Ранг `Host` выше ваших прав на редактирование"),
    ]


def test_refusal_before_defer_is_ephemeral():
    cog = make_cog()
    interaction = FakeInteraction()
    asyncio.run(SSCentral.ban_remove.callback(cog, interaction, "abc"))
    assert interaction.calls[0][:2] == ("send", True)
    assert len(interaction.calls) == 1


def test_private_lookup_reply_skips_delete():
    cog = make_cog()
    interaction = FakeInteraction()

    async def run():
        await cog._defer(interaction, private=True)
        await cog._reply(interaction, "data", private=True)

    asyncio.run(run())
    assert interaction.calls == [("defer", True), ("followup", True, "data")]


def test_autocomplete_swallows_errors_and_checks_staff():
    cog = make_cog()
    failing = asyncio.run(cog._complete(FakeInteraction(), cog._rank_pairs, "ad"))
    outsider = asyncio.run(cog._complete(FakeInteraction(staff=False), cog._time_pairs, ""))
    allowed = asyncio.run(cog._complete(FakeInteraction(), cog._time_pairs, "per"))
    assert failing == [] and outsider == []
    assert [(c.name, c.value) for c in allowed] == [("perma - навсегда", "perma")]

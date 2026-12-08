import asyncio
from datetime import datetime

from sscentral.choices import (
    TtlCache, announced_pairs, ban_group_pairs, ban_label, ckey_pairs, complete_segment, fit, group_bans, parse_ids,
    shorten, time_pairs,
)


def ban_row(ban_id, role, ckey="oceanfish", reason="причина", expires=None):
    return {
        "id": ban_id, "ckey": ckey, "role": role, "a_ckey": "mod", "reason": reason,
        "bantime": datetime(2026, 12, 8, 12, 0), "expiration_time": expires,
    }


def test_fit_limits_count_and_lengths():
    pairs = [(f"name {i}", str(i)) for i in range(40)]
    assert len(fit(pairs)) == 25
    long_name = fit([("x" * 150, "v")])[0][0]
    assert len(long_name) == 100 and long_name.endswith("...")
    assert fit([("ok", "v" * 101), ("ok", ""), ("a", "1"), ("b", "1")]) == [("a", "1")]


def test_shorten_collapses_whitespace():
    assert shorten("a\n  b") == "a b"


def test_ckey_pairs_prefix_and_dedupe():
    assert ckey_pairs("oc", ["ocean", "bob", "ocean", "octo"]) == [("ocean", "ocean"), ("octo", "octo")]
    assert ckey_pairs("", ["a", "b"]) == [("a", "a"), ("b", "b")]


def test_complete_segment_ranks():
    ranks = ["Admin", "Moderator", "Mentor", "Host"]
    assert complete_segment("mo", ranks, "+", "+") == [("Moderator", "Moderator")]
    assert complete_segment("Admin+m", ranks, "+", "+") == [("Admin+Moderator", "Admin+Moderator"), ("Admin+Mentor", "Admin+Mentor")]
    assert ("Admin+Admin", "Admin+Admin") not in complete_segment("admin+", ranks, "+", "+")


def test_complete_segment_roles():
    roles = ["Prince", "Sheriff", "Head of Security"]
    assert complete_segment("", roles, ",", ", ")[0] == ("Prince", "Prince")
    assert complete_segment("Prince, sh", roles, ",", ", ") == [("Prince, Sheriff", "Prince, Sheriff")]
    assert complete_segment("Prince,sec", roles, ",", ", ") == [("Prince, Head of Security", "Prince, Head of Security")]
    values = [v for _, v in complete_segment("prince, ", roles, ",", ", ")]
    assert values == ["prince, Sheriff", "prince, Head of Security"]


def test_time_pairs():
    assert [v for _, v in time_pairs("")] == ["30m", "1h", "12h", "1d", "3d", "1w", "2w", "perma"]
    assert time_pairs("1") == [("1h - на 1 час", "1h"), ("12h - на 12 часов", "12h"), ("1d - на 1 день", "1d"), ("1w - на 1 неделю", "1w")]
    assert time_pairs("P") == [("perma - навсегда", "perma")]
    assert time_pairs("5d") == []


def test_group_bans_joins_roles_of_one_ban():
    rows = [ban_row(66, "Prince"), ban_row(65, "OOC"), ban_row(70, "Server", ckey="bob"), ban_row(67, "Clown", reason="other")]
    groups = group_bans(rows)
    assert [g["ids"] for g in groups] == [[70], [67], [65, 66]]
    assert ban_label(groups[2]) == "#65, #66 oceanfish: OOC, Prince, навсегда, причина"
    groups[0]["row"]["expiration_time"] = datetime(2026, 12, 15, 12, 0)
    assert ban_label(groups[0]) == "#70 bob: Server, до 15.12.2026, причина"


def test_group_bans_null_role_is_server():
    assert group_bans([ban_row(1, None)])[0]["roles"] == ["Server"]


def test_ban_group_pairs_filter():
    groups = group_bans([ban_row(65, "OOC"), ban_row(66, "Prince"), ban_row(70, "Server", ckey="bob")])
    assert [v for _, v in ban_group_pairs("", groups)] == ["70", "65 66"]
    assert [v for _, v in ban_group_pairs("ocean prince", groups)] == ["65 66"]
    assert [v for _, v in ban_group_pairs("65, 66", groups)] == ["65 66"]
    assert ban_group_pairs("nobody", groups) == []


def test_parse_ids():
    assert parse_ids("65 66") == [65, 66]
    assert parse_ids("#65, #66,65") == [65, 66]
    assert parse_ids(" 7 ") == [7]
    for text in ("", "  ", "a", "1.5", "-3", "６５"):
        assert parse_ids(text) is None


def test_announced_pairs():
    bans = [{"id": 1, "player_ckey": "a", "reason": "x"}, {"id": 2, "player_ckey": "b", "job": "Prince", "reason": "y"}]
    assert announced_pairs("", bans) == [("#2 b: Prince, y", "2"), ("#1 a: Server, x", "1")]
    assert announced_pairs("al", bans)[0] == ("all - все баны", "all")
    assert announced_pairs("prince", bans) == [("#2 b: Prince, y", "2")]


def test_ttl_cache_expires():
    now = [0.0]
    calls = []
    cache = TtlCache(10, clock=lambda: now[0])

    async def load():
        calls.append(1)
        return len(calls)

    async def run():
        assert await cache.get("k", load) == 1
        now[0] = 9.9
        assert await cache.get("k", load) == 1
        now[0] = 10.0
        assert await cache.get("k", load) == 2
        cache.clear()
        assert await cache.get("k", load) == 3

    asyncio.run(run())


def test_ttl_cache_bounded():
    cache = TtlCache(10, max_entries=3)

    async def run():
        for key in range(10):
            assert await cache.get(key, lambda: asyncio.sleep(0, key)) == key

    asyncio.run(run())
    assert len(cache.entries) <= 3

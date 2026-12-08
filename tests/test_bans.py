from datetime import datetime

import pytest

from sscentral.admins import R_BAN, Refused
from sscentral.bans import (
    SERVER_ROLE, Term, ban_line, clean_reason, failure_text, match_roles, note_text, parse_term,
    require_bannable, require_ban_rights, require_liftable, sync_text, term_text, unban_edit_parts,
)

RANKS = {
    "Moderator": {"flags": R_BAN | 1, "exclude_flags": 0, "can_edit_flags": 0},
    "Helper": {"flags": 1, "exclude_flags": 0, "can_edit_flags": 0},
    "Muted": {"flags": R_BAN, "exclude_flags": R_BAN, "can_edit_flags": 0},
}
VALID = ["Prince", "Sheriff", "Head of Security", "Clown"]


@pytest.mark.parametrize("text,expected", [
    ("30m", Term(30, "m")), ("12H", Term(12, "h")), (" 3d ", Term(3, "d")), ("2w", Term(2, "w")),
    ("perma", Term(None, None)), ("PERMA", Term(None, None)), ("52w", Term(52, "w")),
])
def test_parse_term_accepts(text, expected):
    assert parse_term(text) == expected


@pytest.mark.parametrize("text", ["", "0d", "-1d", "3", "d", "3x", "1.5d", "3 d", "53w", "999999m", "1y", "3d; DROP", "３d"])
def test_parse_term_refuses(text):
    with pytest.raises(Refused):
        parse_term(text)


def test_term_units_are_whitelisted():
    assert {parse_term(f"1{c}").sql_unit for c in "mhdw"} == {"MINUTE", "HOUR", "DAY", "WEEK"}


def test_match_roles_case_insensitive_and_deduped():
    assert match_roles("prince, SHERIFF,  prince", VALID) == ["Prince", "Sheriff"]
    assert match_roles("head of security", VALID) == ["Head of Security"]


def test_match_roles_unknown_lists_valid():
    with pytest.raises(Refused) as error:
        match_roles("Prince, Wizard", VALID)
    assert "Wizard" in str(error.value)
    assert "Clown" in str(error.value)


def test_match_roles_server_is_not_a_role():
    with pytest.raises(Refused):
        match_roles("Server", VALID)


def test_match_roles_empty():
    with pytest.raises(Refused):
        match_roles(" , ", VALID)


def test_note_text_server_ban():
    assert note_text([SERVER_ROLE], Term(3, "d"), "grief") == "Banned from the server for 3 days - grief"
    assert note_text([SERVER_ROLE], Term(1, "w"), "grief") == "Banned from the server for 1 week - grief"
    assert note_text([SERVER_ROLE], Term(None, None), "grief") == "Banned from the server permanently - grief"


def test_note_text_role_ban():
    text = note_text(["Prince", "Sheriff"], Term(30, "m"), "bad rp")
    assert text == "Banned from  Roles: Prince, Sheriff for 30 minutes - bad rp"


def test_note_text_too_long():
    with pytest.raises(Refused):
        note_text(["x" * 32] * 70, Term(1, "d"), "a" * 600)


def test_reason_rules():
    assert clean_reason("  ok  ") == "ok"
    with pytest.raises(Refused):
        clean_reason("   ")
    with pytest.raises(Refused):
        clean_reason("a" * 601)
    assert clean_reason("a" * 600)


def test_ban_rights():
    require_ban_rights("mod", "Moderator", RANKS)
    require_ban_rights("mod", "Helper+Moderator", RANKS)
    for rank in ("Helper", "Muted", None, "Unknown"):
        with pytest.raises(Refused):
            require_ban_rights("mod", rank, RANKS)
    with pytest.raises(Refused):
        require_ban_rights(None, "Moderator", RANKS)


def test_bannable_rules():
    require_bannable("mod", "player", None, True)
    with pytest.raises(Refused):
        require_bannable("mod", "mod", None, True)
    with pytest.raises(Refused):
        require_bannable("mod", "boss", "Host", True)
    with pytest.raises(Refused):
        require_bannable("mod", "typo", None, False)
    with pytest.raises(Refused):
        require_bannable("mod", "", None, False)


def test_liftable_rules():
    require_liftable(5, {"applies_to_admins": 0, "active": 1})
    for row in (None, {"applies_to_admins": 1, "active": 1}, {"applies_to_admins": 0, "active": 0}):
        with pytest.raises(Refused):
            require_liftable(5, row)


def test_unban_edit_parts():
    assert unban_edit_parts("mod", "bob", "Prince", 77) == ("mod unbanned bob from Prince on ", " during round #77<hr>")
    assert unban_edit_parts("mod", "bob", None, None) == ("mod unbanned bob from Server on ", "<hr>")


def test_term_text():
    assert term_text(Term(1, "w")) == "на 1 неделю"
    assert term_text(Term(3, "d")) == "на 3 дня"
    assert term_text(Term(11, "d")) == "на 11 дней"
    assert term_text(Term(22, "m")) == "на 22 минуты"
    assert term_text(Term(None, None)) == "навсегда"


def test_ban_line():
    row = {
        "id": 12, "role": "Server", "bantime": datetime(2026, 12, 8, 12, 0), "expiration_time": None,
        "a_ckey": "mod", "reason": "line one\nline `two` " + "x" * 100,
    }
    line = ban_line(row)
    assert line.startswith("#12 Server | 08.12.2026 12:00 | навсегда | mod | line one line 'two'")
    assert "`" not in line and "\n" not in line
    row["expiration_time"] = datetime(2026, 12, 15, 12, 0)
    assert "до 15.12.2026 12:00" in ban_line(row)


def test_sync_text():
    assert sync_text({"kicked": ["a"], "notified": ["b", "c"]}) == "Кикнуты: `a`. Уведомлены: `b`, `c`"
    assert sync_text({"kicked": [], "notified": []}) == "Игроков онлайн это не затронуло"


def test_failure_text():
    assert failure_text("offline", "", "Бан").startswith("Сервер выключен. Бан применится")
    assert failure_text("silent", "", "Снятие").startswith("Сервер не ответил. Снятие применится")
    assert "boom" in failure_text("game", "boom", "Бан")

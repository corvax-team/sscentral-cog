import json
from urllib.parse import parse_qs

import pytest

from sscentral.gametopic import TopicError, build_query, parse_json_reply


def test_build_query_round_trip():
    payload = {"ban_ids": [1, 2], "admin": "mod"}
    query = build_query("central_ban_sync", "k&ey=1", payload)
    assert query.startswith("?central_ban_sync&")
    fields = parse_qs(query[len("?central_ban_sync&"):])
    assert fields["key"] == ["k&ey=1"]
    assert fields["format"] == ["json"]
    assert json.loads(fields["json"][0]) == payload
    assert " " not in query and "{" not in query


def test_parse_json_reply():
    assert parse_json_reply(b"\x06" + b'{"reloaded":1}' + b"\x00") == {"reloaded": 1}


@pytest.mark.parametrize("body", [b"", b"\x2a\x00\x00", b"\x06not json\x00", b"\x06[1]\x00"])
def test_parse_json_reply_bad(body):
    with pytest.raises(TopicError) as error:
        parse_json_reply(body)
    assert error.value.kind == "bad"

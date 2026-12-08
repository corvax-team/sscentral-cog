import asyncio
import json
import os
import struct
from urllib.parse import parse_qs, quote

TIMEOUT = 10
OFFLINE = "offline"
SILENT = "silent"
GAME = "game"
BAD = "bad"
NOKEY = "nokey"


class TopicError(Exception):
    def __init__(self, kind, detail=""):
        super().__init__(kind)
        self.kind = kind
        self.detail = detail


class GameServer:
    def __init__(self):
        self.host = os.environ.get("SSCENTRAL_GAME_HOST") or os.environ.get("SS13STATUS_HOST") or "127.0.0.1"
        self.port = int(os.environ.get("SSCENTRAL_GAME_PORT", "1347"))
        self.key = os.environ.get("SSCENTRAL_GAME_COMMS_KEY", "")

    @property
    def keyed(self):
        return bool(self.key)

    async def sync_bans(self, ban_ids, admin):
        return await self._keyed("central_ban_sync", {"ban_ids": ban_ids, "admin": admin})

    async def reload_admins(self, admin):
        return await self._keyed("central_reload_admins", {"admin": admin})

    async def ban_roles(self):
        reply = await self._keyed("central_ban_roles", {})
        roles = reply.get("roles")
        if not isinstance(roles, list) or not roles or not all(isinstance(r, str) for r in roles):
            raise TopicError(BAD)
        return roles

    async def round_id(self):
        try:
            status = await self.status()
            round_id = int(status.get("round_id", ""))
        except (TopicError, ValueError):
            return None
        return round_id if round_id > 0 else None

    async def status(self):
        body = await self._send("?status")
        if body[:1] != b"\x06":
            raise TopicError(BAD)
        text = body[1:].rstrip(b"\x00").decode(errors="replace")
        return {k: v[0] for k, v in parse_qs(text).items()}

    async def _keyed(self, keyword, payload):
        if not self.keyed:
            raise TopicError(NOKEY)
        body = await self._send(build_query(keyword, self.key, payload))
        reply = parse_json_reply(body)
        if "error" in reply:
            raise TopicError(GAME, str(reply["error"])[:200])
        return reply

    async def _send(self, query):
        try:
            return await asyncio.wait_for(self._exchange(query), TIMEOUT)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            raise TopicError(SILENT) from None
        except OSError:
            raise TopicError(OFFLINE) from None

    async def _exchange(self, query):
        payload = b"\x00\x00\x00\x00\x00" + query.encode() + b"\x00"
        packet = b"\x00\x83" + struct.pack(">H", len(payload)) + payload
        reader, writer = await asyncio.open_connection(self.host, self.port)
        try:
            writer.write(packet)
            await writer.drain()
            header = await reader.readexactly(4)
            return await reader.readexactly(struct.unpack(">H", header[2:4])[0])
        finally:
            writer.close()


def build_query(keyword, key, payload):
    encoded = quote(json.dumps(payload, separators=(",", ":")), safe="")
    return f"?{keyword}&key={quote(key, safe='')}&format=json&json={encoded}"


def parse_json_reply(body):
    if body[:1] != b"\x06":
        raise TopicError(BAD)
    try:
        reply = json.loads(body[1:].rstrip(b"\x00").decode())
    except ValueError:
        raise TopicError(BAD) from None
    if not isinstance(reply, dict):
        raise TopicError(BAD)
    return reply

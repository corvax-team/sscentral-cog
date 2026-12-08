import re
import time

from .bans import SERVER_ROLE, parse_term, term_text

MAX_CHOICES = 25
MAX_LENGTH = 100
TIME_PRESETS = ("30m", "1h", "12h", "1d", "3d", "1w", "2w", "perma")


def fit(pairs):
    fitted, seen = [], set()
    for name, value in pairs:
        value = str(value)
        if not value or len(value) > MAX_LENGTH or value in seen:
            continue
        seen.add(value)
        fitted.append((shorten(str(name)), value))
        if len(fitted) == MAX_CHOICES:
            break
    return fitted


def shorten(text, limit=MAX_LENGTH):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def ckey_pairs(prefix, ckeys):
    return [(ckey, ckey) for ckey in dict.fromkeys(ckeys) if ckey.startswith(prefix)]


def complete_segment(current, options, separator, joiner):
    head, found, tail = current.rpartition(separator)
    head = head.strip()
    chosen = {part.strip().lower() for part in head.split(separator)} if found else set()
    lead = head + joiner if found and head else ""
    return [(lead + name, lead + name) for name in ranked(tail.strip(), options) if name.lower() not in chosen]


def ranked(typed, options):
    typed = typed.lower()
    starts = [o for o in options if o.lower().startswith(typed)]
    contains = [o for o in options if typed in o.lower() and o not in starts]
    return starts + contains


def time_pairs(current):
    typed = current.strip().lower()
    return [(f"{p} - {term_text(parse_term(p))}", p) for p in TIME_PRESETS if p.startswith(typed)]


def group_bans(rows):
    groups = {}
    for row in sorted(rows, key=lambda r: r["id"]):
        key = (row["ckey"], row["a_ckey"], row["bantime"], row["reason"])
        group = groups.setdefault(key, {"ids": [], "roles": [], "row": row})
        group["ids"].append(row["id"])
        group["roles"].append(row["role"] or SERVER_ROLE)
    return sorted(groups.values(), key=lambda g: g["ids"][-1], reverse=True)


def ban_group_pairs(current, groups):
    words = current.lower().replace(",", " ").split()
    pairs = []
    for group in groups:
        label = ban_label(group)
        if all(word in label.lower() for word in words):
            pairs.append((label, " ".join(str(i) for i in group["ids"])))
    return pairs


def ban_label(group):
    row = group["row"]
    until = f"до {row['expiration_time']:%d.%m.%Y}" if row["expiration_time"] else "навсегда"
    numbers = ", ".join(f"#{i}" for i in group["ids"])
    reason = " ".join(str(row["reason"]).split())
    return f"{numbers} {row['ckey']}: {', '.join(group['roles'])}, {until}, {reason}"


def parse_ids(text):
    parts = [p for p in re.split(r"[\s,#]+", text.strip()) if p]
    if not parts or not all(p.isascii() and p.isdigit() for p in parts):
        return None
    return list(dict.fromkeys(int(p) for p in parts))


def announced_pairs(current, bans):
    typed = current.strip().lower()
    pairs = [("all - все баны", "all")] if typed and "all".startswith(typed) else []
    for ban in reversed(bans):
        label = f"#{ban['id']} {ban['player_ckey']}: {ban.get('job') or SERVER_ROLE}, {ban.get('reason') or ''}"
        if typed in label.lower():
            pairs.append((label, str(ban["id"])))
    return pairs


class TtlCache:
    def __init__(self, seconds, clock=time.monotonic, max_entries=256):
        self.seconds = seconds
        self.clock = clock
        self.max_entries = max_entries
        self.entries = {}

    async def get(self, key, load):
        hit = self.entries.get(key)
        if hit and self.clock() - hit[0] < self.seconds:
            return hit[1]
        value = await load()
        if len(self.entries) >= self.max_entries:
            self.entries.clear()
        self.entries[key] = (self.clock(), value)
        return value

    def clear(self):
        self.entries.clear()

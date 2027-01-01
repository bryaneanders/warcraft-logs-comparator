#!/usr/bin/env python3
"""Compare a Warcraft Logs player with the top-ranked players of their spec."""

import argparse
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median

API = "https://www.warcraftlogs.com/v1/"
RANKINGS_TTL = 6 * 3600
HEALERS = {("Druid", "Restoration"), ("Evoker", "Preservation"), ("Monk", "Mistweaver"), ("Paladin", "Holy"),
           ("Priest", "Discipline"), ("Priest", "Holy"), ("Shaman", "Restoration")}
# The API doesn't say how long a cooldown is or what it's for. Anything typically used at least this many seconds
# apart counts as a major cooldown, apart from these defensive, movement and utility abilities.
MAJOR_COOLDOWN = 40
NOT_THROUGHPUT = {name.strip() for name in """
    Healthstone, Demonic Healthstone, Exhilaration, Survival of the Fittest, Aspect of the Turtle,
    Aspect of the Cheetah, Disengage, Feign Death, Blur, Darkness, Netherwalk, Vengeful Retreat, Fel Rush,
    Unending Resolve, Dark Pact, Mortal Coil, Burning Rush, Demonic Circle: Teleport, Demonic Gateway, Soulburn,
    Fel Domination, Fortifying Brew, Diffuse Magic, Dampen Harm, Roll, Chi Torpedo, Tiger's Lust, Transcendence,
    Transcendence: Transfer, Detox, Ice Block, Ice Cold, Mirror Image, Greater Invisibility, Invisibility, Blink,
    Shimmer, Alter Time, Blazing Barrier, Ice Barrier, Prismatic Barrier, Mass Barrier, Dispersion, Desperate Prayer,
    Fade, Vampiric Embrace, Leap of Faith, Purify, Angelic Feather, Cloak of Shadows, Evasion, Feint, Crimson Vial,
    Sprint, Vanish, Shadowstep, Tricks of the Trade, Astral Shift, Earth Elemental, Spirit Walk, Gust of Wind,
    Wind Rush Totem, Die by the Sword, Enraged Regeneration, Rallying Cry, Spell Reflection, Heroic Leap, Intervene,
    Icebound Fortitude, Anti-Magic Shell, Anti-Magic Zone, Lichborne, Death's Advance, Death Grip, Death Pact,
    Barkskin, Survival Instincts, Dash, Stampeding Roar, Wild Charge, Renewal, Frenzied Regeneration, Nature's Cure,
    Divine Shield, Divine Protection, Shield of Vengeance, Lay on Hands, Divine Steed, Cleanse,
    Blessing of Protection, Blessing of Freedom, Blessing of Sacrifice, Obsidian Scales, Renewing Blaze, Hover,
    Rescue, Zephyr, Naturalize
""".replace("\n", " ").split(",")}
DIFFICULTIES = {1: "LFR", 3: "Normal", 4: "Heroic", 5: "Mythic"}


def user_folder(kind, app="warcraft-logs-comparator"):
    """Where this system keeps an app's "config" or "cache" files for the current user."""
    home = Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = home / "Library" / ("Caches" if kind == "cache" else "Application Support")
    else:
        base = Path(os.environ.get(f"XDG_{kind.upper()}_HOME") or home / f".{kind}")
    return base / app / kind if sys.platform == "win32" else base / app


def move_old_files():
    """Bring over the key, history and cache from the folders used when the app was called Top Log Comparator."""
    for kind in ("config", "cache"):
        old, new = user_folder(kind, "top-log-comparator"), user_folder(kind)
        for file in [f for f in old.rglob("*") if f.is_file()]:
            target = new / file.relative_to(old)
            with contextlib.suppress(OSError):  # anything that can't be moved stays where it is
                if not target.exists() or target.stat().st_mtime < file.stat().st_mtime:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    file.replace(target)
        for folder in [*sorted((f for f in old.rglob("*") if f.is_dir()), reverse=True), old]:
            with contextlib.suppress(OSError):  # only empty folders can be removed
                folder.rmdir()


CACHE = user_folder("cache")
KEY_FILE = user_folder("config") / "api-key.txt"


class UserError(Exception):
    """A problem to show the user as one line."""


class ApiError(UserError):
    """One request failed; other logs may still be readable."""


# ---------------------------------------------------------------- input

@dataclass
class Link:
    code: str
    fight: str | None
    source: int | None
    metric: str | None


def parse_url(url):
    """Read a report link, or just the report's ID."""
    url = url.strip()
    if re.match(r"(?:a:)?[A-Za-z0-9]{16}(?:[/?#]|$)", url):
        url = "https://www.warcraftlogs.com/reports/" + url
    parts = urllib.parse.urlparse(url)
    host = parts.hostname or ""
    match = re.match(r"/reports/((?:a:)?[A-Za-z0-9]{16})(?:/|$)", parts.path)
    if not (host == "warcraftlogs.com" or host.endswith(".warcraftlogs.com")) or not match:
        raise UserError("That isn't a Warcraft Logs report link (https://www.warcraftlogs.com/reports/...) "
                        "or a 16-character report ID.")
    args = {**urllib.parse.parse_qs(parts.query), **urllib.parse.parse_qs(parts.fragment)}
    first = {k: v[0] for k, v in args.items()}
    source = first.get("source", "")
    return Link(match[1], first.get("fight"), int(source) if source.isdecimal() else None,
                {"damage-done": "dps", "healing": "hps"}.get(first.get("type")))


def pick_fight(fights, wanted):
    bosses = [f for f in fights if f.get("boss")]
    if not bosses:
        raise UserError("This report has no boss fights.")
    if wanted == "last":
        return bosses[-1]
    for f in bosses:
        if str(f["id"]) == wanted:
            return f
    listing = "\n".join(f"  {f['id']:>3}  {f.get('name', '?')}{'' if f.get('kill') else ' (wipe)'}" for f in bosses)
    raise UserError(f"Pick a boss fight with --fight (or 'last'):\n{listing}")


def parse_time(text):
    """Seconds from a time such as 1:30, or a plain number of seconds. Nothing gives None."""
    text = (text or "").strip()
    match = re.fullmatch(r"(?:(\d{1,3}):(?=\d\d$))?(\d{1,4})", text, re.ASCII)
    if text and not match:
        raise UserError(f'"{text}" isn\'t a time. Write it like 1:30, or as seconds.')
    return int(match[1] or 0) * 60 + int(match[2]) if match else None


def pick_window(start, end, length):
    """The (start, end) to compare, in seconds into a fight of this length, or None for all of it."""
    start = start or 0
    if end is None or end >= int(length):
        end = length
    if start >= int(length):
        raise UserError(f"The start time must be before the end of the fight ({clock(length)}).")
    if end <= start:
        raise UserError("The end time must be after the start time.")
    return (start, end) if start or end < length else None


# ------------------------------------------------------------------ API

def secure_context():
    """Certificates to trust. A packaged app can't rely on finding the system's, so it brings its own."""
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return context
    context.load_verify_locations(certifi.where())
    return context


def load_key():
    """The key saved by the window, or one from the environment."""
    try:
        saved = KEY_FILE.read_text("utf-8").strip()
    except (OSError, ValueError):
        saved = ""
    return saved or os.environ.get("WCL_API_KEY") or os.environ.get("WCL_CLIENT_SECRET")


def save_key(key):
    try:
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEY_FILE.unlink(missing_ok=True)
        # Created readable by this user only.
        with os.fdopen(os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
            file.write(key)
    except OSError as e:
        raise UserError(f"Couldn't save the API key ({e.strerror}).") from None


class Api:
    def __init__(self, key):
        self.key = key
        self.context = secure_context()
        self.remaining = None  # requests left, as last reported by Warcraft Logs

    def get(self, path, ttl=None, trim=None, **params):
        """Fetch JSON. ttl: None = never cache, otherwise the seconds a cached copy stays valid.

        trim cuts a big answer down before it's cached. Its name is part of the cache key.
        """
        query = urllib.parse.urlencode(sorted(params.items())) + (f"#{trim.__name__}" if trim else "")
        file = CACHE / (hashlib.sha256(f"{path}?{query}".encode()).hexdigest() + ".json")
        if ttl is not None:
            try:
                if time.time() - file.stat().st_mtime < ttl:
                    return json.loads(file.read_text("utf-8"))
            except (OSError, ValueError):
                pass
        data = self._fetch(path, params)
        if trim:
            data = trim(data)
        if ttl is not None:
            with contextlib.suppress(OSError):  # the cache only saves requests, so carry on without it
                CACHE.mkdir(parents=True, exist_ok=True)
                tmp = file.with_suffix(".tmp")
                tmp.write_text(json.dumps(data), "utf-8")
                tmp.replace(file)
        return data

    def _fetch(self, path, params):
        # The key is part of the URL, so never put the URL in an error message.
        url = API + urllib.parse.quote(path, safe="/:") + "?" + urllib.parse.urlencode({**params, "api_key": self.key})
        request = urllib.request.Request(url, headers={"User-Agent": "warcraft-log-comparator/1.0",
                                                       "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(request, timeout=60, context=self.context) as response:
                self.remaining = response.headers.get("X-RateLimit-Remaining", self.remaining)
                body = response.read()
                return json.loads(gzip.decompress(body) if response.headers.get("Content-Encoding") == "gzip" else body)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise UserError("Warcraft Logs' request limit is used up. Finished downloads are cached, "
                                "so try again later and it will carry on.") from None
            if e.code == 401:
                raise UserError("Warcraft Logs rejected the API key. Check that it's your v1 client key.") from None
            if e.code == 400 and path.startswith("report/fights/"):
                raise ApiError("Warcraft Logs can't find that report. Check the link or ID, and that the report "
                               "isn't private.") from None
            raise ApiError(f"Warcraft Logs returned HTTP {e.code} for {path}.") from None
        except (OSError, EOFError, ValueError) as e:
            raise ApiError(f"Could not read {path} from Warcraft Logs ({type(e).__name__}).") from None


# ----------------------------------------------------------- comparison

@dataclass
class Performance:
    name: str
    seconds: float  # how long the compared part lasted
    output: list
    casts: list
    info: dict = field(default_factory=dict)
    item_level: float = 0
    ranked: float | None = None
    rank: int | None = None
    url: str | None = None
    timeline: dict = field(default_factory=dict)  # ability name -> seconds into the fight of each cast
    phases: list = field(default_factory=list)  # (phase number, seconds into the fight)
    start: float = 0  # where the compared part starts, in seconds into the fight
    length: float | None = None  # of the whole fight, when only a part is compared
    hits: dict = field(default_factory=dict)  # "ability ID:source ID" -> [[second, output, overhealing], ...]
    presses: dict = field(default_factory=dict)  # ability ID -> the second of each cast

    @property
    def fight_seconds(self):
        return self.seconds if self.length is None else self.length

    @property
    def window(self):
        return None if self.length is None else (self.start, self.start + self.seconds)

    @property
    def rate(self):
        return sum(e["total"] for e in self.output) / self.seconds

    def cut(self, start, end):
        """The same performance over a part of the fight, worked out from the events already loaded."""
        end = self.seconds if end >= self.seconds else int(end)

        def share(moments, column=None):
            """How much of the whole fight's total happened in this part."""
            def add(rows):
                return sum(r[column] for r in rows) if column is not None else len(rows)
            whole = add(moments)
            if not whole:  # nothing says when it happened, so spread it evenly
                return (end - start) / self.seconds
            return add([m for m in moments if start <= (m if column is None else m[0]) < end]) / whole

        def cut_output(e):
            # Shares are taken of the site's own totals, so all parts together always add up to those.
            parts = [cut_output(s) for s in e.get("subentries") or []]
            if parts:
                wasted = sum(s["overheal"] for s in parts)
                return {**e, "total": sum(s["total"] for s in parts), "overheal": wasted,
                        "subentries": [s for s in parts if s["total"] or s["overheal"]]}
            moments = self.hits.get(f"{e.get('guid')}:{e.get('actor')}", [])
            return {**e, "total": round(e["total"] * share(moments, 1)),
                    "overheal": round((e.get("overheal") or 0) * share(moments, 2)) if e.get("overheal") else 0}

        def cut_casts(e):
            ids = {str(x.get("guid")) for x in (e, *(e.get("subentries") or []))}
            count = cast_count(e) * share([t for i in ids for t in self.presses.get(i, [])])
            return {"name": e["name"], "guid": e.get("guid"), "total": count}

        return replace(self, seconds=end - start, start=start, length=self.seconds, ranked=None,
                       output=[e for e in map(cut_output, self.output) if e["total"] or e["overheal"]],
                       casts=[e for e in map(cut_casts, self.casts) if e["total"]])


@dataclass
class Row:
    name: str
    my_rate: float
    top_rate: float
    my_cpm: float
    top_cpm: float
    used_by: int
    users_rate: float = 0

    @property
    def gap(self):
        return self.my_rate - self.top_rate


@dataclass
class Result:
    rows: list
    cast_only: list


def split_gap(my_rate, my_cpm, top_rate, top_cpm):
    """Split a gap into (from cast count, from output per cast); the two add up to the gap."""
    if not my_cpm or not top_cpm:
        return None
    mine, top = my_rate / my_cpm, top_rate / top_cpm
    return (my_cpm - top_cpm) * (mine + top) / 2, (mine - top) * (my_cpm + top_cpm) / 2


class Groups:
    """Treat abilities that share an ID or a name as one (cast and hit IDs often differ)."""

    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            x = self.parent[x]
        return x

    def add(self, e):
        name = self.find(("name", e["name"]))
        if e.get("guid"):
            self.parent[self.find(("id", e["guid"]))] = name

    def key(self, e):
        return self.find(("name", e["name"]))


def is_named_pet(e):
    return any(s.get("actorType") == "Pet" and s.get("actorName") == e["name"] for s in e.get("subentries") or [])


def cast_count(e):
    return max(e["total"], sum(s["total"] for s in e.get("subentries") or []))


def compare(me, tops):
    players = [me, *tops]
    groups = Groups()
    for p in players:
        for e in p.output + p.casts:
            groups.add(e)

    names, pet_moves, nested = defaultdict(Counter), defaultdict(Counter), defaultdict(set)
    output_keys = {groups.key(e) for p in players for e in p.output}
    for p in players:
        for e in p.output + p.casts:
            names[groups.key(e)][e["name"]] += 1
        for e in p.output:
            for s in e.get("subentries") or []:
                nested[s["name"]].add(groups.key(e))
                if is_named_pet(e):
                    pet_moves[groups.key(e)][s["name"]] += s["total"]

    def label(key):
        # Players name their own pets, so a pet with several names is shown by its main attack.
        if key in pet_moves and len(names[key]) > 1:
            return "Pet: " + pet_moves[key].most_common(1)[0][0]
        name, seen = names[key].most_common(1)[0]
        return f"{name} (pet)" if key in pet_moves and seen == 1 else name

    def cast_key(e):
        # A cast whose output is reported under another ability counts towards that ability.
        key = groups.key(e)
        parents = nested.get(e["name"], ())
        return next(iter(parents)) if key not in output_keys and len(parents) == 1 else key

    def totals(p):
        rates, cpms = Counter(), Counter()
        for e in p.output:
            rates[groups.key(e)] += e["total"] / p.seconds
        for e in p.casts:
            cpms[cast_key(e)] += cast_count(e) * 60 / p.seconds
        return rates, cpms

    my_rates, my_cpms = totals(me)
    top_totals = [totals(p) for p in tops]
    rows, cast_only = [], []
    for key in set(my_rates) | set(my_cpms) | {k for r, n in top_totals for k in (*r, *n)}:
        has_output = key in output_keys
        rates = [r[key] for r, _ in top_totals]
        cpms = [n[key] for _, n in top_totals]
        using = [x for x in (rates if has_output else cpms) if x]
        (rows if has_output else cast_only).append(
            Row(label(key), my_rates[key], median(rates), my_cpms[key], median(cpms), len(using),
                median(using) if using else 0))
    rows.sort(key=lambda r: (r.gap, r.name))
    cast_only.sort(key=lambda r: (-abs(r.my_cpm - r.top_cpm), r.name))
    return Result(rows, cast_only)


# --------------------------------------------------------------- timing

@dataclass
class Use:
    mine: float | None
    top: float | None
    top_phase: int | None
    used_by: int
    note: str
    missed: bool = False


@dataclass
class Cooldown:
    name: str
    my_count: int
    top_count: float
    uses: list
    used: bool = True  # whether you used it at any time in the fight


def gaps(times):
    return [b - a for a, b in zip(times, times[1:])]


def phase_at(p, seconds):
    return next((number for number, start in reversed(p.phases) if start <= seconds), None)


def find_cooldowns(me, tops):
    """Names of throughput cooldowns used by most of the top players."""
    found = []
    for name in {n for p in tops for n in p.timeline}:
        if name in NOT_THROUGHPUT or "Health Potion" in name or "Healing Potion" in name:
            continue
        waits = [g for p in [me, *tops] for g in gaps(p.timeline.get(name, []))]
        once = [p.timeline[name][0] for p in tops if name in p.timeline]
        # With only single uses there's no wait to measure, so look for the top players agreeing on when to press it.
        major = median(waits) >= MAJOR_COOLDOWN if waits else max(once) - min(once) <= 30
        if len(once) * 2 > len(tops) and major:
            found.append(name)
    return sorted(found)


def align(a, b, skip):
    """Pair up two lists of times in order, leaving one out (None) when that costs less than a bad match."""
    cost = [[(i + j) * skip for j in range(len(b) + 1)] for i in range(len(a) + 1)]
    for i, x in enumerate(a, 1):
        for j, y in enumerate(b, 1):
            cost[i][j] = min(cost[i - 1][j - 1] + abs(x - y), cost[i - 1][j] + skip, cost[i][j - 1] + skip)
    pairs, i, j = [], len(a), len(b)
    while i or j:
        if i and j and cost[i][j] == cost[i - 1][j - 1] + abs(a[i - 1] - b[j - 1]):
            i, j = i - 1, j - 1
            pairs.append((i, j))
        elif i and cost[i][j] == cost[i - 1][j] + skip:
            i -= 1
            pairs.append((i, None))
        else:
            j -= 1
            pairs.append((None, j))
    return pairs[::-1], cost[-1][-1]


def compare_cooldown(name, me, tops):
    mine = me.timeline.get(name, [])
    users = [p for p in tops if name in p.timeline]
    waits = [g for p in [me, *users] for g in gaps(p.timeline.get(name, []))]
    # Without a second use there's no cooldown to judge by, so always pair single uses.
    skip = median(waits) * 0.4 if waits else 1e6

    # The most typical top player sets the pattern; the others' matching uses give each median time.
    pattern = min(users, key=lambda p: sum(align(p.timeline[name], q.timeline[name], skip)[1] for q in users),
                  default=None)
    slots = [[] for _ in pattern.timeline[name]] if pattern else []
    for p in users:
        for i, j in align(pattern.timeline[name], p.timeline[name], skip)[0]:
            if i is not None and j is not None:
                slots[i].append((p, p.timeline[name][j]))
    slots = [s for s in slots if len(s) * 2 >= len(users)]
    times = [median(t for _, t in s) for s in slots]

    uses = []
    pairs = align(mine, times, skip)[0]
    for i, j in sorted(pairs, key=lambda p: mine[p[0]] if p[0] is not None else times[p[1]]):
        my_time = mine[i] if i is not None else None
        if j is None:
            uses.append(Use(my_time, None, None, 0, "extra use"))
            continue
        phase = Counter(phase_at(p, t) for p, t in slots[j]).most_common(1)[0][0]
        missed = False
        if my_time is not None:
            off = int(my_time) - int(times[j])
            note = "on time" if abs(off) <= 3 else f"{abs(off)}s {'late' if off > 0 else 'early'}"
        elif times[j] >= me.fight_seconds:
            note = "your fight had ended"
        elif waits and max((t for t in mine if t < times[j]), default=-1e6) + min(waits) > me.fight_seconds:
            note = "probably not ready again before your fight ended"
        else:
            note, missed = "missed", True
        uses.append(Use(my_time, times[j], phase, len(slots[j]), note, missed))

    def inside(t):
        return t is not None and (not me.window or me.window[0] <= t <= me.window[1])
    # Uses are matched over the whole fight first, so one just outside the compared part still finds its partner.
    return Cooldown(name, sum(map(inside, mine)), median(sum(map(inside, p.timeline.get(name, []))) for p in tops),
                    [u for u in uses if inside(u.mine) or inside(u.top)], bool(mine))


def compare_timing(names, me, tops):
    def size(cd):
        # Never using something is usually a talent, race or item difference, so those go last.
        return (not cd.used, -sum(u.missed for u in cd.uses),
                -sum(abs(u.mine - u.top) for u in cd.uses if u.mine is not None and u.top is not None), cd.name)
    found = [compare_cooldown(n, me, tops) for n in names]
    return sorted((cd for cd in found if cd.uses or not me.window), key=size)


def read_timeline(events, player_id, start):
    timeline = defaultdict(list)
    for e in events:
        if e.get("type") == "cast" and e.get("sourceID") == player_id and e.get("ability"):
            times, t = timeline[e["ability"]["name"]], (e["timestamp"] - start) / 1000
            if not times or t - times[-1] > 2:  # some abilities log one press as several casts
                times.append(t)
    return dict(timeline)


# -------------------------------------------------------------- loading

def find_spec(summary, player):
    """Class and spec played in this fight, e.g. ('DeathKnight', 'Frost')."""
    for p in summary.get("composition") or []:
        if p.get("id") == player["id"]:
            specs = p.get("specs") or []
            if specs:
                return p["type"], specs[0]["spec"]
    cls, _, spec = (player.get("icon") or "").partition("-")
    return cls or player["type"], spec


def load_events(api, code, fight, player, view, ttl=None, trim=None):
    """Every page of a player's events for the whole fight."""
    pages, start = [], fight["start_time"]
    while start is not None and start < fight["end_time"]:
        page = api.get(f"report/events/{view}/{code}", ttl, trim, start=start, end=fight["end_time"],
                       sourceid=player["id"], translate="true")
        pages.append(page)
        following = page.get("nextPageTimestamp")
        start = following if following and following > start else None
    return pages


def read_hits(page, start, players):
    """Add up events per second for each ability and source. players: for healing, who counts as healed."""
    hits = defaultdict(dict)
    for e in page.get("events") or []:
        if not e.get("ability") or players is not None and e.get("targetID") not in players:
            continue  # the site leaves out healing on pets
        amount, wasted = e.get("amount") or 0, e.get("overheal") or 0
        if e["type"] == "damage":
            amount += e.get("absorbed") or 0
            if players is not None:
                amount = -amount  # Spirit Link takes health as well as giving it
        elif e["type"] == "removebuff":
            amount, wasted = 0, e.get("absorb") or 0  # what was left of a shield
        second = (e["timestamp"] - start) // 1000
        moment = hits[f"{e['ability']['guid']}:{e.get('sourceID')}"].setdefault(second, [second, 0, 0])
        moment[1] += amount
        moment[2] += wasted
    return {k: [m for m in seconds.values() if m[1] or m[2]] for k, seconds in hits.items()}


def load_performance(api, code, fight, player, metric, ttl=None, ranked=None):
    window = {"start": fight["start_time"], "end": fight["end_time"], "translate": "true", "sourceid": player["id"]}
    view = "healing" if metric == "hps" else "damage-done"
    summary = api.get(f"report/tables/summary/{code}", ttl, **window)
    output = api.get(f"report/tables/{view}/{code}", ttl, **window)["entries"]
    casts = api.get(f"report/tables/casts/{code}", ttl, **window)["entries"]
    if not output:
        raise ApiError("No output recorded for this player.")
    info = summary.get("combatantInfo")
    info = info if isinstance(info, dict) else {}
    # The summary's own itemLevel doesn't match the site; the gear stats do.
    item_level = ((info.get("stats") or {}).get("Item Level") or {}).get("max") or summary.get("itemLevel") or 0
    p = Performance(player["name"], (fight["end_time"] - fight["start_time"]) / 1000, output, casts, info, item_level,
                    ranked)

    # The events say when everything happened, which allows comparing any part of the fight without more requests.
    players = {x.get("id") for x in summary.get("composition") or []} if metric == "hps" else None

    def per_second(page):
        return {"hits": read_hits(page, fight["start_time"], players),
                "nextPageTimestamp": page.get("nextPageTimestamp")}
    for page in load_events(api, code, fight, player, view, ttl, per_second):
        for key, moments in page["hits"].items():
            p.hits.setdefault(key, []).extend(moments)
    events = [e for page in load_events(api, code, fight, player, "casts", ttl) for e in page.get("events") or []]
    for e in events:
        if e.get("type") == "cast" and e.get("ability"):
            p.presses.setdefault(str(e["ability"]["guid"]), []).append((e["timestamp"] - fight["start_time"]) // 1000)
    p.timeline = read_timeline(events, player["id"], fight["start_time"])
    p.phases = [(x["id"], (x["startTime"] - fight["start_time"]) / 1000) for x in fight.get("phases") or []]
    return p


def load_top(api, fight, class_id, spec_id, metric, count, me, log):
    tops, skipped, page = [], 0, 1
    while len(tops) < count:
        ranking = api.get(f"rankings/encounter/{fight['boss']}", RANKINGS_TTL, metric=metric, page=page,
                          difficulty=fight["difficulty"], **{"class": class_id, "spec": spec_id})
        for position, r in enumerate(ranking.get("rankings") or [], (page - 1) * 100 + 1):
            if len(tops) == count or skipped >= count * 2:
                break
            if r["name"] == me["name"] and r.get("serverName") == me.get("server"):
                continue
            log(f"Loading top player {len(tops) + 1}/{count}...")
            try:
                if r.get("hidden") or not r.get("reportID"):
                    raise ApiError("hidden log")
                forever = float("inf")
                report = api.get(f"report/fights/{r['reportID']}", forever, translate="true")
                their_fight = next(f for f in report["fights"] if f["id"] == r["fightID"])
                matches = [p for p in players_in(report, r["fightID"]) if p["name"] == r["name"]]
                player = next((p for p in matches if p.get("server") == r.get("serverName")), None) or matches[0]
                p = load_performance(api, r["reportID"], their_fight, player, metric, forever, r["total"])
                p.rank = position
                p.url = (f"https://www.warcraftlogs.com/reports/{r['reportID']}?fight={r['fightID']}"
                         f"&type={'healing' if metric == 'hps' else 'damage-done'}&source={player['id']}")
                tops.append(p)
            except (ApiError, StopIteration, IndexError, KeyError):
                skipped += 1
        if not ranking.get("hasMorePages") or skipped >= count * 2:
            break
        page += 1
    log("")
    if not tops:
        raise UserError("No readable top logs were found for this boss, difficulty and spec.")
    return tops, skipped


def players_in(report, fight_id):
    return [p for p in report["friendlies"] if p["type"] not in ("NPC", "Pet", "Boss", "Unknown")
            and any(f["id"] == fight_id for f in p["fights"])]


def pick_player(players, name, source):
    if name:
        found = [p for p in players if p["name"].casefold() == name.casefold()]
    else:
        found = [p for p in players if p["id"] == source]
    if len(found) == 1:
        return found[0]
    why = ("More than one player matches; use a link with source=<id>" if found else
           f"{name} isn't in this fight" if name else "Say which player with --player")
    raise UserError(why + ":\n" + "\n".join(f"  {p['id']:>4}  {p['name']} ({p.get('icon') or p['type']})"
                                            for p in sorted(players, key=lambda p: p["name"])))


# --------------------------------------------------------------- report

def width(text):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 0 if unicodedata.combining(ch) else 1 for ch in text)


def pad(text, size):
    while width(text) > size:
        text = text[:-2] + "…"
    return text + " " * (size - width(text))


def short(n, sign=False):
    for limit, suffix in ((1e6, "M"), (1e3, "k")):
        if abs(n) >= limit:
            return f"{n / limit:{'+' if sign else ''}.1f}{suffix}"
    return f"{n:{'+' if sign else ''}.0f}"


def clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def explain(row, total_used):
    if total_used == 1 and not row.top_rate and not row.top_cpm:
        return "they never used it"
    if not row.my_rate and not row.my_cpm:
        return "you never used it"
    if not row.top_rate:
        return f"only {row.used_by} of {total_used} top players have it" if row.used_by else "no top player has it"
    split = split_gap(row.my_rate, row.my_cpm, row.top_rate, row.top_cpm)
    if not split:
        return "passive, proc or pet" if not row.my_cpm and not row.top_cpm else ""
    return f"casts {short(split[0], True)}, per cast {short(split[1], True)}"


def overhealing(p):
    wasted = sum(e.get("overheal") or 0 for e in p.output)
    return wasted / ((wasted + sum(e["total"] for e in p.output)) or 1)


def stat(p, name):
    return ((p.info.get("stats") or {}).get(name) or {}).get("max")


def shared_stats(me, tops):
    """(name, yours, top median) for each secondary stat known on both sides."""
    found = []
    for name in ("Crit", "Haste", "Mastery", "Versatility"):
        theirs = [v for v in (stat(p, name) for p in tops) if v is not None]
        if stat(me, name) is not None and theirs:
            found.append((name, stat(me, name), median(theirs)))
    return found


def notable_rows(result, rate, limit=None):
    """Abilities with a gap worth showing, and how many more the limit left out."""
    shown = [r for r in result.rows if abs(r.gap) >= max(1, rate * 0.001)]
    if limit is None or len(shown) <= limit:
        return shown, 0
    # Keep the biggest differences in either direction, still in order from behind to ahead.
    biggest = {id(r) for r in sorted(shown, key=lambda r: -abs(r.gap))[:limit]}
    return [r for r in shown if id(r) in biggest], len(shown) - limit


def unused_rows(result):
    rows = [r for r in result.rows if not r.my_rate and not r.top_rate and r.used_by]
    return sorted(rows, key=lambda r: -r.used_by * r.users_rate)[:8]


def other_casts(result, me):
    return [r for r in result.cast_only if abs(r.my_cpm - r.top_cpm) * me.seconds / 60 >= 1][:8]


def phase_starts(me, tops):
    """(phase, your start, top median start) for each phase after the first."""
    starts = {n: [dict(p.phases)[n] for p in tops if n in dict(p.phases)] for n, _ in me.phases[1:]}
    return [(n, t, median(starts[n])) for n, t in me.phases[1:] if starts[n]]


def log_notes(tops, skipped, unit, left_out=0):
    notes = []
    if left_out:
        notes.append(f"Left out {left_out} top player{'' if left_out == 1 else 's'} whose fight ended too early for "
                     "this part.")
    if skipped:
        notes.append(f"Skipped {skipped} hidden or unreadable top logs.")
    off = [p for p in tops if p.ranked and abs(p.rate / p.ranked - 1) > 0.05]
    if off:
        notes.append(f"Note: {len(off)} of {len(tops)} top logs differ by over 5% from their ranked {unit}, because "
                     "rankings adjust some output.")
    return notes


def print_report(me, tops, skipped, result, metric, title, limit, cooldowns=(), left_out=0):
    unit = metric.upper()
    rate = median(p.rate for p in tops)
    lengths = sorted(p.fight_seconds for p in tops)
    solo = tops[0] if len(tops) == 1 else None
    them = "Them" if solo else "Top"
    print(title)
    if solo:
        print(f"Compared with {solo.name}" + (f", rank {solo.rank}" if solo.rank else ""))
        if solo.url:
            print(solo.url)
    print(f"\n{'':14}{'You':>10}{'Them' if solo else f'Top {len(tops)} median':>16}")
    print(f"{unit:14}{short(me.rate):>10}{short(rate):>16}   {me.rate / rate - 1:+.1%}")
    print(f"{'Item level':14}{me.item_level:>10.0f}{median(p.item_level for p in tops):>16.0f}")
    print(f"{'Fight length':14}{clock(me.fight_seconds):>10}{clock(median(lengths)):>16}"
          + ("" if solo else f"   (top range {clock(lengths[0])}-{clock(lengths[-1])})"))
    if metric == "hps":
        print(f"{'Overhealing':14}{overhealing(me):>10.0%}{median(overhealing(p) for p in tops):>16.0%}")
    for note in log_notes(tops, skipped, unit, left_out):
        print(note)

    print(f"\nABILITIES BY {unit} GAP, FROM FURTHEST BEHIND (-) TO FURTHEST AHEAD (+)")
    print(f"{pad('Ability', 32)}{'Gap':>8}{'You':>9}{them:>9}{'Casts/min':>15}  Why")
    shown, hidden = notable_rows(result, rate, limit)
    for r in shown:
        cpm = f"{r.my_cpm:.1f} vs {r.top_cpm:.1f}" if r.my_cpm or r.top_cpm else "-"
        print(f"{pad(r.name, 31)} {short(r.gap, True):>8}{short(r.my_rate):>9}{short(r.top_rate):>9}{cpm:>15}  "
              f"{explain(r, len(tops))}")
    if hidden:
        print(f"... {hidden} smaller differences hidden; use --limit to see more.")

    missing = unused_rows(result)
    if missing:
        print("\nUSED BY SOME TOP PLAYERS, NOT BY YOU")
        for r in missing:
            print(f"  {pad(r.name, 31)} {r.used_by} of {len(tops)} players, {short(r.users_rate)} {unit} for them")

    casts = other_casts(result, me)
    if casts:
        print(f"\nOTHER CASTS (no direct {unit}: cooldowns, movement, utility), per minute")
        for r in casts:
            print(f"  {pad(r.name, 31)} you {r.my_cpm:.1f}, {them.lower()} {r.top_cpm:.1f}")

    if cooldowns:
        print_timing(me, tops, compare_timing(cooldowns, me, tops))
    build = build_lines(me, tops)
    stats = [f"{name} {mine} vs {top:.0f}" for name, mine, top in shared_stats(me, tops)]
    if stats:
        build.append(f"Stats (you vs {them.lower()}): " + ", ".join(stats))
    if build:
        print("\nBUILD AND GEAR\n  " + "\n  ".join(build))
    if not solo:
        print("\nEach ability is compared with its own median, so the gaps don't add up exactly to the overall gap.")


def print_timing(me, tops, cooldowns):
    solo = len(tops) == 1
    them = "Them" if solo else "Top"

    def at(seconds, phase):
        return "-" if seconds is None else clock(seconds) + (f" P{phase}" if phase else "")

    print("\nCOOLDOWN TIMING, BIGGEST DIFFERENCE FIRST")
    starts = phase_starts(me, tops)
    if starts:
        print("Phase starts (you vs " + them.lower() + "): "
              + ", ".join(f"P{n} {clock(mine)} vs {clock(top)}" for n, mine, top in starts))
    if not cooldowns:
        print("  None of them were used in this part of the fight.")
    for cd in cooldowns:
        print(f"\n  {pad(cd.name, 31)} you {cd.my_count}, {them.lower()} {cd.top_count:g}")
        if not cd.top_count and not any(u.top is not None for u in cd.uses):
            print(f"    {'They' if solo else 'Most top players'} didn't use it.")
            continue
        if not cd.used:
            print("    You never used it. It may be a talent, race or item you don't have.\n"
                  f"    {them}: " + ", ".join(at(u.top, u.top_phase) for u in cd.uses))
            continue
        for u in cd.uses:
            share = f"  ({u.used_by} of {len(tops)})" if u.top is not None and not solo else ""
            print(f"    You {at(u.mine, phase_at(me, u.mine) if u.mine is not None else None):<9}"
                  f"{them} {at(u.top, u.top_phase):<9}{u.note}{share}")


def print_page_break(heading):
    # A form feed starts a new sheet on a printer; terminals just get the line.
    print("\n" if sys.stdout.isatty() else "\n\f", end="")
    print(f"{'=' * 100}\n{heading}\n{'=' * 100}")


def build_lines(me, tops):
    lines = []
    solo = len(tops) == 1

    def talents(p):
        return {(t.get("nodeID"), t["id"], t.get("rank")) for t in p.info.get("talentTree") or []}

    builds = [t for t in map(talents, tops) if t]
    mine = talents(me)
    if mine and builds and solo:
        differ = len(mine - builds[0])
        lines.append("Talents: same build as yours" if builds[0] == mine else
                     f"Talents: {differ} of your {len(mine)} picks differ from theirs.")
    elif mine and builds:
        lines.append(f"Talents: {sum(b == mine for b in builds)} of {len(builds)} top players have your exact build; "
                     f"typically {median(len(mine - b) for b in builds):.0f} of your {len(mine)} picks differ.")

    def trinkets(p):
        return {g["name"] for g in p.info.get("gear") or [] if g.get("slot") in (12, 13) and g.get("name")}

    worn = Counter(t for p in tops for t in sorted(trinkets(p)))
    if worn and solo:
        lines.append("Your trinkets:  " + (", ".join(sorted(trinkets(me))) or "unknown"))
        lines.append("Their trinkets: " + ", ".join(sorted(worn)))
    elif worn:
        lines.append("Your trinkets: " + (", ".join(f"{t} ({worn[t]} of {len(tops)})" for t in sorted(trinkets(me)))
                                          or "unknown"))
        lines.append("Top trinkets:  " + ", ".join(f"{t} ({n} of {len(tops)})" for t, n in worn.most_common(4)))
    return lines


# ----------------------------------------------------------------- main

def positive(text):
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def pick_cooldowns(wanted, me, tops):
    if wanted is None:
        return find_cooldowns(me, tops)
    known = {n.casefold(): n for p in [me, *tops] for n in p.timeline}
    names = [n.strip() for n in wanted.split(",") if n.strip()]
    unknown = [n for n in names if n.casefold() not in known]
    if unknown or not names:
        raise UserError(f"Nobody compared cast {', '.join(unknown) or 'anything by that name'}. "
                        "Abilities you can pick:\n  " + "\n  ".join(sorted(known.values())))
    return list(dict.fromkeys(known[n.casefold()] for n in names))


@dataclass
class Comparison:
    me: Performance
    tops: list
    skipped: int
    metric: str
    title: str
    timing: bool
    cooldowns: list
    spec: str = ""
    cls: str = ""
    fight: str = ""
    key: str = ""  # the same for every comparison of this fight, player and measure
    left_out: int = 0  # top players left out because their fight ended too early for this part

    @property
    def can_cut(self):
        """Whether it has the events that time ranges need. Those saved by older versions don't."""
        return all(p.hits for p in [self.me, *self.tops])

    def cut(self, start=None, end=None):
        """This comparison over a part of the fight only. Needs no requests."""
        part = pick_window(start, end, self.me.seconds)
        if not part:
            return self
        if not self.can_cut:
            raise UserError("This comparison was saved by an older version. Compare again to pick a part of the fight.")
        # A player whose fight covered less than half of it would say little about it.
        tops = [p for p in self.tops if p.seconds >= sum(part) / 2]
        if not tops:
            raise UserError("None of these top players' fights lasted that long. Try an earlier time.")
        name = f"{clock(part[0])}-{clock(part[1])} of {self.fight}"
        return replace(self, me=self.me.cut(*part), tops=[p.cut(*part) for p in tops], fight=name,
                       title=self.title.replace(self.fight, name), left_out=len(self.tops) - len(tops))

    def page(self, top=None, limit=20):
        """The report as text: against everyone, or against one top player."""
        tops = [top] if top else self.tops
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            print_report(self.me, tops, 0 if top else self.skipped, compare(self.me, tops), self.metric, self.title,
                         limit, self.cooldowns, 0 if top else self.left_out)
            if self.timing and not self.cooldowns and not top:
                print("\nNo major cooldowns shared by most top players were found.")
        return out.getvalue()


def connect():
    key = load_key()
    if not key:
        raise UserError("Set WCL_API_KEY to your Warcraft Logs v1 client key.")
    return Api(key)


def load_report(api, link):
    report = api.get(f"report/fights/{link.code}", translate="true")
    if not report.get("fights"):
        raise UserError("This report has no readable fights. Is it private?")
    return report


def build_comparison(api, link, fight, player, top=10, metric=None, spec=None, timing=False, cooldowns=None,
                     log=lambda text: None):
    window = {"start": fight["start_time"], "end": fight["end_time"], "translate": "true"}
    cls, found_spec = find_spec(api.get(f"report/tables/summary/{link.code}", **window), player)
    spec = (spec or found_spec or "").replace(" ", "")
    metric = metric or ("hps" if (cls, spec) in HEALERS else link.metric or "dps")

    classes = api.get("classes", 30 * 86400)
    class_row = next((c for c in classes if c["name"].replace(" ", "") == cls), None)
    spec_row = next((s for s in (class_row or {}).get("specs", [])
                     if s["name"].replace(" ", "").casefold() == spec.casefold()), None)
    if not spec_row:
        raise UserError(f"Couldn't tell which {cls} spec {player['name']} played. Pass it with --spec.")

    me = load_performance(api, link.code, fight, player, metric)
    timing = timing or cooldowns is not None
    tops, skipped = load_top(api, fight, class_row["id"], spec_row["id"], metric, top, player, log)
    title = (f"{player['name']}, {spec_row['name']} {class_row['name']}: {fight['name']} "
             f"({DIFFICULTIES.get(fight.get('difficulty'), 'difficulty ' + str(fight.get('difficulty')))}"
             f"{'' if fight.get('kill') else ', WIPE compared with kills'})")
    return Comparison(me, tops, skipped, metric, title, timing,
                      pick_cooldowns(cooldowns, me, tops) if timing else [], spec_row["name"], class_row["name"],
                      title.split(": ", 1)[1],
                      f"{link.code}-{fight['id']}-{player['id']}-{metric}".replace(":", "_"))


def run(args):
    def log(text):
        if sys.stderr.isatty():
            print("\r\033[K" + text, end="", file=sys.stderr, flush=True)

    link = parse_url(args.url)
    api = connect()
    report = load_report(api, link)
    fight = pick_fight(report["fights"], args.fight or link.fight)
    player = pick_player(players_in(report, fight["id"]), args.player, link.source)
    start, end = parse_time(args.start), parse_time(args.end)
    pick_window(start, end, (fight["end_time"] - fight["start_time"]) / 1000)  # complain before loading everything
    result = build_comparison(api, link, fight, player, args.top, args.metric, args.spec, args.timing, args.cooldowns,
                              log).cut(start, end)
    print(result.page(limit=args.limit), end="")
    if args.each and len(result.tops) > 1:
        for i, top in enumerate(result.tops, 1):
            print_page_break(f"PLAYER {i} OF {len(result.tops)}: {top.name}")
            print(result.page(top, args.limit), end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="report link, in quotes, or just the report ID")
    parser.add_argument("--player", help="character name (not needed if the link has source=)")
    parser.add_argument("--fight", help="fight number or 'last', if the link doesn't have one")
    parser.add_argument("--start", metavar="TIME", help="compare only from this time into the fight, e.g. 1:30")
    parser.add_argument("--end", metavar="TIME", help="compare only up to this time into the fight, e.g. 2:45")
    parser.add_argument("--top", type=positive, default=10, help="how many top players to compare with (default 10)")
    parser.add_argument("--each", action="store_true", help="also print a page comparing you with each top player")
    parser.add_argument("--timing", action="store_true",
                        help="also compare when major cooldowns were used")
    parser.add_argument("--cooldowns", metavar="NAMES",
                        help='compare the timing of these abilities instead, e.g. "Trueshot, Volley"')
    parser.add_argument("--metric", choices=("dps", "hps"), help="default: hps for healers, otherwise from the link")
    parser.add_argument("--spec", help="override the detected spec, e.g. Frost")
    parser.add_argument("--limit", type=positive, default=20, help="abilities to show (default 20)")
    args = parser.parse_args()
    move_old_files()
    try:
        run(args)
    except UserError as e:
        sys.exit(f"Error: {e}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

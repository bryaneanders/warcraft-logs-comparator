"""Finished comparisons, kept on this computer so they can be opened again without any requests."""

import contextlib
import gzip
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import compare as c

FOLDER = c.user_folder("config") / "history"
VERSION = 1
UNREADABLE = (OSError, EOFError, ValueError, KeyError, TypeError)


@dataclass
class Entry:
    file: Path
    saved: float  # when, in seconds since 1970
    player: str
    fight: str
    metric: str
    rate: float


def save(result):
    """Keep a comparison, replacing an older one of the same fight, player and measure. Returns its file."""
    about = {"version": VERSION, "saved": time.time(), "player": result.me.name, "fight": result.fight,
             "metric": result.metric, "rate": result.me.rate}
    file = FOLDER / f"{result.key}.json.gz"
    FOLDER.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    # Two lines, so that listing the history only has to read the short first one.
    with gzip.open(tmp, "wt", encoding="utf-8") as out:
        out.write(json.dumps(about) + "\n" + json.dumps(asdict(result)) + "\n")
    tmp.replace(file)
    return file


def entries():
    """Everything saved, newest first. Files that can't be read are left alone and not listed."""
    found = []
    for file in FOLDER.glob("*.json.gz"):
        with contextlib.suppress(*UNREADABLE), gzip.open(file, "rt", encoding="utf-8") as lines:
            about = json.loads(lines.readline())
            if about["version"] == VERSION:
                found.append(Entry(file, float(about["saved"]), str(about["player"]), str(about["fight"]),
                                   str(about["metric"]), float(about["rate"])))
    return sorted(found, key=lambda e: e.saved, reverse=True)


def load(file):
    try:
        with gzip.open(file, "rt", encoding="utf-8") as lines:
            lines.readline()
            data = json.loads(lines.readline())
        data["me"] = c.Performance(**data["me"])
        data["tops"] = [c.Performance(**p) for p in data["tops"]]
        return c.Comparison(**data)
    except UNREADABLE:
        raise c.UserError("That saved comparison can't be opened any more. Compare again to replace it.") from None


def delete(file):
    try:
        file.unlink(missing_ok=True)
    except OSError as e:
        raise c.UserError(f"Couldn't remove it ({e.strerror}).") from None

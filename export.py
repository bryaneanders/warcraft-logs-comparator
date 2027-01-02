#!/usr/bin/env python3
"""Save every event of a Warcraft Logs fight as Parquet, ready to query with DuckDB."""

import argparse
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import compare as c

FOLDER = c.user_folder("config") / "exports"  # where the window saves fights
KEEP = 30 * 86400  # how long the window keeps a fight after it was last opened
# Linux terminals and the option after which each takes a command, the user's own choice first.
TERMINALS = (("xdg-terminal-exec",), ("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("ptyxis", "--"),
             ("kgx", "--"), ("konsole", "-e"), ("xfce4-terminal", "-x"), ("kitty",), ("alacritty", "-e"),
             ("foot",), ("xterm", "-e"))
UNFINISHED = ".unfinished-"
EVENT_COLUMNS = {
    "fight": "INTEGER", "time": "DOUBLE", "type": "VARCHAR",
    "source": "VARCHAR", "source_id": "INTEGER", "source_instance": "INTEGER", "source_kind": "VARCHAR",
    "source_friendly": "BOOLEAN",
    "target": "VARCHAR", "target_id": "INTEGER", "target_instance": "INTEGER", "target_kind": "VARCHAR",
    "target_friendly": "BOOLEAN",
    "ability": "VARCHAR", "ability_id": "BIGINT",
    "amount": "BIGINT", "absorbed": "BIGINT", "mitigated": "BIGINT", "unmitigated": "BIGINT", "overkill": "BIGINT",
    "overheal": "BIGINT", "tick": "BOOLEAN", "stack": "INTEGER",
    "attacker": "VARCHAR", "attacker_id": "INTEGER", "extra_ability": "VARCHAR", "extra_ability_id": "BIGINT",
    "timestamp": "BIGINT", "extra": "JSON",
}
FIGHT_COLUMNS = {
    "fight": "INTEGER", "name": "VARCHAR", "difficulty": "VARCHAR", "kill": "BOOLEAN", "seconds": "DOUBLE",
    "size": "INTEGER", "boss_id": "INTEGER", "start_time": "BIGINT", "end_time": "BIGINT",
}
ACTOR_COLUMNS = {
    "id": "INTEGER", "name": "VARCHAR", "kind": "VARCHAR", "class": "VARCHAR", "friendly": "BOOLEAN",
    "owner_id": "INTEGER", "owner": "VARCHAR", "game_id": "BIGINT",
}
# Fields that only move to a column of another name.
RENAMED = {"amount": "amount", "absorbed": "absorbed", "mitigated": "mitigated", "unmitigatedAmount": "unmitigated",
           "overkill": "overkill", "overheal": "overheal", "tick": "tick", "stack": "stack", "type": "type",
           "timestamp": "timestamp", "sourceInstance": "source_instance", "targetInstance": "target_instance",
           "sourceIsFriendly": "source_friendly", "targetIsFriendly": "target_friendly"}


# ---------------------------------------------------------------- rows

def read_actors(report):
    """Everyone in the report by ID: players, their pets, NPCs and bosses."""
    actors = {}
    for group in ("friendlies", "enemies", "friendlyPets", "enemyPets"):
        for a in report.get(group) or []:
            kind = {"NPC": "npc", "Boss": "boss", "Pet": "pet"}.get(a.get("type"), "player")
            actors.setdefault(a["id"], {
                "id": a["id"], "name": a.get("name"), "kind": kind, "class": a["type"] if kind == "player" else None,
                "friendly": group.startswith("friend"), "owner_id": a.get("petOwner"),
                "game_id": a.get("guid")})
    for a in actors.values():
        a["owner"] = actors.get(a["owner_id"], {}).get("name")
    return actors


def read_event(event, fight, actors):
    """One row. What has no column of its own is kept in extra, so nothing is lost."""
    rest = dict(event)
    rest.pop("fight", None)
    row = {"fight": fight["id"], "time": (event["timestamp"] - fight["start_time"]) / 1000}
    for field, column in RENAMED.items():
        value = rest.pop(field, None)
        row[column] = round(value) if isinstance(value, float) else value

    def actor(field):
        named = rest.pop(field, None) or {}  # given instead of an ID for the environment
        number = rest.pop(field + "ID", named.get("id"))
        known = actors.get(number) or {}
        return number, known.get("name") or named.get("name"), known.get("kind") or (named and "npc") or None

    for side in ("source", "target"):
        row[side + "_id"], row[side], row[side + "_kind"] = actor(side)
    # A shield names the attack it absorbed, and a death its killing blow.
    attacker, killer = actor("attacker"), actor("killer")
    row["attacker_id"], row["attacker"], _ = killer if attacker[0] is None else attacker
    ability, other, killing = (rest.pop(k, None) or {} for k in ("ability", "extraAbility", "killingAbility"))
    other = other or killing
    row["ability"], row["ability_id"] = ability.get("name"), ability.get("guid")
    row["extra_ability"], row["extra_ability_id"] = other.get("name"), other.get("guid")
    row["extra"] = rest or None
    return row


def read_fight(fight):
    return {"fight": fight["id"], "name": fight.get("name"),
            "difficulty": c.DIFFICULTIES.get(fight.get("difficulty"), str(fight.get("difficulty"))),
            "kill": bool(fight.get("kill")), "seconds": (fight["end_time"] - fight["start_time"]) / 1000,
            "size": fight.get("size"), "boss_id": fight["boss"], "start_time": fight["start_time"],
            "end_time": fight["end_time"]}


def load_rows(api, code, fight, actors, log):
    """Every event of everyone in the fight, a page at a time."""
    start, length = fight["start_time"], fight["end_time"] - fight["start_time"]
    while start is not None and start < fight["end_time"]:
        log(f"Fight {fight['id']}, {fight.get('name')}: {(start - fight['start_time']) * 100 // length}%")
        page = api.get(f"report/events/summary/{code}", start=start, end=fight["end_time"], translate="true")
        for event in page.get("events") or []:
            yield read_event(event, fight, actors)
        following = page.get("nextPageTimestamp")
        start = following if following and following > start else None


# -------------------------------------------------------------- DuckDB

INSTALL_PAGE = "https://duckdb.org/install"
INSTALL_COMMAND = "curl https://install.duckdb.org | sh"  # DuckDB's own, for Linux and the Mac


def find_duckdb():
    # An app started from a menu or the Mac's Finder isn't told about all the folders where DuckDB is usually installed.
    usual = ["/opt/homebrew/bin", "/home/linuxbrew/.linuxbrew/bin", "/usr/local/bin",
             str(Path.home() / ".local" / "bin"), str(Path.home() / ".duckdb" / "cli" / "latest")]
    program = shutil.which("duckdb") or shutil.which("duckdb", path=os.pathsep.join(usual))
    if not program:
        raise c.UserError(f"DuckDB wasn't found. Install its command line program from {INSTALL_PAGE}")
    return program


def text(value):
    return "'" + str(value).replace("'", "''") + "'"


def clean_environment():
    """The environment without the packaged Linux app's own libraries, which would break other programs."""
    environment = dict(os.environ)
    if getattr(sys, "frozen", False):
        original = environment.pop("LD_LIBRARY_PATH_ORIG", None)
        environment.pop("LD_LIBRARY_PATH", None)
        if original:
            environment["LD_LIBRARY_PATH"] = original
    return environment


def run_sql(program, sql, database=":memory:"):
    # An empty init file, so that nobody's own DuckDB settings get in the way.
    done = subprocess.run([program, "-init", os.devnull, "-bail", str(database), "-c", sql],
                          stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                          env=clean_environment(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise c.UserError(f"DuckDB stopped with an error:\n{(done.stderr or done.stdout).strip()}")
    return done.stdout


def write_parquet(program, file, columns, rows):
    """Write rows to a Parquet file, which only appears once it's complete. Returns how many there were."""
    count = 0
    with tempfile.TemporaryDirectory(dir=file.parent, prefix=UNFINISHED) as folder:
        source, target = Path(folder, "rows.json"), Path(folder, "rows.parquet")
        with source.open("w", encoding="utf-8") as f:
            for count, row in enumerate(rows, 1):
                f.write(json.dumps(row) + "\n")
        kinds = ", ".join(f"{text(name)}: {text(kind)}" for name, kind in columns.items())
        run_sql(program, f"COPY (SELECT * FROM read_json({text(source)}, format = 'newline_delimited', "
                         f"columns = {{{kinds}}})) TO {text(target)} (FORMAT parquet, COMPRESSION zstd)")
        target.replace(file)
    return count


def write_database(program, folder):
    """A small database whose views read the Parquet files, including ones added later."""
    def view(name, files, rest=""):
        return f"CREATE OR REPLACE VIEW {name} AS SELECT * FROM read_parquet({text(folder / files)}){rest};"
    database = folder / "report.duckdb"
    sql = "\n".join([
        view("fights", "fights.parquet"), view("actors", "actors.parquet"), view("events", "events/*.parquet"),
        "CREATE OR REPLACE VIEW damage_taken AS SELECT fight, time, target AS player, ability, ability_id, source, "
        "source_friendly, amount, absorbed, overkill, "
        "amount + coalesce(absorbed, 0) + coalesce(overkill, 0) AS total, mitigated, unmitigated, tick "
        "FROM events WHERE type = 'damage' AND target_kind = 'player';"])
    try:
        run_sql(program, sql, database)
    except c.UserError:
        # DuckDB can't change a file that's open in another window, but its views find new fights by themselves.
        if not database.exists():
            raise


def is_saved(folder, fight):
    return (folder / "report.duckdb").exists() and event_file(folder, fight).exists()


def event_file(folder, fight):
    return folder / "events" / f"fight-{fight['id']:03}.parquet"


def is_older(file, seconds):
    return time.time() - file.stat().st_mtime > seconds


def mark_opened(folder, fight):
    """A fight's file is dated by when it was last opened, which decides how long it's kept."""
    with contextlib.suppress(OSError):
        os.utime(event_file(folder, fight))


def tidy(root):
    """Clear the window's own folder of fights nobody opened for a while, and of downloads that were cut off."""
    for folder in [f for f in root.glob("*") if f.is_dir()]:
        # Anything that can't be removed, such as a file in use, is left for next time.
        with contextlib.suppress(OSError):
            for part in [*folder.glob(UNFINISHED + "*"), *folder.glob(f"events/{UNFINISHED}*")]:
                # A download still running in another window keeps adding to its files.
                if all(is_older(f, 3600) for f in [part, *part.iterdir()]):
                    shutil.rmtree(part, ignore_errors=True)
            for file in folder.glob("events/fight-*.parquet"):
                if is_older(file, KEEP):
                    file.unlink()
            if not any(folder.glob("events/*")) and is_older(folder / "fights.parquet", KEEP):
                for name in ("report.duckdb", "actors.parquet", "open.command", "fights.parquet"):
                    (folder / name).unlink(missing_ok=True)
                (folder / "events").rmdir()
                folder.rmdir()  # fails if someone put a file of their own here, which then stays


# ------------------------------------------------------------ terminal

def duckdb_command(program, folder, fight):
    """DuckDB with a fight's report open. Read-only, so that several windows can have it open at once."""
    return [program, "-readonly", str(folder / "report.duckdb"),
            "-cmd", ".print Tables: damage_taken, events, fights, actors. DESCRIBE events; lists the columns.",
            "-cmd", ".print For example:",
            "-cmd", ".print   SELECT time, player, ability, source, amount FROM damage_taken "
                    f"WHERE fight = {fight['id']} AND amount > 10000 ORDER BY time;"]


def open_terminal(command, folder):
    """Run a command in a new terminal window."""
    options = {"env": clean_environment(), "cwd": folder}
    if sys.platform == "win32":
        subprocess.Popen(command, creationflags=subprocess.CREATE_NEW_CONSOLE, **options)
        return
    if sys.platform == "darwin":
        script = folder / "open.command"  # the Mac runs these in a terminal
        script.write_text(f"#!/bin/sh\nexec {shlex.join(command)}\n", "utf-8")
        script.chmod(0o755)
        start = ["open", str(script)]
    else:
        start = next(([found, *rest, *command] for name, *rest in TERMINALS if (found := shutil.which(name))), None)
        if not start:
            raise c.UserError(f"No terminal program was found. Open one and run: {shlex.join(command[:3])}")
    subprocess.Popen(start, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, **options)


def open_duckdb(program, folder, fight):
    try:
        open_terminal(duckdb_command(program, folder, fight), folder)
    except OSError as e:
        raise c.UserError(f"Couldn't open a terminal: {e.strerror or e}") from None


# ------------------------------------------------------------- command

def export(api, link, program, folder=None, wanted=None, everything=False, log=lambda text: None, say=print,
           report=None):
    """Save the wanted fights. Returns the folder and the fights."""
    report = report or c.load_report(api, link)
    if everything:
        fights = [f for f in report["fights"] if f.get("boss")]
        if not fights:
            raise c.UserError("This report has no boss fights.")
    else:
        fights = [c.pick_fight(report["fights"], wanted or link.fight)]
    folder = Path(folder or link.code.replace(":", "_")).resolve()
    if any(character in str(folder) for character in "*?["):
        raise c.UserError("DuckDB can't read from a folder with *, ? or [ in its path. Choose another with --output.")
    actors = read_actors(report)
    try:
        (folder / "events").mkdir(parents=True, exist_ok=True)
        write_parquet(program, folder / "fights.parquet", FIGHT_COLUMNS,
                      (read_fight(f) for f in report["fights"] if f.get("boss")))
        write_parquet(program, folder / "actors.parquet", ACTOR_COLUMNS, actors.values())
        for fight in fights:
            file = event_file(folder, fight)
            if file.exists():
                say(f"Fight {fight['id']}, {fight.get('name')}: already saved")
                continue
            count = write_parquet(program, file, EVENT_COLUMNS, load_rows(api, link.code, fight, actors, log))
            log("")
            say(f"Fight {fight['id']}, {fight.get('name')}: {count:,} events")
    except OSError as e:
        raise c.UserError(f"Couldn't write to {folder}: {e.strerror or e}") from None
    finally:
        log("")
        # Whatever was finished can be queried, even if a later fight failed.
        if any((folder / "events").glob("*.parquet")):
            write_database(program, folder)
    return folder, fights


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="report link, in quotes, or just the report ID")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--fight", help="fight number or 'last', if the link doesn't have one")
    which.add_argument("--all", action="store_true", help="every boss fight in the report; fights already saved are "
                                                          "skipped, so it can be continued later")
    parser.add_argument("--output", metavar="FOLDER", help="where to save (default: a folder named after the report)")
    parser.add_argument("--open", action="store_true", help="then open DuckDB in a new terminal window")
    args = parser.parse_args()

    def log(line):
        if sys.stderr.isatty():
            print("\r\033[K" + line, end="", file=sys.stderr, flush=True)

    c.move_old_files()
    try:
        link, program = c.parse_url(args.url), find_duckdb()
        folder, fights = export(c.connect(), link, program, args.output, args.fight, args.all, log)
        print(f'\nQuery it with:\n  duckdb "{folder / "report.duckdb"}"')
        if args.open:
            open_duckdb(program, folder, fights[-1])
    except c.UserError as e:
        sys.exit(f"Error: {e}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

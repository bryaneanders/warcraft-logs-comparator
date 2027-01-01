import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import compare as c
import export

CODE = "1M9D4mbcGXKTYFZB"
FIGHT = {"id": 2, "boss": 9, "name": "Boss", "difficulty": 5, "kill": True, "size": 20, "start_time": 1000,
         "end_time": 61000}
WIPE = {**FIGHT, "id": 3, "kill": False, "start_time": 70000, "end_time": 90000}
REPORT = {
    "fights": [{"id": 1, "boss": 0, "start_time": 0, "end_time": 900}, FIGHT, WIPE],
    "friendlies": [{"id": 1, "name": "Zoë", "type": "Mage", "guid": 11}, {"id": 2, "name": "Helper", "type": "NPC"}],
    "enemies": [{"id": 5, "name": "Big O'Boss", "type": "Boss", "guid": 55}],
    "friendlyPets": [{"id": 7, "name": "Cat", "type": "Pet", "petOwner": 1}],
}
BLAST = {"name": "Blast", "guid": 100, "type": 4}


def hit(at, amount, target=1, **extra):
    return {"timestamp": at, "type": "damage", "sourceID": 5, "sourceIsFriendly": False, "targetID": target,
            "targetIsFriendly": True, "ability": BLAST, "fight": 2, "amount": amount, **extra}


class FakeApi:
    def __init__(self, fail_at=None):
        self.calls, self.fail_at = [], fail_at

    def get(self, path, ttl=None, trim=None, **params):
        if path.startswith("report/fights/"):
            return REPORT
        self.calls.append(params["start"])
        if params["start"] == self.fail_at:
            raise c.UserError("limit")
        if params["start"] == 1000:
            return {"events": [hit(2500, 20000, absorbed=500, hitPoints=7), hit(3000, 9000)], "nextPageTimestamp": 4000}
        if params["start"] == 4000:
            return {"events": [hit(4000, 30000, target=7), hit(5000, 10001, overkill=3)]}
        return {"events": [hit(71000, 50000.0)]}


class Rows(unittest.TestCase):
    def setUp(self):
        self.actors = export.read_actors(REPORT)

    def test_actors(self):
        self.assertEqual([(a["kind"], a["class"], a["friendly"], a["owner"]) for a in self.actors.values()],
                         [("player", "Mage", True, None), ("npc", None, True, None), ("boss", None, False, None),
                          ("pet", None, True, "Zoë")])

    def test_event(self):
        row = export.read_event(hit(2500, 20000, absorbed=500, hitPoints=7), FIGHT, self.actors)
        self.assertEqual((row["time"], row["source"], row["target"], row["target_kind"], row["ability"],
                          row["amount"], row["absorbed"], row["extra"]),
                         (1.5, "Big O'Boss", "Zoë", "player", "Blast", 20000, 500, {"hitPoints": 7}))

    def test_columns_match(self):
        self.assertEqual(set(export.read_event(hit(2500, 1), FIGHT, self.actors)), set(export.EVENT_COLUMNS))
        self.assertEqual(set(export.read_fight(FIGHT)), set(export.FIGHT_COLUMNS))
        self.assertEqual(set(self.actors[1]), set(export.ACTOR_COLUMNS))

    def test_shield_names_the_attack_and_death_the_killing_blow(self):
        shield = {"timestamp": 2000, "type": "absorbed", "sourceID": 1, "targetID": 1, "ability": {"name": "Ward"},
                  "attackerID": 5, "extraAbility": BLAST, "amount": 9}
        death = {"timestamp": 2000, "type": "death", "source": {"name": "Environment", "id": -1}, "targetID": 1,
                 "ability": {"name": "Unknown Ability", "guid": 0}, "killerID": 5, "killingAbility": BLAST}
        for event in (shield, death):
            row = export.read_event(event, FIGHT, self.actors)
            self.assertEqual((row["attacker"], row["extra_ability"], row["extra"]), ("Big O'Boss", "Blast", None))
        self.assertEqual((row["source"], row["source_kind"]), ("Environment", "npc"))

    def test_unknown_actor_keeps_its_id(self):
        row = export.read_event(hit(2000, 1, target=99), FIGHT, self.actors)
        self.assertEqual((row["target_id"], row["target"], row["target_kind"]), (99, None, None))

    def test_duckdb_missing(self):
        with mock.patch("shutil.which", return_value=None), self.assertRaisesRegex(c.UserError, "duckdb.org"):
            export.find_duckdb()


class Terminal(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name, "it's here")
        self.folder.mkdir()

    def open(self, platform, which=lambda name: None):
        with mock.patch.object(sys, "platform", platform), mock.patch("shutil.which", which), \
                mock.patch.object(subprocess, "CREATE_NEW_CONSOLE", 16, create=True), \
                mock.patch.object(subprocess, "Popen") as popen:
            export.open_duckdb("/bin/duckdb", self.folder, FIGHT)
        return popen.call_args

    def test_linux_uses_the_first_terminal_found(self):
        found = {"gnome-terminal": "/usr/bin/gnome-terminal", "xterm": "/usr/bin/xterm"}
        command = self.open("linux", found.get).args[0]
        self.assertEqual(command[:5], ["/usr/bin/gnome-terminal", "--", "/bin/duckdb", "-readonly",
                                       str(self.folder / "report.duckdb")])
        self.assertIn("fight = 2 ", command[-1])

    def test_linux_without_a_terminal(self):
        with self.assertRaisesRegex(c.UserError, "No terminal"):
            self.open("linux")

    def test_windows_opens_a_console(self):
        call = self.open("win32")
        self.assertEqual((call.args[0][0], call.kwargs["creationflags"]), ("/bin/duckdb", 16))

    def test_mac_runs_a_script(self):
        script = Path(self.open("darwin").args[0][1])
        self.assertEqual(script.name, "open.command")
        words = shlex.split(script.read_text("utf-8").splitlines()[1])
        self.assertEqual(words[:4], ["exec", "/bin/duckdb", "-readonly", str(self.folder / "report.duckdb")])

    def test_packaged_app_keeps_its_libraries_to_itself(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/tmp/_MEI", "LD_LIBRARY_PATH_ORIG": "/mine"}):
            self.assertEqual(export.clean_environment()["LD_LIBRARY_PATH"], "/mine")
            del os.environ["LD_LIBRARY_PATH_ORIG"]
            self.assertNotIn("LD_LIBRARY_PATH", export.clean_environment())


class Tidy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def file(self, name, days=0.0):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("x")
        self.age(file, days)
        return file

    def age(self, file, days):
        os.utime(file, (time.time() - days * 86400,) * 2)

    def left(self):
        export.tidy(self.root)
        return sorted(f.relative_to(self.root).as_posix() for f in self.root.rglob("*") if f.is_file())

    def test_old_fights_go_and_recent_ones_stay(self):
        self.file("a/fights.parquet", 50)
        self.file("a/events/fight-001.parquet", 31)
        self.file("a/events/fight-002.parquet", 29)
        self.assertEqual(self.left(), ["a/events/fight-002.parquet", "a/fights.parquet"])

    def test_opening_a_fight_keeps_it(self):
        self.file("a/events/fight-002.parquet", 31)
        export.mark_opened(self.root / "a", FIGHT)
        self.assertEqual(self.left(), ["a/events/fight-002.parquet"])

    def test_report_without_fights_goes(self):
        for name in ("fights.parquet", "actors.parquet", "report.duckdb", "events/fight-001.parquet"):
            self.file("a/" + name, 31)
        self.assertEqual(self.left(), [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_other_files_are_never_removed(self):
        self.file("a/fights.parquet", 99)
        self.file("a/events/fight-001.parquet", 99)
        self.file("a/my query.sql", 99)
        self.file("notes.txt", 99)
        self.assertEqual(self.left(), ["a/my query.sql", "notes.txt"])

    def test_cut_off_downloads_go_but_running_ones_stay(self):
        for name, days in (("old", 1), ("running", 0)):
            self.file(f"a/events/.unfinished-{name}/rows.json", days)
            self.age(self.root / f"a/events/.unfinished-{name}", 1)
        self.assertEqual(self.left(), ["a/events/.unfinished-running/rows.json"])

    def test_nothing_exported_yet(self):
        export.tidy(self.root / "missing")


@unittest.skipUnless(shutil.which("duckdb"), "needs the duckdb program")
class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name, "it's a report")
        self.program, self.said = export.find_duckdb(), []

    def export(self, api, **options):
        return export.export(api, c.parse_url(CODE), self.program, self.folder, say=self.said.append, **options)

    def query(self, sql):
        done = subprocess.run([self.program, "-init", os.devnull, "-json", self.folder / "report.duckdb", "-c", sql],
                              stdin=subprocess.DEVNULL, capture_output=True, check=True, encoding="utf-8")
        return json.loads(done.stdout)

    def test_big_hits_from_a_spell(self):
        self.export(FakeApi(), wanted="2")
        rows = self.query("SELECT player, time, amount, total FROM damage_taken WHERE ability = 'Blast' "
                          "AND amount > 10000 ORDER BY time")
        self.assertEqual([tuple(r.values()) for r in rows], [("Zoë", 1.5, 20000, 20500), ("Zoë", 4, 10001, 10004)])
        self.assertEqual(self.query("SELECT count(*) AS n FROM events")[0]["n"], 4)
        self.assertEqual(self.query("SELECT extra->>'hitPoints' AS hp FROM events WHERE time = 1.5")[0]["hp"], "7")

    def test_saved_fights_are_not_downloaded_again(self):
        self.export(FakeApi(), wanted="2")
        api = FakeApi()
        self.export(api, everything=True)
        self.assertEqual(api.calls, [70000])
        self.assertEqual(self.query("SELECT list(DISTINCT fight ORDER BY fight) AS f FROM events")[0]["f"], [2, 3])
        self.assertEqual(self.query("SELECT count(*) AS n FROM fights")[0]["n"], 2)

    def test_new_fight_while_duckdb_is_open(self):
        self.export(FakeApi(), wanted="2")
        window = subprocess.Popen([self.program, "-init", os.devnull, "-readonly", self.folder / "report.duckdb"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            window.stdin.write(b"SELECT 'ready';\n")
            window.stdin.flush()
            while b"ready" not in (line := window.stdout.readline()):
                self.assertTrue(line, "DuckDB stopped")
            self.export(FakeApi(), wanted="3")
        finally:
            window.communicate()
        self.assertEqual(self.query("SELECT count(DISTINCT fight) AS n FROM events")[0]["n"], 2)

    def test_stopping_partway_keeps_only_finished_fights(self):
        with self.assertRaisesRegex(c.UserError, "limit"):
            self.export(FakeApi(fail_at=70000), everything=True)
        self.assertEqual(self.query("SELECT DISTINCT fight FROM events"), [{"fight": 2}])
        self.assertEqual([f.name for f in (self.folder / "events").iterdir()], ["fight-002.parquet"])

    def test_nothing_left_behind_when_the_first_fight_fails(self):
        with self.assertRaisesRegex(c.UserError, "limit"):
            self.export(FakeApi(fail_at=4000), wanted="2")
        self.assertEqual(list((self.folder / "events").iterdir()), [])


if __name__ == "__main__":
    unittest.main()

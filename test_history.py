import gzip
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import compare as c
import history


def comparison(key="code-1-2-dps", name="Zoë"):
    def player(name, total):
        return c.Performance(name, 60, [{"name": "Shot", "guid": 1, "total": total,
                                         "subentries": [{"name": "Wolf", "total": 5, "actorType": "Pet"}]}],
                             [{"name": "Shot", "guid": 1, "total": 6}], {"stats": {"Crit": {"max": 9}}}, 300, rank=1,
                             url="https://example.com", timeline={"Burst": [1.5, 50]}, phases=[(1, 0.0), (2, 30.5)])
    return c.Comparison(player(name, 60000), [player("夜", 90000), player("Bob", 99000)], 1, "dps", "Title", True,
                        ["Burst"], "Survival", "Hunter", "Boss (Mythic)", key)


class History(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(history, "FOLDER", Path(folder.name) / "new" / "history")
        patch.start()
        self.addCleanup(patch.stop)

    def test_opens_exactly_as_it_was(self):
        result = comparison()
        opened = history.load(history.save(result))
        self.assertEqual(opened.page(), result.page())
        self.assertEqual(opened.page(opened.tops[1]), result.page(result.tops[1]))
        self.assertEqual(opened.me.output, result.me.output)

    def test_parts_of_the_fight_still_work(self):
        result = comparison()
        for p in [result.me, *result.tops]:
            p.hits, p.presses = {"1:2": [[5, 100, 0], [40, 300, 0]]}, {"1": [5, 40]}
        opened = history.load(history.save(result))
        self.assertEqual(opened.cut(30, 50).me.window, (30, 50))
        self.assertEqual(opened.cut(30, 50).page(), result.cut(30, 50).page())

    def test_lists_newest_first_and_replaces_repeats(self):
        for now, key, name in ((1, "a", "Old"), (2, "b", "Ann"), (3, "a", "New")):
            with mock.patch("time.time", return_value=now):
                history.save(comparison(key, name))
        self.assertEqual([(e.player, e.saved) for e in history.entries()], [("New", 3), ("Ann", 2)])

    def test_nothing_saved_yet(self):
        self.assertEqual(history.entries(), [])

    def test_damaged_files_are_skipped_and_kept(self):
        good = history.save(comparison())
        cut = history.FOLDER / "cut.json.gz"
        cut.write_bytes(good.read_bytes()[:40])
        (history.FOLDER / "junk.json.gz").write_text("junk")
        with gzip.open(history.FOLDER / "list.json.gz", "wt") as file:
            file.write("[]\n")
        self.assertEqual([e.file for e in history.entries()], [good])
        self.assertTrue(cut.exists())
        with self.assertRaises(c.UserError):
            history.load(cut)

    def test_delete(self):
        file = history.save(comparison())
        history.delete(file)
        history.delete(file)  # already gone is fine
        self.assertEqual(history.entries(), [])


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import os
import stat
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import compare as c


def entry(name, guid, total, subs=None, **extra):
    e = {"name": name, "guid": guid, "total": total, **extra}
    if subs:
        e["subentries"] = subs
    return e


def perf(name, seconds, output, casts):
    return c.Performance(name=name, seconds=seconds, output=output, casts=casts)


class ParseUrl(unittest.TestCase):
    def test_query_link(self):
        link = c.parse_url("https://www.warcraftlogs.com/reports/1M9D4mbcGXKTYFZB?fight=14&type=damage-done")
        self.assertEqual((link.code, link.fight, link.source, link.metric), ("1M9D4mbcGXKTYFZB", "14", None, "dps"))

    def test_hash_link_with_source_and_healing(self):
        link = c.parse_url("https://www.warcraftlogs.com/reports/1M9D4mbcGXKTYFZB#fight=last&type=healing&source=3")
        self.assertEqual((link.fight, link.source, link.metric), ("last", 3, "hps"))

    def test_other_views_leave_metric_open(self):
        self.assertIsNone(c.parse_url("https://www.warcraftlogs.com/reports/1M9D4mbcGXKTYFZB?fight=1&type=casts").metric)

    def test_id_alone(self):
        for text in ("1M9D4mbcGXKTYFZB", " 1M9D4mbcGXKTYFZB\n", "a:1M9D4mbcGXKTYFZB"):
            link = c.parse_url(text)
            self.assertEqual((link.code, link.fight, link.source, link.metric), (text.strip(), None, None, None))

    def test_id_with_the_end_of_a_link(self):
        link = c.parse_url("1M9D4mbcGXKTYFZB?fight=14&type=healing&source=3")
        self.assertEqual((link.code, link.fight, link.source, link.metric), ("1M9D4mbcGXKTYFZB", "14", 3, "hps"))

    def test_rejects_things_that_are_not_an_id(self):
        for bad in ("", "1M9D4mbcGXKTYFZ", "1M9D4mbcGXKTYFZBx", "1M9D4mbc-XKTYFZB", "1M9D4mbcGXKTYFZB.example.com"):
            with self.assertRaises(c.UserError):
                c.parse_url(bad)

    def test_rejects_other_sites_and_pages(self):
        for bad in ("https://example.com/reports/1M9D4mbcGXKTYFZB", "https://www.warcraftlogs.com/zone/rankings/1",
                    "https://evilwarcraftlogs.com/reports/1M9D4mbcGXKTYFZB"):
            with self.assertRaises(c.UserError):
                c.parse_url(bad)


class MoveOldFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        patch = mock.patch.object(c, "user_folder", lambda kind, app="new": base / app / kind)
        patch.start()
        self.addCleanup(patch.stop)
        self.old, self.new = base / "top-log-comparator" / "config", base / "new" / "config"

    def write(self, folder, name, text, age=0):
        file = folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        os.utime(file, (1000 - age, 1000 - age))

    def test_moves_everything_and_removes_the_old_folder(self):
        self.write(self.old, "api-key.txt", "key")
        self.write(self.old, "history/a.json.gz", "a")
        c.move_old_files()
        self.assertEqual((self.new / "api-key.txt").read_text(), "key")
        self.assertEqual((self.new / "history" / "a.json.gz").read_text(), "a")
        self.assertFalse(self.old.exists())

    def test_keeps_whichever_is_newer(self):
        self.write(self.old, "api-key.txt", "old key", age=5)
        self.write(self.new, "api-key.txt", "new key")
        self.write(self.old, "history/a.json.gz", "later")
        self.write(self.new, "history/a.json.gz", "earlier", age=5)
        c.move_old_files()
        self.assertEqual((self.new / "api-key.txt").read_text(), "new key")
        self.assertEqual((self.new / "history" / "a.json.gz").read_text(), "later")

    def test_nothing_to_move(self):
        c.move_old_files()
        self.assertFalse(self.new.exists())


class UnknownReport(unittest.TestCase):
    def test_says_what_to_check(self):
        error = urllib.error.HTTPError("https://x/?api_key=secret", 400, "Bad Request", {}, None)
        self.addCleanup(error.close)
        with mock.patch("urllib.request.urlopen", side_effect=error), self.assertRaises(c.UserError) as caught:
            c.load_report(c.Api("secret"), c.parse_url("AAAAAAAAAAAAAAAA"))
        self.assertIn("can't find that report", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))


class Key(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "new" / "api-key.txt"
        for patch in (mock.patch.object(c, "KEY_FILE", self.file), mock.patch.dict(os.environ, {"WCL_API_KEY": "env"})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_saved_key_wins_over_environment(self):
        self.assertEqual(c.load_key(), "env")
        c.save_key("first")
        c.save_key("second")
        self.assertEqual(c.load_key(), "second")

    @unittest.skipIf(os.name == "nt", "Windows protects the user's folder instead")
    def test_saved_key_is_private(self):
        c.save_key("secret")
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)


class PickFight(unittest.TestCase):
    fights = [{"id": 1, "boss": 0}, {"id": 2, "boss": 9}, {"id": 3, "boss": 9}, {"id": 4, "boss": 0}]

    def test_last_is_last_boss_fight(self):
        self.assertEqual(c.pick_fight(self.fights, "last")["id"], 3)

    def test_trash_and_missing_are_errors(self):
        for f in ("1", "99", None, "abc"):
            with self.assertRaises(c.UserError):
                c.pick_fight(self.fights, f)


class Impact(unittest.TestCase):
    def test_split_adds_up_to_gap(self):
        casts, per_cast = c.split_gap(900, 6, 2000, 10)
        self.assertAlmostEqual(casts + per_cast, -1100)
        self.assertLess(casts, 0)
        self.assertLess(per_cast, 0)

    def test_same_cast_value_is_all_casts(self):
        casts, per_cast = c.split_gap(500, 5, 1000, 10)
        self.assertAlmostEqual(casts, -500)
        self.assertAlmostEqual(per_cast, 0)

    def test_no_split_without_casts(self):
        self.assertIsNone(c.split_gap(500, 0, 1000, 10))
        self.assertIsNone(c.split_gap(500, 5, 1000, 0))


class Compare(unittest.TestCase):
    def test_sorted_and_normalised_for_length(self):
        me = perf("me", 100, [entry("A", 1, 10000), entry("B", 2, 1000)], [entry("A", 1, 10)])
        top = perf("top", 200, [entry("A", 1, 20000), entry("B", 2, 100000)], [entry("A", 1, 20)])
        rows = c.compare(me, [top]).rows
        self.assertEqual([r.name for r in rows], ["B", "A"])
        self.assertAlmostEqual(rows[0].gap, 10 - 500)
        self.assertAlmostEqual(rows[1].gap, 0)
        self.assertAlmostEqual(rows[1].my_cpm, 6)

    def test_sorted_from_behind_to_ahead(self):
        me = perf("me", 1, [entry("Ahead", 1, 900), entry("Behind", 2, 100), entry("Bit", 3, 110)], [])
        top = perf("t", 1, [entry("Ahead", 1, 100), entry("Behind", 2, 500), entry("Bit", 3, 100)], [])
        self.assertEqual([r.name for r in c.compare(me, [top]).rows], ["Behind", "Bit", "Ahead"])

    def test_cast_and_damage_ids_join_by_name(self):
        me = perf("me", 60, [entry("Volley", 260247, 600)], [entry("Volley", 260243, 2)])
        row = c.compare(me, [me]).rows[0]
        self.assertAlmostEqual(row.my_cpm, 2)

    def test_custom_pet_names_join_by_id(self):
        def pet(n):
            return entry(n, 688, 600, [entry("Firebolt", 3110, 600, actorName=n, actorType="Pet")])
        rows = c.compare(perf("me", 60, [pet("Zep")], []), [perf("t", 60, [pet("Bob")], [])]).rows
        self.assertEqual([r.name for r in rows], ["Pet: Firebolt"])

    def test_pet_seen_once_is_marked(self):
        pet = entry("Zep", 688, 600, [entry("Firebolt", 3110, 600, actorName="Zep", actorType="Pet")])
        rows = c.compare(perf("me", 60, [pet], []), [perf("t", 60, [], [])]).rows
        self.assertEqual([r.name for r in rows], ["Zep (pet)"])

    def test_cast_of_nested_ability_joins_its_parent(self):
        out = [entry("Hand", 1, 600, [entry("Hand", 1, 300), entry("Ruination", 2, 300)])]
        result = c.compare(perf("me", 60, out, [entry("Hand", 1, 3), entry("Ruination", 9, 1)]), [perf("t", 60, out, [])])
        self.assertAlmostEqual(result.rows[0].my_cpm, 4)
        self.assertEqual(result.cast_only, [])

    def test_casts_without_output_are_listed_apart(self):
        me = perf("me", 60, [entry("A", 1, 60)], [])
        top = perf("t", 60, [entry("A", 1, 60)], [entry("Buff", 7, 3)])
        result = c.compare(me, [top])
        self.assertEqual([r.name for r in result.rows], ["A"])
        self.assertEqual([r.name for r in result.cast_only], ["Buff"])

    def test_counts_users_and_median(self):
        me = perf("me", 10, [], [])
        tops = [perf(str(i), 10, [entry("A", 1, t)] if t else [], []) for i, t in enumerate((100, 200, 0))]
        row = c.compare(me, tops).rows[0]
        self.assertEqual((row.used_by, row.top_rate), (2, 10))


class Report(unittest.TestCase):
    def render(self, tops):
        me = perf("me", 60, [entry("A", 1, 60000), entry("Mine", 3, 30000)], [entry("A", 1, 10)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            c.print_report(me, tops, 0, c.compare(me, tops), "dps", "Title", 20)
        return out.getvalue()

    def test_single_player_page_names_them_and_their_log(self):
        top = perf("Rival", 60, [entry("A", 1, 120000)], [entry("A", 1, 20)])
        top.rank, top.url = 4, "https://www.warcraftlogs.com/reports/x"
        text = self.render([top])
        self.assertIn("Compared with Rival, rank 4\nhttps://www.warcraftlogs.com/reports/x", text)
        self.assertIn("they never used it", text)
        self.assertNotIn("median", text)

    def test_limit_keeps_biggest_gaps_in_both_directions(self):
        me = perf("me", 1, [entry("Ahead", 1, 900), entry("Behind", 2, 100), entry("Bit", 3, 110)], [])
        top = perf("t", 1, [entry("Ahead", 1, 100), entry("Behind", 2, 500), entry("Bit", 3, 100)], [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            c.print_report(me, [top], 0, c.compare(me, [top]), "dps", "Title", 2)
        text = out.getvalue()
        self.assertLess(text.index("Behind"), text.index("Ahead "))
        self.assertNotIn("Bit", text)

    def test_group_page_uses_median(self):
        top = perf("Rival", 60, [entry("A", 1, 120000)], [])
        text = self.render([top, top])
        self.assertIn("Top 2 median", text)
        self.assertNotIn("Compared with", text)


class TimeRange(unittest.TestCase):
    def test_reads_times(self):
        for text, seconds in (("1:30", 90), (" 0:05 ", 5), ("90", 90), ("", None), (None, None), ("12:00", 720)):
            self.assertEqual(c.parse_time(text), seconds)
        for text in ("1:5", "1.5", "-3", "abc", "1:2:3", ":30"):
            with self.assertRaises(c.UserError):
                c.parse_time(text)

    def test_window(self):
        self.assertEqual(c.pick_window(60, 90, 300.4), (60, 90))
        self.assertEqual(c.pick_window(60, None, 300.4), (60, 300.4))
        self.assertEqual(c.pick_window(60, 900, 300.4), (60, 300.4))
        for start, end in ((None, None), (0, 300), (0, 900)):  # 300 is how the whole fight's length is shown
            self.assertIsNone(c.pick_window(start, end, 300.4))
        for start, end in ((300, None), (90, 90), (90, 60), (None, 0)):
            with self.assertRaises(c.UserError):
                c.pick_window(start, end, 300.4)

    def comparison(self):
        """A 150-second fight compared with top players whose fights lasted 50, 100 and 200 seconds.

        Everyone hits for 100 and casts once every 10 seconds, and their pet hits for 10 alongside.
        """
        asked = []

        def get(path, ttl=None, trim=None, **args):
            asked.append(path)
            start, end = args.get("start", 0), args.get("end", 0)
            times = range(start, end, 10000)
            if "summary" in path:
                return {"composition": [{"id": 1, "type": "Hunter", "specs": [{"spec": "Survival"}]}]}
            if "tables/casts" in path:
                return {"entries": [{"name": "Shot", "guid": 7, "total": len(times)}]}
            if "tables" in path:
                return {"entries": [{"name": "Shot", "guid": 7, "actor": args["sourceid"], "total": 100 * len(times)},
                                    {"name": "Wolf", "guid": 1, "total": 10 * len(times), "subentries": [
                                        {"name": "Bite", "guid": 7, "actor": 99, "total": 10 * len(times)}]}]}
            if "events" in path:
                kind = "cast" if "casts" in path else "damage"
                half = times[:len(times) // 2 + 1] if len(times) > 1 else times  # two pages
                events = [{"timestamp": t, "type": kind, "sourceID": who, "ability": {"name": "Shot", "guid": 7},
                           "amount": amount} for t in half
                          for who, amount in ((args["sourceid"], 100), (99, 10))[:1 if kind == "cast" else 2]]
                page = {"events": events, "nextPageTimestamp": half[-1] + 10000 if half[-1] + 10000 < end else None}
                return trim(page) if trim else page
            if path == "classes":
                return [{"id": 3, "name": "Hunter", "specs": [{"id": 2, "name": "Survival"}]}]
            if "rankings" in path:
                return {"rankings": [{"name": n, "reportID": n, "fightID": 1, "total": 1}
                                     for n in ("50", "100", "200")]}
            name = path.rsplit("/", 1)[1]
            return {"fights": [{"id": 1, "start_time": 7000, "end_time": 7000 + int(name) * 1000}],
                    "friendlies": [{"id": 5, "name": name, "type": "Hunter", "fights": [{"id": 1}]}]}
        fight = {"id": 1, "boss": 9, "name": "Boss", "difficulty": 5, "kill": True, "start_time": 5000,
                 "end_time": 155000}
        player = {"id": 1, "name": "Zed", "type": "Hunter"}
        return c.build_comparison(mock.Mock(get=get), c.Link("mine", "1", 1, None), fight, player, timing=True), asked

    def test_any_part_without_more_requests(self):
        whole, asked = self.comparison()
        before = len(asked)
        part = whole.cut(60, 120)
        self.assertEqual(part.me.window, (60, 120))
        self.assertEqual([(e["name"], e["total"]) for e in part.me.output], [("Shot", 600), ("Wolf", 60)])
        self.assertEqual(part.me.casts[0]["total"], 6)
        self.assertEqual(part.me.rate, 11)
        # The 50-second fight never got there, and the 100-second one counts for the part it covers.
        self.assertEqual([(p.name, p.window, p.rate) for p in part.tops],
                         [("100", (60, 100), 11), ("200", (60, 120), 11)])
        self.assertEqual((part.fight, part.title), ("1:00-2:00 of Boss (Mythic)",
                                                    "Zed, Survival Hunter: 1:00-2:00 of Boss (Mythic)"))
        self.assertIn("Fight length        2:30", part.page())
        self.assertIn("Left out 1 top player whose", part.page())
        self.assertNotIn("Left out", part.page(part.tops[0]))
        self.assertEqual(len(asked), before)
        self.assertEqual(whole.me.rate, 11)  # the original is untouched
        self.assertEqual(whole.fight, "Boss (Mythic)")

    def test_whole_fight_is_the_original(self):
        whole, _ = self.comparison()
        self.assertIs(whole.cut(), whole)
        self.assertIs(whole.cut(0, 150), whole)

    def test_nobody_lasted_that_long_or_no_events(self):
        whole, _ = self.comparison()
        whole.tops.pop()
        with self.assertRaisesRegex(c.UserError, "lasted that long"):
            whole.cut(130, 150)
        whole.me.hits = {}
        self.assertFalse(whole.can_cut)
        with self.assertRaisesRegex(c.UserError, "older version"):
            whole.cut(10, 20)

    def test_parts_add_up_to_the_sites_total(self):
        # The site counted 300 although the events only add up to 200, and has no events for the other ability.
        p = c.Performance("x", 100, [{"name": "A", "guid": 1, "actor": 2, "total": 300, "overheal": 40},
                                     {"name": "B", "guid": 9, "actor": 2, "total": 100}], [],
                          hits={"1:2": [[10, 50, 0], [60, 150, 20]]})
        first, second = p.cut(0, 50), p.cut(50, 100)
        self.assertEqual([e["total"] for e in first.output], [75, 50])
        self.assertEqual([e["total"] for e in second.output], [225, 50])
        self.assertEqual([e["overheal"] for e in second.output], [40, 0])

    def test_reads_events_like_the_site_does(self):
        def event(kind, target, t=1500, **extra):
            return {"type": kind, "timestamp": t, "sourceID": 2, "targetID": target, "ability": {"guid": 1}, **extra}
        page = {"events": [event("heal", 5, amount=10, overheal=3), event("heal", 99, amount=1000),
                           event("absorbed", 5, amount=5), event("removebuff", 5, absorb=7),
                           event("damage", 5, 2500, amount=4, absorbed=2)]}
        self.assertEqual(c.read_hits(page, 500, {5}), {"1:2": [[1, 15, 10], [2, -6, 0]]})
        page = {"events": [event("damage", 99, amount=4, absorbed=2)]}
        self.assertEqual(c.read_hits(page, 500, None), {"1:2": [[1, 6, 0]]})

    def test_cooldowns_are_matched_before_cutting(self):
        def part(name, *uses):
            return c.Performance(name, 60, [entry("A", 1, 100)], [], timeline={"CD": list(uses), "Late": [200]},
                                 start=100, length=300)
        me, top = part("me", 5, 95, 155, 250), part("t", 5, 105, 150, 250)
        cds = c.compare_timing(["CD", "Late"], me, [top])
        self.assertEqual([cd.name for cd in cds], ["CD"])
        self.assertEqual([(u.mine, u.top, u.note) for u in cds[0].uses],
                         [(95, 105, "10s early"), (155, 150, "5s late")])
        self.assertEqual((cds[0].my_count, cds[0].top_count), (1, 2))


def timed(name, seconds, phases=(), **timeline):
    return c.Performance(name=name, seconds=seconds, output=[entry("A", 1, 100)], casts=[], timeline=timeline,
                         phases=list(phases))


class Timing(unittest.TestCase):
    def notes(self, me, tops):
        return [u.note for u in c.compare_cooldown("CD", me, tops).uses]

    def test_timeline_keeps_own_finished_casts_and_merges_repeats(self):
        def cast(t, source=1, kind="cast"):
            return {"type": kind, "sourceID": source, "timestamp": t, "ability": {"name": "CD"}}
        events = [cast(1000, kind="begincast"), cast(5000), cast(5900), cast(9000, source=2), cast(65000)]
        self.assertEqual(c.read_timeline(events, 1, 1000), {"CD": [4, 64]})

    def test_late_early_and_on_time(self):
        me = timed("me", 300, CD=[10, 120, 252])
        self.assertEqual(self.notes(me, [timed("t", 300, CD=[0, 125, 250])]), ["10s late", "5s early", "on time"])

    def test_extra_first_use_does_not_shift_later_ones(self):
        me = timed("me", 264, CD=[4, 125, 243])
        self.assertEqual(self.notes(me, [timed("t", 290, CD=[123, 247])]), ["extra use", "on time", "4s early"])

    def test_missed_use(self):
        cd = c.compare_cooldown("CD", timed("me", 300, CD=[0, 240]), [timed("t", 300, CD=[0, 120, 240])])
        self.assertEqual([u.note for u in cd.uses], ["on time", "missed", "on time"])
        self.assertEqual([u.missed for u in cd.uses], [False, True, False])

    def test_use_that_did_not_fit_the_fight_is_not_missed(self):
        self.assertEqual(self.notes(timed("me", 200, CD=[0, 120]), [timed("t", 300, CD=[0, 120, 240])])[-1],
                         "your fight had ended")
        self.assertEqual(self.notes(timed("me", 264, CD=[24]), [timed("t", 290, CD=[15, 262])])[-1],
                         "probably not ready again before your fight ended")

    def test_never_used(self):
        self.assertEqual(self.notes(timed("me", 300), [timed("t", 300, CD=[0, 120])]), ["missed", "missed"])

    def test_group_time_is_median_of_matching_uses(self):
        tops = [timed(str(i), 300, CD=t) for i, t in enumerate(([0, 120], [2, 124], [4, 128], [122]))]
        uses = c.compare_cooldown("CD", timed("me", 300, CD=[2, 123]), tops).uses
        self.assertEqual([(u.top, u.used_by) for u in uses], [(2, 3), (123, 4)])

    def test_finds_cooldowns(self):
        me = timed("me", 300, Filler=[1, 5, 9], Burst=[0, 120])
        top = timed("t", 300, Filler=[1, 5, 9], Burst=[0, 121], Blur=[50], Potion=[0])
        self.assertEqual(c.find_cooldowns(me, [top]), ["Burst", "Potion"])

    def test_single_uses_at_unrelated_times_are_not_cooldowns(self):
        tops = [timed("a", 300, Toy=[88], Potion=[0]), timed("b", 300, Toy=[150], Potion=[1])]
        self.assertEqual(c.find_cooldowns(timed("me", 300), tops), ["Potion"])

    def test_choices_of_only_half_the_top_players_are_left_out(self):
        tops = [timed("a", 300, Revival=[0, 200]), timed("b", 300, Restoral=[0, 200])]
        self.assertEqual(c.find_cooldowns(timed("me", 300), tops), [])

    def test_uses_are_listed_in_time_order(self):
        me = timed("me", 264, CD=[6, 123, 209, 252])
        uses = c.compare_cooldown("CD", me, [timed("t", 260, CD=[62, 151, 215])]).uses
        shown = [u.mine if u.mine is not None else u.top for u in uses]
        self.assertEqual(shown, sorted(shown))

    def test_phase(self):
        p = timed("t", 300, phases=[(1, 0), (2, 100)])
        self.assertEqual((c.phase_at(p, 99), c.phase_at(p, 100)), (1, 2))

    def test_picks_named_cooldowns(self):
        me = timed("me", 300, Burst=[0])
        self.assertEqual(c.pick_cooldowns("burst", me, [me]), ["Burst"])
        with self.assertRaises(c.UserError):
            c.pick_cooldowns("Nope", me, [me])


if __name__ == "__main__":
    unittest.main()

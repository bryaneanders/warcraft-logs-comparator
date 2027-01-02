import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import compare as c
import export
import history
import gui
from search import search

LINK = "https://www.warcraftlogs.com/reports/1M9D4mbcGXKTYFZB?fight=2&source=7"


def player(pid, name, *fights):
    return {"id": pid, "name": name, "type": "Hunter", "icon": "Hunter-Survival", "fights": [{"id": f} for f in fights]}


REPORT = {
    "fights": [{"id": 1, "boss": 0, "start_time": 0, "end_time": 1}]
    + [{"id": i, "boss": 9, "name": f"Boss {i}", "difficulty": 5, "kill": i == 2, "start_time": 0, "end_time": 60000}
       for i in (2, 3)],
    "friendlies": [player(7, "Zed", 2, 3), player(8, "Amy", 2), {**player(9, "Cat", 2), "type": "Pet"}],
}


def performance(name, total, rank=None):
    return c.Performance(name, 60, [{"name": "Shot", "guid": 1, "total": total}],
                         [{"name": n, "guid": i, "total": total // 10000} for i, n in ((1, "Shot"), (2, "Sprint"))],
                         rank=rank,
                         url=f"https://www.warcraftlogs.com/reports/{name}")


class Gui(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("no display")
        self.root.withdraw()
        key = mock.patch.object(c, "load_key", return_value="k")
        self.load_key = key.start()
        self.addCleanup(key.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        zoom = mock.patch.object(gui, "ZOOM_FILE", Path(folder.name) / "zoom.txt")
        zoom.start()
        self.addCleanup(zoom.stop)
        layout = mock.patch.object(gui, "LAYOUT_FILE", Path(folder.name) / "layout.json")
        layout.start()
        self.addCleanup(layout.stop)
        past = mock.patch.object(history, "FOLDER", Path(folder.name) / "history")
        past.start()
        self.addCleanup(past.stop)
        self.addCleanup(self.root.destroy)
        self.app = gui.App(self.root)

    def wait(self):
        end = time.time() + 5
        while self.app.busy and time.time() < end:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.app.busy)

    def load(self, url=LINK):
        self.app.url.set(url)
        with mock.patch.object(c, "connect", return_value=mock.Mock(remaining="700")), \
                mock.patch.object(c, "load_report", return_value=REPORT):
            self.app.load()
            self.wait()

    def status(self):
        return str(self.app.status.cget("text"))

    def test_link_selects_fight_and_player(self):
        self.load()
        self.assertEqual(self.app.fight_box.get(), "2: Boss 2 Mythic (kill, 1:00)")
        self.assertEqual(self.app.player_box.get(), "Zed (Hunter, Survival)")
        self.assertEqual(len(self.app.players), 2)
        self.assertFalse(self.app.compare_button.instate(["disabled"]))

    def test_switching_fight_keeps_player_only_if_present(self):
        self.load()
        self.app.fight_box.current(1)
        self.app.show_players()
        self.assertEqual(self.app.player_box.get(), "Zed (Hunter, Survival)")
        self.app.fight_box.current(0)
        self.app.show_players(source=8)
        self.app.fight_box.current(1)
        self.app.show_players()
        self.assertEqual(self.app.player_box.get(), "")
        self.assertTrue(self.app.compare_button.instate(["disabled"]))

    def test_editing_the_link_needs_a_reload(self):
        self.load()
        self.app.url.set(LINK + "0")
        self.assertTrue(self.app.compare_button.instate(["disabled"]))

    def type_times(self, start, end):
        self.app.start_time.set(start)
        self.app.end_time.set(end)
        self.app.change_times()

    def timed_comparison(self, name="Zed", fight=2):
        people = [performance(name, 60000), performance("Amy", 90000, 1), performance("Bob", 90000, 2)]
        for p in people:
            p.hits, p.presses = {"1:None": [[5, 100, 0], [40, 300, 0]]}, {"1": [5, 40]}
        people[2].seconds = 30
        return c.Comparison(people[0], people[1:], 0, "dps", "T", False, [], "Survival", "Hunter", "Boss",
                            f"code-{fight}-{name}-dps")

    def test_time_range(self):
        app = self.app
        self.assertTrue(app.time_boxes[0].instate(["disabled"]))
        app.api = mock.Mock(remaining="5")
        app.finished(self.timed_comparison())
        app.refresh()
        self.assertTrue(app.time_boxes[0].instate(["!disabled"]))
        self.assertEqual((app.start_time.get(), app.end_time.get()), ("0:00", "1:00"))
        app.pages.selection_set("0")
        self.type_times("0:30", "0:50")
        self.assertEqual(self.status(), "Showing 0:30 to 0:50.")
        self.assertEqual(app.result.me.output[0]["total"], 45000)
        self.assertEqual([p.name for p in app.result.tops], ["Amy"])
        for start, end, problem in (("x", "1:00", "isn't a time"), ("0:30", "0:20", "after the start"),
                                    ("2:00", "", "before the end")):
            self.type_times(start, end)
            self.assertIn(problem, self.status())
            self.assertEqual(app.result.me.window, (30, 50))
        self.type_times("0:00", "1:00")
        self.assertIs(app.result, app.whole)
        self.assertEqual(len(app.pages.get_children()), 3)
        self.assertEqual(len(app.saved), 1)

    def test_time_range_stays_for_the_same_fight(self):
        app = self.app
        app.show(self.timed_comparison())
        self.type_times("0:30", "0:50")
        app.show(self.timed_comparison("Amy"))
        self.assertEqual((app.result.me.window, app.start_time.get()), ((30, 50), "0:30"))
        app.show(self.timed_comparison(fight=3))
        self.assertEqual((app.result.me.window, app.start_time.get()), (None, "0:00"))

    def test_time_range_keeps_the_open_player(self):
        app = self.app
        app.show(self.timed_comparison())
        app.pages.selection_set("1")
        self.type_times("0:00", "0:20")
        self.assertEqual(app.selected_top().name, "Bob")
        self.type_times("0:30", "0:50")  # Bob's fight was over by then
        self.assertEqual([p.name for p in app.result.tops], ["Amy"])
        self.assertIsNone(app.selected_top())

    def test_report_on_a_part_of_the_fight(self):
        def part(name, uses):
            return c.Performance(name, 30, [{"name": "Shot", "guid": 1, "total": 9000}], [], rank=1, start=100,
                                 length=300, timeline={"Burst": uses}, phases=[(1, 0), (2, 110), (3, 250)])
        me, tops = part("Zed", [95, 120]), [part("Amy", [105, 122])]
        result = c.Comparison(me, tops, 0, "dps", "T", True, ["Burst"], "Survival", "Hunter",
                              "1:40-2:10 of Boss")
        self.app.show(result)
        canvas = self.app.sheet.canvas
        words = [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]
        self.assertIn("P1", words)
        self.assertIn("P2", words)
        self.assertNotIn("P3", words)
        self.assertIn("2:00", words)
        self.assertNotIn("0:30", words)

    def test_id_alone_loads_the_last_boss_fight(self):
        self.load("1M9D4mbcGXKTYFZB")
        self.assertIn("Report loaded", self.status())
        self.assertEqual(self.app.fight_box.current(), len(self.app.fights) - 1)
        self.assertEqual(self.app.player_box.get(), "")

    def test_focus_after_loading_is_the_first_open_choice(self):
        app = self.app
        for link, expected in ((LINK.split("?")[0], "fight"), (LINK.replace("fight=2", "fight=99"), "fight"),
                               (LINK.replace("&source=7", ""), "player"), (LINK, "compare")):
            with mock.patch.object(app.fight_box, "focus") as fight, \
                    mock.patch.object(app.player_box, "focus") as player, \
                    mock.patch.object(app.compare_button, "focus") as compare:
                self.load(link)
            called = [n for n, m in (("fight", fight), ("player", player), ("compare", compare)) if m.called]
            self.assertEqual(called, [expected], link)

    def test_bad_link_shows_error_and_recovers(self):
        self.load("https://example.com")
        self.assertIn("isn't a Warcraft Logs report link", self.status())
        self.load()
        self.assertIn("Report loaded", self.status())

    def compare(self, result):
        with mock.patch.object(c, "build_comparison", return_value=result):
            self.app.compare()
            self.wait()
        self.root.update()

    def result(self, **more):
        tops = [performance("Ann", 120000, 1), performance("Bob", 90000, 4)]
        return c.Comparison(performance("Zed", 60000), tops, 0, "dps", "Title", bool(more), [], "Survival", "Hunter",
                            "Boss", "code-2-7-dps")

    def timed_result(self, *names):
        result = self.result(timing=True)
        for p in [result.me, *result.tops]:
            p.timeline = {n: [1, 50] for n in names}
        result.cooldowns = [names[0]]
        return result

    def drawn(self):
        canvas = self.app.sheet.canvas
        return [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]

    def test_compare_lists_a_page_per_player(self):
        if sys.platform == "darwin":
            # Show the window as in real use: on the Mac build machines the list's selection event never
            # reached a hidden one.
            self.root.deiconify()
            self.root.update()
        self.load()
        self.compare(self.result())
        self.compare(self.result())  # a second run replaces the first one's pages
        pages = [self.app.pages.item(p, "text") for p in self.app.pages.get_children()]
        self.assertEqual(pages, ["All 2 (median)", "1. Ann", "4. Bob"])
        self.assertIn("700 requests left", self.status())
        self.assertIn("Compared with the median of 2 top players", self.drawn())
        self.app.pages.selection_set("1")
        self.root.update()
        self.assertIn("Compared with Bob, ranked 4", self.drawn())

    def past(self):
        return [(self.app.past.item(i, "text"), self.app.past.item(i, "values")[0])
                for i in self.app.past.get_children()]

    def open_past(self, row):
        self.app.past.selection_set(self.app.past.get_children()[row])
        self.app.open_saved()  # hidden windows on a Mac don't send the selection event
        self.root.update()

    def test_sidebar_moves_and_is_remembered(self):
        app = self.app
        order = lambda: [str(p) for p in app.panes.panes()]
        self.assertEqual(order(), [str(app.side), str(app.sheet)])
        app.move_button.invoke()
        self.assertEqual(order(), [str(app.sheet), str(app.side)])
        self.assertEqual(app.saved_layout()["side"], "right")
        app.move_button.invoke()
        self.assertEqual(order(), [str(app.side), str(app.sheet)])

    def test_dividers_are_left_alone_when_the_size_is_the_same(self):
        app = self.app
        app.place_dividers()
        app.place_soon()
        self.assertIsNone(app.placing)
        app.placed = (1, 2)
        app.place_soon()
        self.assertIsNotNone(app.placing)

    def test_damaged_layout_is_ignored(self):
        for text in ("", "[]", '{"side": "up", "width": 300, "split": 0.5}', '{"side": "left", "width": "x"}'):
            gui.LAYOUT_FILE.write_text(text)
            self.assertEqual(self.app.saved_layout(), gui.LAYOUT)

    def test_headings_explain_themselves_inside_the_window(self):
        sheet = self.app.sheet
        sheet.show(lambda s: s.table([gui.Column("A", 100), gui.Column("B", 90, note="A long explanation " * 4)], []))
        canvas = sheet.canvas
        shown = []
        with mock.patch.object(canvas, "tag_bind", side_effect=lambda item, event, call: shown.append((event, call))):
            sheet.redraw()
        for x, y in ((5, 5), (canvas.winfo_width() - 5, 300)):
            dict(shown)["<Enter>"](mock.Mock(x=x, y=y))
            self.assertIn("A long explanation " * 4, self.drawn())
            if canvas.winfo_width() > 500:
                x0, y0, x1, _ = canvas.bbox("tip")
                self.assertTrue(x0 >= 0 and y0 >= 0 and x1 <= canvas.winfo_width())
        dict(shown)["<Leave>"](None)
        self.assertEqual(canvas.find_withtag("tip"), ())

    def test_history_keeps_fights_and_players_and_opens_them(self):
        self.load()
        for name, fight, key in (("Zed", "Boss 2", "a"), ("Zed", "Boss 3", "b"), ("Amy", "Boss 2", "c")):
            result = self.result()
            result.me, result.fight, result.key = performance(name, 60000), fight, key
            self.compare(result)
            time.sleep(0.01)
        self.assertEqual(self.past(), [("Amy", "Boss 2"), ("Zed", "Boss 3"), ("Zed", "Boss 2")])
        with mock.patch.object(c, "build_comparison") as build:
            self.open_past(1)
        build.assert_not_called()
        self.assertIn("Zed", self.drawn())
        self.assertIn("Survival Hunter on Boss 3", self.drawn())
        self.assertIn("Zed on Boss 3, compared 20", self.status())

    def test_history_updates_a_repeated_comparison(self):
        self.load()
        for _ in range(2):
            self.compare(self.result())
        self.assertEqual(len(self.past()), 1)

    def test_history_remove(self):
        self.load()
        self.compare(self.result())
        self.app.remove_saved()
        self.assertEqual(self.past(), [])
        self.assertEqual(history.entries(), [])
        self.assertIn("Zed", self.drawn())  # the open page stays
        self.assertTrue(self.app.remove_button.instate(["disabled"]))

    def test_history_problem_does_not_lose_the_comparison(self):
        self.load()
        with mock.patch.object(history, "save", side_effect=PermissionError(13, "Permission denied")):
            self.compare(self.result())
        self.assertIn("Zed", self.drawn())
        self.assertIn("couldn't be added to the history (Permission denied)", self.status())

    def test_picked_cooldowns_are_used_kept_and_undone(self):
        self.load()
        self.assertTrue(self.app.cooldown_button.instate(["disabled"]))
        self.compare(self.timed_result("Burst", "Nova"))
        self.app.use_cooldowns(["Nova"])
        self.assertEqual(self.app.result.cooldowns, ["Nova"])
        self.assertTrue(any(t.startswith("Nova: you used it") for t in self.drawn()))
        self.assertFalse(any(t.startswith("Burst: you used it") for t in self.drawn()))
        self.compare(self.timed_result("Burst", "Nova"))
        self.assertEqual(self.app.result.cooldowns, ["Nova"])
        self.app.use_cooldowns(None)
        self.assertEqual(self.app.result.cooldowns, ["Burst"])

    def test_picked_cooldowns_reset_for_a_spec_without_them(self):
        self.load()
        self.compare(self.timed_result("Burst", "Nova"))
        self.app.use_cooldowns(["Nova"])
        self.compare(self.timed_result("Smite"))
        self.assertEqual(self.app.result.cooldowns, ["Smite"])
        self.assertIsNone(self.app.chosen)
        self.assertIn("automatic choice is back", self.status())

    def test_picker_keeps_ticks_while_searching(self):
        picked = []
        picker = gui.CooldownPicker(self.root, self.timed_result("Burst", "Nova"), picked.append)
        picker.search.set("nov")
        self.assertEqual(len(picker.list.get_children()), 1)
        picker.toggle(picker.list.get_children()[0])
        picker.search.set("")
        picker.accept()
        self.assertEqual(picked, [["Burst", "Nova"]])

    def test_picker_needs_at_least_one(self):
        picker = gui.CooldownPicker(self.root, self.timed_result("Burst"), lambda names: None)
        picker.toggle(picker.list.get_children()[0])
        self.assertTrue(picker.apply.instate(["disabled"]))

    def type_in(self, box, text):
        """Type into a search box the way its key handler sees it."""
        box.text.set(text)
        box.typed(mock.Mock(keysym=text[-1]))

    def test_player_search_picks_best_match(self):
        self.load(LINK.replace("&source=7", ""))
        self.assertEqual(self.app.player_box.get(), "")
        self.type_in(self.app.player_box, "amy")
        self.assertTrue(self.app.player_box.is_open)
        self.app.player_box.enter(None)
        self.assertEqual(self.app.player_box.get(), "Amy (Hunter, Survival)")
        self.assertFalse(self.app.compare_button.instate(["disabled"]))

    def test_enter_without_a_match_changes_nothing(self):
        self.load()
        self.type_in(self.app.player_box, "qqq")
        with mock.patch.object(c, "build_comparison") as build:
            self.app.player_box.enter(None)
        build.assert_not_called()
        self.app.player_box.escape(None)
        self.assertEqual(self.app.player_box.text.get(), "Zed (Hunter, Survival)")

    def test_enter_in_the_form_compares(self):
        self.load()
        with mock.patch.object(c, "build_comparison", return_value=self.result()) as build:
            self.app.player_box.enter(None)
            self.wait()
        build.assert_called_once()

    def test_enter_presses_buttons(self):
        for style in ("TButton", "TCheckbutton"):
            self.assertTrue(self.root.bind_class(style, "<Return>"))

    def test_find_narrows_the_page(self):
        self.load()
        self.compare(self.result())
        self.assertIn("Shot", self.drawn())
        self.assertIn("Other casts per minute", self.drawn())
        self.app.find.set("sprint")
        self.assertIn("Sprint", self.drawn())
        self.assertNotIn("Shot", self.drawn())
        self.app.find.set("zzz")
        self.assertIn("No ability matches “zzz”", self.drawn())
        self.app.find.set("sho")
        self.assertIn("Shot", self.drawn())

    def test_picker_by_keyboard(self):
        picked = []
        picker = gui.CooldownPicker(self.root, self.timed_result("Burst", "Nova"), picked.append)
        picker.search.set("nova")
        picker.enter()  # tick the match
        self.assertEqual(picked, [])
        picker.enter()  # nothing highlighted: compare
        self.assertEqual(picked, [["Burst", "Nova"]])

    def test_first_load_asks_for_a_key_then_carries_on(self):
        self.load_key.return_value = None
        self.app.url.set(LINK)
        self.app.load()
        dialog = self.app.key_dialog
        with mock.patch.object(c, "save_key") as save, mock.patch.object(c, "load_report", return_value=REPORT):
            dialog.key.set("My client")
            dialog.save()
            save.assert_not_called()
            dialog.key.set(" " + "a1" * 16 + " ")
            dialog.save()
            save.assert_called_once_with("a1" * 16)
            self.wait()
        self.assertFalse(dialog.winfo_exists())
        self.assertIn("Report loaded", self.status())

    def test_page_scales_with_the_display(self):
        sheet = self.app.sheet
        sheet.show(lambda s: s.table([gui.Column("A", 100)], [["x"]]))
        normal = sheet.canvas.bbox("all")
        sheet.zoom(2)
        self.assertAlmostEqual(sheet.canvas.bbox("all")[3] / normal[3], 2, delta=0.1)

    def test_zoom_steps_stop_at_the_ends_and_are_remembered(self):
        self.app.zoom_by(1)
        self.assertEqual((self.app.zoom, self.app.zoom_button.cget("text")), (1.1, "110%"))
        self.assertEqual(self.app.saved_zoom(), 1.1)
        for _ in range(20):
            self.app.zoom_by(1)
        self.assertEqual(self.app.zoom, gui.ZOOMS[-1])
        for _ in range(20):
            self.app.zoom_by(-1)
        self.assertEqual(self.app.zoom, gui.ZOOMS[0])
        gui.ZOOM_FILE.write_text("nonsense")
        self.assertEqual(self.app.saved_zoom(), 1)

    def test_zoom_sizes_the_controls_as_far_as_they_fit(self):
        app, text = self.app, gui.font.nametofont("TkDefaultFont", self.root)
        needed = app.form.winfo_reqwidth
        window = mock.patch.object(self.root, "winfo_width", return_value=round(1600 * app.display)).start()
        self.addCleanup(mock.patch.stopall)
        app.fit_controls()
        self.root.update_idletasks()
        self.assertEqual((app.controls, text.cget("size")), (app.display, -round(13 * app.display)))
        before = needed(), app.pages.column("#0", "width")
        app.set_zoom(0.5)
        self.assertLess(needed(), before[0] * 0.7)
        app.url.set("text")
        self.root.update_idletasks()
        self.assertLessEqual(app.url_box.bbox(0)[1] + app.url_box.bbox(0)[3], app.url_box.winfo_reqheight())
        app.set_zoom(3)
        self.assertGreater(app.controls, app.display)
        self.assertGreater(app.sheet.scale, app.controls)  # the report scrolls, so it can go further
        for width in (1600, 1300, 1000, 700):
            window.return_value = round(width * app.display)
            app.fit_controls()
            self.assertTrue(needed() <= window.return_value or app.controls == app.display)
        window.return_value = round(1600 * app.display)
        app.set_zoom(1)
        self.assertEqual((needed(), app.pages.column("#0", "width")), before)

    def test_copies_the_open_page(self):
        self.load()
        self.compare(self.result())
        with mock.patch.object(self.root, "clipboard_clear"), mock.patch.object(self.root, "clipboard_append") as add:
            self.app.copy()
        self.assertIn("Top 2 median", add.call_args[0][0])

    def test_rejects_bad_player_count(self):
        self.load()
        self.app.top.set("0")
        self.app.compare()
        self.assertIn("1 to 50", self.status())
        self.assertFalse(self.app.busy)

    def test_unexpected_failure_leaves_the_window_usable(self):
        self.load()
        with mock.patch.object(c, "build_comparison", side_effect=KeyError("x")):
            self.app.compare()
            self.wait()
        self.assertIn("KeyError", self.status())
        self.assertFalse(self.app.compare_button.instate(["disabled"]))

    def query(self, saved, **export_result):
        self.load()
        with mock.patch.object(export, "find_duckdb", return_value="duckdb"), \
                mock.patch.object(export, "is_saved", return_value=saved), \
                mock.patch.object(export, "FOLDER", history.FOLDER / "exports"), \
                mock.patch.object(export, "export", **export_result) as download, \
                mock.patch.object(export, "open_duckdb") as opened:
            self.app.query_button.invoke()
            self.wait()
        return download, opened

    def test_query_button_only_where_it_was_tried(self):
        for shown in (True, False):
            window = tk.Toplevel(self.root)
            with mock.patch.object(gui, "CAN_QUERY", shown):
                app = gui.App(window)
            self.assertEqual(app.query_button.winfo_manager(), "pack" if shown else "")
            window.destroy()

    def test_query_downloads_the_fight_then_opens_duckdb(self):
        self.assertTrue(self.app.query_button.instate(["disabled"]))
        download, opened = self.query(saved=False)
        self.assertEqual(download.call_args.args[4], "2")
        self.assertEqual(opened.call_args.args[2]["id"], 2)
        self.assertIn("open with fight 2", self.status())

    def test_query_reuses_a_saved_fight(self):
        download, opened = self.query(saved=True)
        download.assert_not_called()
        opened.assert_called_once()

    def test_query_without_duckdb_explains_how_to_get_it(self):
        self.load()
        missing = c.UserError("DuckDB wasn't found.")
        with mock.patch.object(export, "find_duckdb", side_effect=missing), \
                mock.patch.object(export, "export") as download:
            self.app.query_button.invoke()
            dialog = self.app.duckdb_dialog
            self.app.query_button.invoke()
            self.assertIs(self.app.duckdb_dialog, dialog)  # not a second one
            dialog.again_button.invoke()
            self.assertEqual(str(dialog.note["text"]), "DuckDB wasn't found.")
        download.assert_not_called()
        self.assertFalse(self.app.busy)

        with mock.patch.object(export, "find_duckdb", return_value="duckdb"):
            self.app.busy = True
            dialog.again_button.invoke()
            self.assertIn("current download", str(dialog.note["text"]))
            self.app.busy = False
            with mock.patch.object(self.app, "query") as query:
                dialog.again_button.invoke()
        query.assert_called_once()
        self.assertFalse(dialog.winfo_exists())

    def test_query_shows_problems(self):
        _, opened = self.query(saved=False, side_effect=c.UserError("limit used up"))
        opened.assert_not_called()
        self.assertEqual(self.status(), "limit used up")


class Search(unittest.TestCase):
    names = ["Survival of the Fittest", "Aimed Shot", "Nek'zali", "Shot", "Élan", "운마에", "Johnnwick (Hunter)"]

    def found(self, text):
        return [self.names[i] for i in search(text, self.names)]

    def test_words_in_any_order(self):
        self.assertEqual(self.found("shot aim"), ["Aimed Shot"])

    def test_ignores_punctuation_accents_and_case(self):
        self.assertEqual(self.found("NEKZALI"), ["Nek'zali"])
        self.assertEqual(self.found("elan"), ["Élan"])

    def test_best_match_first(self):
        self.assertEqual(self.found("shot"), ["Shot", "Aimed Shot"])

    def test_korean_names(self):
        self.assertEqual(self.found("운마"), ["운마에"])

    def test_missing_letter_still_finds_it(self):
        self.assertEqual(self.found("johnwick"), ["Johnnwick (Hunter)"])

    def test_empty_and_hopeless(self):
        self.assertEqual(len(self.found("  ")), len(self.names))
        self.assertEqual(self.found("xyzzy"), [])


if __name__ == "__main__":
    unittest.main()

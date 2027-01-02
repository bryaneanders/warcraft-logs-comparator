#!/usr/bin/env python3
"""Window for comparing a Warcraft Logs player with the top players of their spec."""

import contextlib
import json
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from functools import partial
from statistics import median
from tkinter import font, ttk

import compare as c
import export
import history
from search import SearchBox, search
from sheet import (AHEAD, AHEAD_TEXT, BEHIND_TEXT, LINE, MUTED, STRIPE, SURFACE, TEXT, WINDOW, Cell, Column, Sheet,
                   display_scale, pick_family)

ZOOMS = (0.5, 0.67, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3)
ZOOM_FILE = c.user_folder("config") / "zoom.txt"
LAYOUT_FILE = c.user_folder("config") / "layout.json"
# The sidebar: its side of the window, its width at normal size and the share of its height the player list gets.
LAYOUT = {"side": "left", "width": 304, "split": 0.5}
CAN_QUERY = sys.platform == "linux"  # opening a terminal hasn't been tried on Windows or a Mac yet
METRICS = {"Automatic": None, "Damage (DPS)": "dps", "Healing (HPS)": "hps"}
# The game's class colours, with the darkest ones lightened to stay readable on a dark background.
CLASS_COLORS = {
    "Death Knight": "#e8566b", "Demon Hunter": "#c774e8", "Druid": "#ff7c0a", "Evoker": "#4db39a",
    "Hunter": "#aad372", "Mage": "#3fc7eb", "Monk": "#00ff98", "Paladin": "#f48cba", "Priest": "#ffffff",
    "Rogue": "#fff468", "Shaman": "#4a9df5", "Warlock": "#9c9df2", "Warrior": "#c69b6d",
}


def fight_label(f):
    difficulty = c.DIFFICULTIES.get(f.get("difficulty"), "")
    length = c.clock((f["end_time"] - f["start_time"]) / 1000)
    return f"{f['id']}: {f.get('name', '?')} {difficulty} ({'kill' if f.get('kill') else 'wipe'}, {length})"


def player_label(p):
    return f"{p['name']} ({(p.get('icon') or p['type']).replace('-', ', ')})"


def signed(value, text):
    return Cell(text, BEHIND_TEXT if value < 0 else AHEAD_TEXT if value > 0 else TEXT)


def resize(root, scale):
    """Set the size of everything around the report: text, buttons, spacing and column widths."""
    def px(size):
        return max(1, round(size * scale))

    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        font.nametofont(name, root).configure(size=-px(13))
    style = ttk.Style(root)
    for box in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(box, padding=px(6))
    style.configure("TCombobox", arrowsize=px(14))
    style.configure("TSpinbox", arrowsize=px(10))
    style.configure("TButton", padding=(px(14), px(7)))
    style.configure("TCheckbutton", indicatorsize=px(10), indicatormargin=px(6))
    for bar in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(bar, arrowsize=px(14))
    style.configure("Treeview", rowheight=px(28))
    style.configure("Treeview.Heading", padding=px(6))
    resize_spacing(root, scale)


def resize_spacing(widget, scale):
    """Scale the spacing, wrapping and column widths of a widget and all inside it, open dialogs included."""
    if not hasattr(widget, "normal_sizes"):  # the sizes it was made with, before any scaling
        widget.normal_sizes = list(sizes(widget))
    for change, name, amounts in widget.normal_sizes:
        change(**{name: tuple(round(a * scale) for a in amounts)})
    if isinstance(widget, ttk.Entry):  # also dropdowns and number boxes, which don't notice a font changing size
        widget.configure(font=str(widget.cget("font")))
    for child in list(widget.children.values()):
        resize_spacing(child, scale)


def sizes(widget):
    """Each size set on a widget, as the method that changes it, the option and its values in pixels."""
    def numbers(value):
        # Tk answers with a number, text or a tuple, depending on the option.
        return [int(str(n)) for n in (value if isinstance(value, tuple) else str(value).split())]

    manager = widget.winfo_manager()
    if manager in ("pack", "grid"):
        info = widget.pack_info() if manager == "pack" else widget.grid_info()
        for name in ("padx", "pady"):
            if any(numbers(info[name])):
                yield (widget.pack_configure if manager == "pack" else widget.grid_configure), name, numbers(info[name])
    options = widget.keys()
    for name in ("padding", "wraplength") + (("padx", "pady") if isinstance(widget, tk.Toplevel) else ()):
        if name in options and any(numbers(widget.cget(name))):
            yield widget.configure, name, numbers(widget.cget(name))
    if isinstance(widget, ttk.Treeview):
        for column in ("#0", *widget.cget("columns")):
            yield partial(widget.column, column), "width", [widget.column(column, "width")]


def apply_theme(root, family):
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        font.nametofont(name, root).configure(family=family)
    root.configure(bg=WINDOW)
    root.option_add("*TCombobox*Listbox.background", SURFACE)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", AHEAD)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=WINDOW, foreground=TEXT, fieldbackground=SURFACE, bordercolor=LINE,
                    lightcolor=LINE, darkcolor=LINE, troughcolor=WINDOW, insertcolor=TEXT, arrowcolor=TEXT,
                    selectbackground=AHEAD, selectforeground="#ffffff", focuscolor=AHEAD_TEXT)
    style.configure("Muted.TLabel", foreground=MUTED)
    for box in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(box, lightcolor=SURFACE, darkcolor=SURFACE)
        style.map(box, bordercolor=[("focus", AHEAD_TEXT)], foreground=[("disabled", MUTED)],
                  fieldbackground=[("disabled", WINDOW), ("readonly", SURFACE)],
                  background=[("disabled", WINDOW), ("readonly", SURFACE)],
                  lightcolor=[("focus", AHEAD_TEXT)], darkcolor=[("focus", AHEAD_TEXT)])
    style.configure("TButton", background=STRIPE, relief="raised", bordercolor=WINDOW,
                    lightcolor=STRIPE, darkcolor=STRIPE, focuscolor=STRIPE)
    # Buttons normally react to Space only. The focused one gets a bright edge, so it's clear what Enter will press.
    for key in ("<Return>", "<KP_Enter>"):
        root.bind_class("TButton", key, lambda e: e.widget.invoke())
        root.bind_class("TCheckbutton", key, lambda e: e.widget.invoke())
    style.map("TButton", bordercolor=[("focus", TEXT)],
              lightcolor=[("focus", TEXT), ("disabled", WINDOW)], darkcolor=[("focus", TEXT), ("disabled", WINDOW)],
              background=[("disabled", WINDOW), ("active", LINE)], foreground=[("disabled", "#6d7588")])
    style.configure("Main.TButton", background="#2a6fc4", foreground="#ffffff", lightcolor="#2a6fc4",
                    darkcolor="#2a6fc4", focuscolor="#2a6fc4")
    style.map("Main.TButton", background=[("disabled", WINDOW), ("active", AHEAD)],
              foreground=[("disabled", "#6d7588")])
    style.configure("TCheckbutton", indicatorbackground=SURFACE, indicatorforeground="#ffffff")
    style.map("TCheckbutton", background=[("active", WINDOW)],
              indicatorbackground=[("selected", "#2a6fc4"), ("!selected", SURFACE)])
    for bar in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(bar, background=LINE, troughcolor=SURFACE, bordercolor=SURFACE,
                        lightcolor=LINE, darkcolor=LINE, arrowcolor=MUTED)
        style.map(bar, background=[("disabled", SURFACE), ("active", MUTED)],
                  lightcolor=[("disabled", SURFACE)], darkcolor=[("disabled", SURFACE)],
                  arrowcolor=[("disabled", SURFACE)])
    style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=TEXT,
                    borderwidth=0)
    style.map("Treeview", background=[("selected", "#2a4a75")], foreground=[("selected", "#ffffff")])
    style.configure("Treeview.Heading", background=WINDOW, foreground=MUTED, relief="flat")
    style.map("Treeview.Heading", background=[("active", WINDOW)])


def draw_report(sheet, result, top=None, find=""):
    """Draw the summary, or the page for one top player. find leaves only the abilities matching a search."""
    me, tops = result.me, [top] if top else result.tops
    solo = tops[0] if len(tops) == 1 else None
    unit = result.metric.upper()
    them = "Them" if solo else "Top"
    color = CLASS_COLORS.get(result.cls, AHEAD_TEXT)
    compared = c.compare(me, tops)
    rate = median(p.rate for p in tops)
    gaps, unused, casts = c.notable_rows(compared, rate)[0], c.unused_rows(compared), c.other_casts(compared, me)
    timing = c.compare_timing(result.cooldowns, me, tops) if result.timing else []
    if find:
        names = sorted({r.name for r in gaps + unused + casts + timing})
        found = {names[i] for i in search(find, names)}
        gaps, unused, casts, timing = ([r for r in rows if r.name in found] for rows in (gaps, unused, casts, timing))

    sheet.title(me.name, color)
    sheet.paragraph(f"{result.spec} {result.cls} on {result.fight}", TEXT)
    if solo:
        sheet.paragraph(f"Compared with {solo.name}" + (f", ranked {solo.rank}" if solo.rank else ""))
        if solo.url:
            sheet.link("Open their log", lambda: webbrowser.open(solo.url))
    else:
        sheet.paragraph(f"Compared with the median of {len(tops)} top players")
    for note in c.log_notes(tops, 0 if top else result.skipped, unit, 0 if top else result.left_out):
        sheet.paragraph(note)
    sheet.y += 10

    gap = me.rate - rate
    overview = [[unit, c.short(me.rate), c.short(rate), signed(gap, f"{me.rate / rate - 1:+.1%}")]]
    if result.metric == "hps":
        mine, theirs = c.overhealing(me), median(c.overhealing(p) for p in tops)
        overview.append(["Overhealing", f"{mine:.0%}", f"{theirs:.0%}", f"{(mine - theirs) * 100:+.0f} points"])
    length = median(p.fight_seconds for p in tops)
    level = median(p.item_level for p in tops)
    overview.append(["Fight length", c.clock(me.fight_seconds), c.clock(length), f"{me.fight_seconds - length:+.0f}s"])
    overview.append(["Item level", f"{me.item_level:g}", f"{level:g}", f"{me.item_level - level:+g}"])
    overview += [[name, f"{mine:g}", f"{theirs:g}", f"{mine - theirs:+g}"]
                 for name, mine, theirs in c.shared_stats(me, tops)]
    sheet.table([Column("", 0, "w"), Column("You", 110), Column(them if solo else "Top median", 120),
                 Column("Difference", 120)], overview, max_width=560)

    if find and not (gaps or unused or casts or timing):
        sheet.heading(f"No ability matches “{find}”", "Press Esc in the search box to see everything again.")
        return
    sheet.heading(f"{unit} gap by ability", "Furthest behind first. Each gap is split into how often the ability was "
                  "cast and how much each cast did. Passives, procs and pets have no casts to split by.")
    rows = []
    for r in gaps:
        split = c.split_gap(r.my_rate, r.my_cpm, r.top_rate, r.top_cpm)
        why = [c.short(split[0], True), c.short(split[1], True)] if split else ["", ""]
        per_minute = f"{r.my_cpm:.1f} vs {r.top_cpm:.1f}" if r.my_cpm or r.top_cpm else ""
        rows.append([r.name, signed(r.gap, c.short(r.gap, True)),
                     (r.gap, f"{r.name}: {c.short(r.gap, True)} {unit}\n{c.explain(r, len(tops))}"),
                     c.short(r.my_rate), c.short(r.top_rate), per_minute, *why])
    theirs = "their" if solo else "the top players'"
    columns = [
        Column("Ability", 0, "w"),
        Column("Gap", 70, note=f"Your {unit} from this ability minus {theirs}.\nMinus means you are behind."),
        Column("", 120, "w", bar=True), Column("You", 68), Column(them, 68),
        Column("Casts/min", 112, note="Casts each minute: yours, then theirs."),
        Column("From casts", 92, note="The part of the gap from casting it more or less often.\n"
                                      "Minus: you cast it less. Look for downtime or delayed uses."),
        Column("From each cast", 118, note="The part of the gap from each cast doing more or less.\n"
                                           "Minus: your casts did less. Gear, buffs, timing and\n"
                                           "the number of targets all affect this.")]
    if sheet.width < 860:  # a narrow window keeps the split in the bar's tooltip only
        columns, rows = columns[:-2], [row[:-2] for row in rows]
    sheet.table(columns, rows)
    if not solo:
        sheet.paragraph("Each ability has its own median, so the gaps don't add up exactly to the overall gap.")

    if unused:
        sheet.heading("Used by some top players, not by you")
        sheet.table([Column("Ability", 0, "w"), Column("Players", 110), Column(f"{unit} for them", 120)],
                    [[r.name, f"{r.used_by} of {len(tops)}", c.short(r.users_rate)] for r in unused], max_width=560)

    if timing or (result.timing and not find):
        draw_timing(sheet, me, tops, timing, them, color)

    if casts:
        sheet.heading("Other casts per minute", f"Cooldowns, movement and utility that do no {unit} themselves.")
        sheet.table([Column("Ability", 0, "w"), Column("You", 90), Column(them, 90)],
                    [[r.name, f"{r.my_cpm:.1f}", f"{r.top_cpm:.1f}"] for r in casts], max_width=560)

    build = [] if find else c.build_lines(me, tops)
    if build:
        sheet.heading("Talents and trinkets")
        for line in build:
            sheet.paragraph(" ".join(line.split()), TEXT)


def draw_timing(sheet, me, tops, cooldowns, them, color):
    solo = len(tops) == 1
    sheet.heading("Cooldown timing", "Lines join your use to the matching one. A slanted line means you were early or "
                  "late, and a red cross is a use you missed.")
    if not cooldowns:
        sheet.paragraph("None of the compared cooldowns were used in this part of the fight." if me.window else
                        "No major cooldowns are shared by most top players. Use the Cooldowns button to pick some.")
        return
    sheet.timeline(me, them, median(p.fight_seconds for p in tops), c.phase_starts(me, tops), cooldowns, color)
    sheet.y += 12

    def at(seconds, phase):
        return "" if seconds is None else c.clock(seconds) + (f"  P{phase}" if phase else "")

    rows = []
    for cd in cooldowns:
        rows.append(f"{cd.name}: you used it {cd.my_count}×, {'they' if solo else 'top'} {cd.top_count:g}×")
        for u in cd.uses:
            note = u.note if cd.used else "you never used it"
            bad = cd.used and (u.missed or "late" in note)
            row = [at(u.mine, c.phase_at(me, u.mine) if u.mine is not None else None), at(u.top, u.top_phase),
                   Cell(note[0].upper() + note[1:], BEHIND_TEXT if bad else TEXT)]
            rows.append(row if solo else row + [f"{u.used_by} of {len(tops)}" if u.top is not None else ""])
    columns = [Column("You", 110), Column(them, 110), Column("Result", 0, "w")]
    sheet.table(columns if solo else columns + [Column("Top players", 120)], rows, max_width=720)
    if any(not cd.used for cd in cooldowns):
        sheet.paragraph("If you never used something, it may be a talent, race or item you don't have.")


class KeyDialog(tk.Toplevel):
    """Ask for the person's own Warcraft Logs key and pass it to done."""

    PAGE = "https://www.warcraftlogs.com/profile"

    def __init__(self, parent, done, scale):
        super().__init__(parent, bg=WINDOW, padx=20, pady=20)
        self.done = done
        self.title("Warcraft Logs API key")
        self.resizable(False, False)
        self.transient(parent)
        wrap = 440
        ttk.Label(self, wraplength=wrap, text=(
            "This app reads logs with your own free Warcraft Logs key.\n\n"
            "1.  Open your Warcraft Logs profile settings and sign in.\n"
            "2.  Under Web API, enter any client name and copy the v1 client key.\n"
            "3.  Paste it here.")).pack(anchor="w")
        ttk.Button(self, text="Open Warcraft Logs settings", command=lambda: webbrowser.open(self.PAGE)).pack(
            anchor="w", pady=(14, 16))
        ttk.Label(self, text="v1 client key").pack(anchor="w")
        self.key = tk.StringVar()
        box = ttk.Entry(self, textvariable=self.key, show="•", width=50)
        box.pack(fill="x", pady=(6, 8))
        self.note = ttk.Label(self, wraplength=wrap, style="Muted.TLabel",
                              text="It's saved on this computer only and sent only to Warcraft Logs.")
        self.note.pack(anchor="w")
        buttons = ttk.Frame(self)
        buttons.pack(fill="x", pady=(18, 0))
        ttk.Button(buttons, text="Save key", style="Main.TButton", command=self.save).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=8)
        box.bind("<Return>", lambda e: self.save())
        box.bind("<KP_Enter>", lambda e: self.save())
        self.bind("<Escape>", lambda e: self.destroy())
        resize_spacing(self, scale)
        box.focus()

    def save(self):
        key = self.key.get().strip()
        # v1 keys are letters and digits only, so anything else is a name, a link or a v2 client ID.
        if not (key.isascii() and key.isalnum() and len(key) >= 20):
            self.note.configure(text="That doesn't look like a v1 client key, which is a long run of letters and "
                                     "digits with no spaces or dashes.", foreground=BEHIND_TEXT)
            return
        try:
            self.done(key)
        except c.UserError as e:
            self.note.configure(text=str(e), foreground=BEHIND_TEXT)
            return
        self.destroy()


class DuckDBDialog(tk.Toplevel):
    """Explain how to install DuckDB. Try again calls done, which raises UserError if it's still missing."""

    def __init__(self, parent, done, scale):
        super().__init__(parent, bg=WINDOW, padx=20, pady=20)
        self.done = done
        self.title("DuckDB isn't installed")
        self.resizable(False, False)
        self.transient(parent)
        wrap = 440
        ttk.Label(self, wraplength=wrap, text=(
            "Querying a fight needs DuckDB, a free program that isn't part of this app.")).pack(anchor="w")
        if sys.platform != "win32":
            ttk.Label(self, wraplength=wrap, text="To install it, run this in a terminal:").pack(
                anchor="w", pady=(14, 0))
            row = ttk.Frame(self)
            row.pack(fill="x", pady=(6, 0))
            self.copy_button = ttk.Button(row, text="Copy", command=self.copy)
            self.copy_button.pack(side="right", padx=(8, 0))
            command = ttk.Entry(row, width=40)
            command.insert(0, export.INSTALL_COMMAND)
            command.configure(state="readonly")
            command.pack(side="left", fill="x", expand=True)
        ttk.Button(self, text="Open DuckDB's install page", command=lambda: webbrowser.open(export.INSTALL_PAGE)).pack(
            anchor="w", pady=(14, 16))
        self.note = ttk.Label(self, wraplength=wrap, style="Muted.TLabel",
                              text="Then choose Try again. There's no need to restart this app.")
        self.note.pack(anchor="w")
        buttons = ttk.Frame(self)
        buttons.pack(fill="x", pady=(18, 0))
        self.again_button = ttk.Button(buttons, text="Try again", style="Main.TButton", command=self.again)
        self.again_button.pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=8)
        self.bind("<Escape>", lambda e: self.destroy())
        resize_spacing(self, scale)
        self.again_button.focus()

    def copy(self):
        self.clipboard_clear()
        self.clipboard_append(export.INSTALL_COMMAND)
        self.copy_button.configure(text="Copied")

    def again(self):
        try:
            self.done()
        except c.UserError as e:
            self.note.configure(text=str(e), foreground=BEHIND_TEXT)
            return
        self.destroy()


class CooldownPicker(tk.Toplevel):
    """Pick the abilities to compare. Calls done with a list of names, or None for the automatic choice."""

    def __init__(self, parent, result, done, scale=1):
        super().__init__(parent, bg=WINDOW, padx=16, pady=16)
        self.done = done
        self.title("Cooldowns to compare")
        self.geometry(f"{round(520 * scale)}x{round(560 * scale)}")
        self.minsize(round(420 * scale), round(360 * scale))
        self.transient(parent)
        players = [result.me, *result.tops]
        self.names = sorted({n for p in players for n in p.timeline}, key=str.casefold)
        self.counts = {n: (len(result.me.timeline.get(n, [])),
                           median(len(p.timeline.get(n, [])) for p in result.tops)) for n in self.names}
        self.chosen = set(result.cooldowns)

        self.search = tk.StringVar()
        ttk.Label(self, text="Find an ability").pack(anchor="w")
        ttk.Label(self, text="Enter ticks the highlighted ability. With nothing highlighted, it compares your choice.",
                  style="Muted.TLabel", wraplength=480).pack(side="bottom", anchor="w", pady=(10, 0))
        box = ttk.Entry(self, textvariable=self.search)
        box.pack(fill="x", pady=(4, 10))
        self.box = box
        buttons = ttk.Frame(self)
        buttons.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Use automatic choice", command=lambda: self.finish(None)).pack(side="left")
        self.apply = ttk.Button(buttons, style="Main.TButton", command=self.accept)
        self.apply.pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=8)

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True)
        self.list = ttk.Treeview(frame, columns=("name", "you", "top"), show="headings", selectmode="browse")
        for column, text, width, anchor in (("name", "Ability", 280, "w"), ("you", "Your uses", 90, "e"),
                                            ("top", "Top uses", 90, "e")):
            self.list.heading(column, text=text, anchor=anchor)
            self.list.column(column, width=width, anchor=anchor, stretch=column == "name")
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.list.pack(side="left", fill="both", expand=True)
        self.list.bind("<ButtonRelease-1>", lambda e: self.toggle(self.list.identify_row(e.y)))
        self.list.bind("<space>", lambda e: self.toggle(self.list.focus()))
        for key in ("<Return>", "<KP_Enter>"):
            box.bind(key, self.enter)
            self.list.bind(key, self.enter)
            self.bind(f"<Control-{key[1:]}", lambda e: self.accept())
        box.bind("<Down>", lambda e: self.move(1))
        box.bind("<Up>", lambda e: self.move(-1))
        self.search.trace_add("write", lambda *a: self.fill())
        self.bind("<Escape>", lambda e: self.destroy())
        self.fill()
        resize_spacing(self, scale)
        box.focus()

    def fill(self):
        self.list.delete(*self.list.get_children())
        for i in search(self.search.get(), self.names):
            self.list.insert("", "end", iid=str(i))
            self.update_row(str(i))
        if self.search.get().strip():
            self.move(0)  # highlight the best match, ready for Enter
        self.update_button()

    def move(self, by):
        rows = self.list.get_children()
        if rows:
            row = self.list.selection()
            at = rows.index(row[0]) + by if row else 0
            row = rows[max(0, min(at, len(rows) - 1))]
            self.list.selection_set(row)
            self.list.focus(row)
            self.list.see(row)
        return "break"

    def enter(self, event=None):
        row = self.list.selection()
        if row:
            self.toggle(row[0])
            self.search.set("")  # ready for the next search, or for Enter to compare
            self.list.selection_set(())
            self.list.see(row[0])
            self.box.focus()
        elif not self.search.get().strip():
            self.accept()
        return "break"

    def update_row(self, row):
        name = self.names[int(row)]
        mine, top = self.counts[name]
        self.list.item(row, values=(f"{'☑' if name in self.chosen else '☐'}  {name}", mine, f"{top:g}"))

    def update_button(self):
        self.apply.configure(text=f"Compare {len(self.chosen)} cooldown{'' if len(self.chosen) == 1 else 's'}")
        self.apply.state(["!disabled" if self.chosen else "disabled"])

    def toggle(self, row):
        if row:
            self.chosen ^= {self.names[int(row)]}
            self.update_row(row)
            self.update_button()

    def accept(self):
        if self.chosen:
            self.finish([n for n in self.names if n in self.chosen])

    def finish(self, names):
        self.destroy()
        self.done(names)


class App:
    def __init__(self, root):
        self.root = root
        self.results = queue.Queue()
        self.link = self.report = self.api = self.whole = self.result = self.picker = self.key_dialog = None
        self.duckdb_dialog = None
        self.open_file = None  # the history entry on show
        self.loaded_url = ""
        self.fights, self.players = [], []
        self.chosen = None  # cooldown names picked by hand
        self.busy = False

        root.title("Warcraft Log Comparator")
        scale = display_scale(root)
        self.start_width = min(round(1280 * scale), root.winfo_screenwidth() - 40)
        root.geometry(f"{self.start_width}x"
                      f"{min(round(860 * scale), root.winfo_screenheight() - 100)}")
        root.minsize(round(900 * scale), round(520 * scale))
        family = pick_family(root)
        apply_theme(root, family)
        self.display, self.controls, self.zoom, self.refit = scale, 0, 1, None

        form = ttk.Frame(root, padding=(16, 16, 16, 12))
        form.pack(fill="x")
        self.form = form
        form.columnconfigure(1, weight=3)
        form.columnconfigure(3, weight=2)

        self.url = tk.StringVar()
        ttk.Label(form, text="Report").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.url_box = ttk.Entry(form, textvariable=self.url)
        self.url_box.grid(row=0, column=1, columnspan=3, sticky="ew")
        self.url_box.bind("<Return>", lambda e: self.load())
        self.url_box.bind("<KP_Enter>", lambda e: self.load())
        self.url_box.bind("<Control-a>", self.select_all)
        self.url_box.bind("<<Paste>>", self.replace_selection)
        self.load_button = ttk.Button(form, text="Load report", command=self.load)
        self.load_button.grid(row=0, column=4, sticky="ew", padx=(10, 0))

        ttk.Label(form, text="Fight").grid(row=1, column=0, sticky="w", pady=10)
        colors = dict(bg=SURFACE, fg=TEXT, selectbackground="#2a4a75", selectforeground="#ffffff", relief="flat",
                      highlightthickness=1, highlightbackground=MUTED, highlightcolor=MUTED, borderwidth=0)
        self.fight_box = SearchBox(form, lambda: self.show_players(move_on=True), self.go, colors)
        self.fight_box.grid(row=1, column=1, sticky="ew")
        ttk.Label(form, text="Player").grid(row=1, column=2, sticky="w", padx=10)
        self.player_box = SearchBox(form, self.picked_player, self.go, colors)
        self.player_box.grid(row=1, column=3, sticky="ew")
        self.compare_button = ttk.Button(form, text="Compare", style="Main.TButton", command=self.compare)
        self.compare_button.grid(row=1, column=4, sticky="ew", padx=(10, 0))

        options = ttk.Frame(form)
        options.grid(row=2, column=0, columnspan=5, sticky="ew")
        ttk.Label(options, text="Top players").pack(side="left")
        self.top = tk.StringVar(value="10")
        top_box = ttk.Spinbox(options, from_=1, to=50, width=4, textvariable=self.top)
        top_box.pack(side="left", padx=(10, 16))
        ttk.Label(options, text="Measure").pack(side="left")
        self.metric = tk.StringVar(value="Automatic")
        metric_box = ttk.Combobox(options, textvariable=self.metric, values=list(METRICS), state="readonly", width=11)
        metric_box.pack(side="left", padx=(10, 16))
        self.start_time, self.end_time = tk.StringVar(), tk.StringVar()
        self.times = None  # the (start, end) on show, as typed
        self.time_boxes = []
        for text, time_text in (("From", self.start_time), ("to", self.end_time)):
            ttk.Label(options, text=text).pack(side="left")
            box = ttk.Entry(options, textvariable=time_text, width=6)
            box.pack(side="left", padx=(10, 10 if text == "From" else 16))
            box.bind("<Control-a>", self.select_all)
            for event in ("<Return>", "<KP_Enter>", "<FocusOut>"):
                box.bind(event, lambda e: self.change_times())
            self.time_boxes.append(box)
        for box in (top_box, metric_box):
            box.bind("<Return>", lambda e: self.go())
            box.bind("<KP_Enter>", lambda e: self.go())
        self.timing = tk.BooleanVar(value=True)
        ttk.Checkbutton(options, text="Cooldown timing", variable=self.timing).pack(side="left", padx=(0, 10))
        self.cooldown_button = ttk.Button(options, command=self.pick_cooldowns)
        self.cooldown_button.pack(side="left")

        # Packed before the report so it stays visible when the window is small.
        footer = ttk.Frame(root, padding=(16, 8))
        footer.pack(side="bottom", fill="x")
        self.key_button = ttk.Button(footer, text="API key", command=self.ask_key)
        self.key_button.pack(side="right", padx=(12, 0))
        self.copy_button = ttk.Button(footer, text="Copy as text", command=self.copy)
        self.copy_button.pack(side="right", padx=(12, 0))
        self.query_button = ttk.Button(footer, text="Query in DuckDB", command=self.query)
        if CAN_QUERY:
            self.query_button.pack(side="right", padx=(12, 0))
        zoom = ttk.Frame(footer)
        zoom.pack(side="right", padx=(12, 0))
        ttk.Button(zoom, text="−", width=2, command=lambda: self.zoom_by(-1)).pack(side="left")
        self.zoom_button = ttk.Button(zoom, width=5, command=lambda: self.set_zoom(1))
        self.zoom_button.pack(side="left", padx=2)
        ttk.Button(zoom, text="+", width=2, command=lambda: self.zoom_by(1)).pack(side="left")
        self.status = ttk.Label(footer, anchor="w", style="Muted.TLabel")
        self.status.pack(side="left", fill="x", expand=True)

        body = ttk.Frame(root, padding=(16, 0))
        body.pack(fill="both", expand=True)
        mac = sys.platform == "darwin"
        self.layout, self.dragging, self.placing, self.placed = self.saved_layout(), False, None, None
        divider = dict(bg=LINE, bd=0, sashrelief="flat", sashpad=0, opaqueresize=True)
        self.panes = tk.PanedWindow(body, orient="horizontal", **divider)
        self.panes.pack(fill="both", expand=True)
        self.side = side = ttk.Frame(self.panes)
        top = ttk.Frame(side)
        top.pack(fill="x")
        self.move_button = ttk.Button(top, command=self.move_sidebar)
        self.move_button.pack(side="right", padx=(6, 0))
        ttk.Label(top, text=f"Find an ability ({'⌘F' if mac else 'Ctrl+F'})").pack(side="left")
        self.find = tk.StringVar()
        self.find_box = ttk.Entry(side, textvariable=self.find)
        self.find_box.pack(fill="x", pady=(6, 12))
        self.find_box.bind("<Escape>", lambda e: self.find.set(""))
        self.find_box.bind("<Control-a>", self.select_all)
        self.find.trace_add("write", lambda *a: self.show_page())
        root.bind("<Command-f>" if mac else "<Control-f>", self.focus_find)
        self.lists = tk.PanedWindow(side, orient="vertical", **divider)
        self.lists.pack(fill="both", expand=True)
        self.pages = ttk.Treeview(self.lists, columns=("rate",), selectmode="browse", height=2)
        self.pages.heading("#0", text="Compare with", anchor="w")
        self.pages.column("#0", width=220, stretch=True)
        self.pages.column("rate", width=80, anchor="e", stretch=False)
        self.pages.bind("<<TreeviewSelect>>", lambda e: self.show_page())
        below = ttk.Frame(self.lists)
        past = ttk.Frame(below)
        past.pack(fill="x", pady=(0, 6))
        ttk.Label(past, text="History").pack(side="left")
        self.remove_button = ttk.Button(past, text="Remove", command=self.remove_saved)
        self.remove_button.pack(side="right")
        self.past = ttk.Treeview(below, columns=("fight", "rate"), selectmode="browse", height=2)
        for column, text, width, anchor in (("#0", "Player", 100, "w"), ("fight", "Fight", 130, "w"),
                                            ("rate", "DPS/HPS", 70, "e")):
            self.past.heading(column, text=text, anchor=anchor)
            self.past.column(column, width=width, anchor=anchor, stretch=column == "fight")
        self.past.pack(fill="both", expand=True)
        self.past.bind("<<TreeviewSelect>>", lambda e: self.open_saved())
        self.past.bind("<Delete>", lambda e: self.remove_saved())
        self.past.bind("<BackSpace>", lambda e: self.remove_saved())
        for part in (self.pages, below):
            self.lists.add(part, stretch="always")
        self.sheet = Sheet(self.panes, family, scale)
        self.arrange()
        for divided in (self.panes, self.lists):
            divided.bind("<Configure>", lambda e: self.place_soon())
            divided.bind("<Button-1>", lambda e: setattr(self, "dragging", True))
            divided.bind("<ButtonRelease-1>", lambda e: self.divider_moved())
            divided.bind("<Double-Button-1>", self.reset_divider)
        self.panes.bind("<Destroy>", lambda e: self.placing and root.after_cancel(self.placing))
        self.sheet.show(self.draw_empty)
        self.bind_zoom("Command" if mac else "Control")
        self.set_zoom(self.saved_zoom(), save=False)
        root.bind("<Configure>", self.window_resized)

        self.url.trace_add("write", lambda *a: self.refresh())
        self.say("")
        self.list_saved()
        self.refresh()
        self.url_box.focus()

    # ----------------------------------------------------------- form

    def draw_empty(self, sheet):
        sheet.title("Compare a log")
        sheet.paragraph("1.  Paste a Warcraft Logs report link, or just its ID, and press Enter.\n"
                        "2.  Type to find the fight and the player.\n"
                        "3.  Press Enter on Compare to see how they differ from the top players of their spec.", TEXT)

    def bind_zoom(self, modifier):
        for keys, action in ((("plus", "equal", "KP_Add"), lambda e: self.zoom_by(1)),
                             (("minus", "KP_Subtract"), lambda e: self.zoom_by(-1)),
                             (("Key-0", "KP_0"), lambda e: self.set_zoom(1))):
            for key in keys:
                self.root.bind(f"<{modifier}-{key}>", action)
        canvas = self.sheet.canvas
        canvas.bind(f"<{modifier}-MouseWheel>", lambda e: self.zoom_by(1 if e.delta > 0 else -1))
        canvas.bind(f"<{modifier}-Button-4>", lambda e: self.zoom_by(1))
        canvas.bind(f"<{modifier}-Button-5>", lambda e: self.zoom_by(-1))

    def saved_zoom(self):
        try:
            level = float(ZOOM_FILE.read_text("utf-8"))
        except (OSError, ValueError):
            return 1
        return level if level in ZOOMS else 1

    def zoom_by(self, steps):
        at = ZOOMS.index(self.zoom) + steps
        self.set_zoom(ZOOMS[max(0, min(at, len(ZOOMS) - 1))])
        return "break"

    def set_zoom(self, level, save=True):
        self.zoom = level
        self.zoom_button.configure(text=f"{level:.0%}")
        self.fit_controls()
        self.sheet.zoom(level)
        if save:
            with contextlib.suppress(OSError):  # only a preference, so carry on without it
                ZOOM_FILE.parent.mkdir(parents=True, exist_ok=True)
                ZOOM_FILE.write_text(str(level), "utf-8")

    def window_resized(self, event):
        if event.widget is self.root:
            if self.refit:
                self.root.after_cancel(self.refit)
            self.refit = self.root.after(80, self.fit_controls)

    def fit_controls(self):
        """Zoom everything around the report too, but no further than fits across the window."""
        if self.refit:
            self.root.after_cancel(self.refit)
            self.refit = None
        wanted = self.display * self.zoom
        if not self.controls:
            self.set_controls(self.display)
        self.root.update_idletasks()
        window = self.root.winfo_width() if self.root.winfo_width() > 1 else self.start_width
        least = min(wanted, self.display)  # never smaller than normal just to fit
        size = min(wanted, max(self.controls * window / self.form.winfo_reqwidth(), least))
        if size != self.controls:
            self.set_controls(size)
        # Text grows in whole pixels, so the estimate can come out slightly too wide.
        while self.form.winfo_reqwidth() > window and self.controls > least:
            self.set_controls(max(self.controls * 0.97, least))

    def set_controls(self, scale):
        self.controls = scale
        resize(self.root, scale)
        for divided in (self.panes, self.lists):
            divided.configure(sashwidth=max(5, round(6 * scale)))
        self.place_dividers()
        self.root.update_idletasks()
        for box in (self.fight_box, self.player_box):
            if box.is_open:
                box.open(box.last_text)  # put the open list back under its box

    def saved_layout(self):
        layout = dict(LAYOUT)
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            saved = json.loads(LAYOUT_FILE.read_text("utf-8"))
            if saved["side"] in ("left", "right") and 100 <= saved["width"] <= 2000 and 0 < saved["split"] < 1:
                layout = {name: saved[name] for name in LAYOUT}
        return layout

    def save_layout(self):
        with contextlib.suppress(OSError):  # only a preference, so carry on without it
            LAYOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
            LAYOUT_FILE.write_text(json.dumps(self.layout), "utf-8")

    def arrange(self):
        """Put the sidebar on its side of the report."""
        for part in self.panes.panes():
            self.panes.forget(part)
        left = self.layout["side"] == "left"
        for part in (self.side, self.sheet) if left else (self.sheet, self.side):
            self.panes.add(part, stretch="never" if part is self.side else "always")
        self.move_button.configure(text="Move →" if left else "← Move")
        self.place_dividers()

    def move_sidebar(self):
        self.layout["side"] = "right" if self.layout["side"] == "left" else "left"
        self.arrange()
        self.save_layout()

    def place_soon(self):
        """Once the window has settled, as Tk shares out the new space itself first."""
        # Macs also report changes when the size is the same. Answering those would go on forever.
        if not self.placing and self.placed != (self.panes.winfo_width(), self.lists.winfo_height()):
            self.placing = self.root.after(10, self.place_dividers)

    def place_dividers(self):
        """Apply the chosen sizes, leaving room for the report and for both lists."""
        if self.placing:
            self.root.after_cancel(self.placing)
            self.placing = None
        if self.dragging:
            return
        scale = self.controls or self.display
        room, height = self.placed = self.panes.winfo_width(), self.lists.winfo_height()
        if room > 1:
            least = min(round(150 * scale), room // 2)
            width = min(max(round(self.layout["width"] * scale), least), room // 2)
            gap = self.panes.cget("sashwidth")
            # The smallest sizes also stop the divider while it's being dragged.
            self.panes.paneconfigure(self.side, width=width, minsize=least)
            self.panes.paneconfigure(self.sheet, width=room - width - gap, minsize=room // 2 - gap)
        if height > 1:
            least = min(round(85 * scale), height // 2)
            self.lists.sash_place(0, 0, min(max(round(height * self.layout["split"]), least), height - least))

    def divider_moved(self):
        """Remember where the dividers were dropped."""
        self.dragging = False
        self.root.update_idletasks()
        self.layout["width"] = round(self.side.winfo_width() / self.controls)
        self.layout["split"] = round(min(max(self.lists.sash_coord(0)[1] / self.lists.winfo_height(), 0.15), 0.8), 3)
        self.place_dividers()
        self.save_layout()

    def reset_divider(self, event):
        self.dragging = False
        name = "width" if event.widget is self.panes else "split"
        self.layout[name] = LAYOUT[name]
        self.place_dividers()
        self.save_layout()
        return "break"

    def focus_find(self, event):
        self.find_box.focus()
        self.find_box.select_range(0, "end")
        return "break"

    def go(self):
        """Enter in the form: compare if everything is filled in, otherwise move to what is missing."""
        if self.busy:
            return
        if not self.compare_button.instate(["disabled"]):
            self.compare()
        elif self.report is None or self.url.get().strip() != self.loaded_url:
            self.load()
        else:
            self.player_box.focus()

    def move_on(self):
        """Put the focus on the next step, so Enter carries on."""
        if self.player_box.current() < 0:
            self.player_box.focus()
        else:
            self.compare_button.focus()

    def picked_player(self):
        self.refresh()
        self.move_on()
        self.say("Press Enter to compare.")

    def ask_key(self, then=None):
        if self.key_dialog and self.key_dialog.winfo_exists():
            self.key_dialog.lift()
            return

        def done(key):
            c.save_key(key)
            self.api = c.Api(key)
            self.say("API key saved.")
            if then:
                then()

        self.key_dialog = KeyDialog(self.root, done, self.controls)

    def select_all(self, event):
        event.widget.select_range(0, "end")
        return "break"

    def replace_selection(self, event):
        # Tk on Linux pastes next to selected text instead of over it.
        if event.widget.selection_present():
            event.widget.delete("sel.first", "sel.last")

    def say(self, text, error=False):
        self.status.configure(text=text, foreground=BEHIND_TEXT if error else MUTED)

    def refresh(self):
        """Enable only what can be used now."""
        loaded = self.report is not None and self.url.get().strip() == self.loaded_url
        self.load_button.state(["disabled" if self.busy or not self.url.get().strip() else "!disabled"])
        for box in (self.fight_box, self.player_box):
            box.set_enabled(loaded and not self.busy)
        ready = loaded and not self.busy and self.player_box.current() >= 0
        self.compare_button.state(["!disabled" if ready else "disabled"])
        self.query_button.state(["!disabled" if loaded and not self.busy else "disabled"])
        for box in self.time_boxes:
            box.state(["!disabled" if self.whole and self.whole.can_cut and not self.busy else "disabled"])
        can_pick = self.result and self.result.timing and not self.busy
        self.cooldown_button.state(["!disabled" if can_pick else "disabled"])
        self.cooldown_button.configure(
            text=f"Cooldowns: {len(self.chosen)} picked" if self.chosen else "Cooldowns: automatic")
        self.copy_button.state(["!disabled" if self.result else "disabled"])
        self.remove_button.state(["!disabled" if self.past.selection() else "disabled"])

    def show_players(self, source=None, move_on=False):
        fight = self.fights[self.fight_box.current()]
        current = self.player_box.current()
        if source is None and current >= 0:
            source = self.players[current]["id"]  # keep the same player when switching fights
        self.players = sorted(c.players_in(self.report, fight["id"]), key=lambda p: p["name"].casefold())
        self.player_box.set_values([player_label(p) for p in self.players])
        for i, p in enumerate(self.players):
            if p["id"] == source:
                self.player_box.current(i)
        self.refresh()
        if move_on:
            self.move_on()

    # ----------------------------------------------- background work

    def start(self, work, done):
        """Run work off the main thread so the window stays responsive, then pass its result to done."""
        self.busy = True
        if self.picker:
            self.picker.destroy()
        self.refresh()

        def worker():
            try:
                self.results.put(("done", work()))
            except c.UserError as e:
                self.results.put(("error", str(e)))
            except Exception as e:  # keep the window usable, whatever a log contains
                self.results.put(("error", f"Something unexpected went wrong ({type(e).__name__}: {e})."))

        threading.Thread(target=worker, daemon=True).start()
        self.poll(done)

    def poll(self, done):
        while True:
            try:
                kind, value = self.results.get_nowait()
            except queue.Empty:
                self.root.after(50, self.poll, done)
                return
            if kind == "progress":
                if value:
                    self.say(value)
                continue
            self.busy = False
            self.refresh()
            if kind == "error":
                self.say(value, error=True)
            else:
                done(value)
            self.refresh()
            return

    def load(self):
        url = self.url.get().strip()
        if self.busy or not url:
            return
        if not self.api and not c.load_key():
            self.ask_key(self.load)
            return
        self.say("Loading report...")

        def work():
            link = c.parse_url(url)
            api = self.api or c.connect()
            return url, link, api, c.load_report(api, link)

        self.start(work, self.loaded)

    def loaded(self, result):
        self.loaded_url, self.link, self.api, self.report = result
        self.fights = [f for f in self.report["fights"] if f.get("boss")]
        self.players = []
        self.player_box.set_values([])
        self.fight_box.set_values([fight_label(f) for f in self.fights])
        if not self.fights:
            self.report = None
            self.say("This report has no boss fights.", error=True)
            return
        wanted = next((i for i, f in enumerate(self.fights) if str(f["id"]) == self.link.fight), len(self.fights) - 1)
        self.fight_box.current(wanted)
        self.show_players(self.link.source)
        if self.link.fight != "last" and self.link.fight != str(self.fights[wanted]["id"]):
            self.fight_box.focus()  # the link didn't say which fight, so the last one is only a guess
            self.say("Report loaded. Pick the fight, or press Enter to use the last one.")
            return
        self.move_on()
        self.say("Report loaded. " + ("Press Enter to compare." if self.player_box.current() >= 0 else
                                      "Type to find a player by name, class or spec."))

    def compare(self):
        top = self.top.get().strip()
        if not top.isdecimal() or not 1 <= int(top) <= 50:
            self.say("Top players must be a number from 1 to 50.", error=True)
            return
        api, link = self.api, self.link
        fight, player = self.fights[self.fight_box.current()], self.players[self.player_box.current()]
        metric, timing = METRICS[self.metric.get()], self.timing.get()
        self.say(f"Loading {player['name']}...")
        self.start(lambda: c.build_comparison(api, link, fight, player, int(top), metric, timing=timing,
                                              log=lambda text: self.results.put(("progress", text))), self.finished)

    def query(self):
        """Open a terminal with DuckDB on the chosen fight's events, downloading them the first time."""
        try:
            program = export.find_duckdb()
        except c.UserError:
            self.ask_duckdb()
            return
        api, link, report, fight = self.api, self.link, self.report, self.fights[self.fight_box.current()]
        folder = export.FOLDER / link.code.replace(":", "_")
        self.say("Opening DuckDB...")

        def work():
            export.mark_opened(folder, fight)
            export.tidy(export.FOLDER)
            if not export.is_saved(folder, fight):
                export.export(api, link, program, folder, str(fight["id"]), report=report, say=lambda text: None,
                              log=lambda text: self.results.put(("progress", text)))
            export.open_duckdb(program, folder, fight)

        self.start(work, lambda done: self.say(f"DuckDB is open with fight {fight['id']}."))

    def ask_duckdb(self):
        if self.duckdb_dialog and self.duckdb_dialog.winfo_exists():
            self.duckdb_dialog.lift()
            return

        def done():
            export.find_duckdb()
            if self.busy:
                raise c.UserError("DuckDB is installed. Try again when the current download has finished.")
            self.query()

        self.duckdb_dialog = DuckDBDialog(self.root, done, self.controls)

    # --------------------------------------------------------- report

    def finished(self, result):
        try:
            self.open_file, problem = history.save(result), ""
        except OSError as e:
            self.open_file, problem = None, f" It couldn't be added to the history ({e.strerror})."
        reset = self.show(result)
        self.list_saved()
        left = f" {self.api.remaining} requests left." if self.api.remaining is not None else ""
        count = len(result.tops)
        self.say(f"Compared {result.me.name} with {count} top player{'' if count == 1 else 's'}.{left}{reset}{problem}")

    def list_saved(self):
        """Fill the history list, with the one on show selected."""
        self.saved = {str(e.file): e for e in history.entries()}
        self.past.delete(*self.past.get_children())
        for file, e in self.saved.items():
            self.past.insert("", "end", iid=file, text=e.player, values=(e.fight, c.short(e.rate)))
        if str(self.open_file) in self.saved:
            self.past.selection_set(str(self.open_file))
            self.past.focus(str(self.open_file))
            self.past.see(str(self.open_file))

    def open_saved(self):
        self.refresh()
        file = next(iter(self.past.selection()), None)
        if not file or file == str(self.open_file):
            return
        entry = self.saved[file]
        try:
            result = history.load(entry.file)
        except c.UserError as e:
            self.say(str(e), error=True)
            return
        if self.picker:
            self.picker.destroy()  # it belongs to the comparison that was open
        self.open_file = entry.file
        reset = self.show(result)
        self.refresh()
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.saved))
        self.say(f"{entry.player} on {entry.fight}, compared {when}.{reset}")

    def remove_saved(self):
        """Take the selected comparison out of the history. Its page stays open until another is chosen."""
        file = next(iter(self.past.selection()), None)
        if not file:
            return
        entry = self.saved[file]
        try:
            history.delete(entry.file)
        except c.UserError as e:
            self.say(str(e), error=True)
            return
        if file == str(self.open_file):
            self.open_file = None
        self.list_saved()
        self.refresh()
        self.say(f"Removed {entry.player} on {entry.fight} from the history.")

    def show(self, result):
        """Put a comparison on the page. Returns what to tell the user if their picked cooldowns were dropped."""
        # A chosen part of the fight stays for other players in the same fight.
        if not self.whole or self.whole.key.rsplit("-", 2)[0] != result.key.rsplit("-", 2)[0]:
            self.times = None
        self.whole = result  # the entire fight, from which self.result shows a part
        self.automatic = list(result.cooldowns)
        reset = False
        if result.timing and self.chosen:
            # Keep picked cooldowns between fights, but not for a spec that has none of them.
            known = {n for p in [result.me, *result.tops] for n in p.timeline}
            kept = [n for n in self.chosen if n in known]
            if kept:
                result.cooldowns = kept
            self.chosen = kept or None
            reset = not kept
        try:
            self.result = result.cut(*map(c.parse_time, self.times or ()))
        except c.UserError:
            self.result = self.times = None
        if not self.times:
            self.result, self.times = result, (c.clock(0), c.clock(result.me.seconds))
        self.start_time.set(self.times[0])
        self.end_time.set(self.times[1])
        self.list_pages()
        if self.root.focus_get() in (self.compare_button, self.root, None):
            self.pages.focus_set()  # the arrow keys now switch between players
            self.pages.focus("all")
        return " Nobody used the cooldowns you picked, so the automatic choice is back." if reset else ""

    def change_times(self):
        """Show the part of the fight typed in the time boxes. Everything needed is already loaded."""
        times = self.start_time.get().strip(), self.end_time.get().strip()
        if not self.whole or self.busy or times == self.times:
            return
        try:
            result = self.whole.cut(*map(c.parse_time, times))
        except c.UserError as e:
            self.say(str(e), error=True)
            return
        top = self.selected_top()
        self.result, self.times = result, times
        self.list_pages(top)
        part = result.me.window
        self.say(f"Showing {c.clock(part[0])} to {c.clock(part[1])}." if part else "Showing the whole fight.")

    def list_pages(self, chosen=None):
        """List everyone to compare with, and open the page for everyone or for the chosen top player."""
        result = self.result
        self.pages.delete(*self.pages.get_children())
        self.pages.heading("rate", text=result.metric.upper(), anchor="e")
        everyone = f"All {len(result.tops)} (median)" if len(result.tops) > 1 else result.tops[0].name
        self.pages.insert("", "end", iid="all", text=everyone, values=(c.short(median(p.rate for p in result.tops)),))
        if len(result.tops) > 1:
            for i, top in enumerate(result.tops):
                self.pages.insert("", "end", iid=str(i), text=f"{top.rank}. {top.name}", values=(c.short(top.rate),))
        found = [str(i) for i, p in enumerate(result.tops) if chosen and (p.rank, p.name) == (chosen.rank, chosen.name)]
        self.pages.selection_set(found[0] if found and len(result.tops) > 1 else "all")
        self.show_page()

    def selected_top(self):
        picked = self.pages.selection()
        return self.result.tops[int(picked[0])] if picked and picked[0] != "all" else None

    def show_page(self, keep_place=False):
        if self.result and self.pages.selection():
            result, top, find = self.result, self.selected_top(), self.find.get().strip()
            self.sheet.show(lambda sheet: draw_report(sheet, result, top, find), keep_place)

    def pick_cooldowns(self):
        if self.picker and self.picker.winfo_exists():
            self.picker.lift()
            return
        self.picker = CooldownPicker(self.root, self.result, self.use_cooldowns, self.controls)

    def use_cooldowns(self, names):
        """Everyone's casts are already loaded, so changing the choice needs no new requests."""
        self.chosen = names
        self.whole.cooldowns = self.result.cooldowns = names or list(self.automatic)
        self.show_page(keep_place=True)
        self.refresh()

    def copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.result.page(self.selected_top(), limit=1000))
        self.say("Copied this page as text.")


def check():
    """Used by the build to prove that a packaged app starts: draw the window and load the certificates."""
    root = tk.Tk()
    App(root)
    root.update()
    root.destroy()
    return 0 if c.secure_context().cert_store_stats()["x509_ca"] else 1


def main():
    if sys.platform == "win32":
        # Draw sharply on scaled displays instead of letting Windows stretch the window.
        import ctypes
        with contextlib.suppress(AttributeError, OSError):
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
    c.move_old_files()
    if "--check" in sys.argv:
        try:
            code = check()
        except Exception:
            code = 1  # a windowed app would otherwise stop on an error box nobody can close
        sys.exit(code)
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

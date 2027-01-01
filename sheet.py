"""A scrolling page of headings, tables and cooldown timelines, drawn on a Tk canvas."""

import math
import tkinter as tk
from dataclasses import dataclass
from tkinter import font, ttk

import compare as c

WINDOW, SURFACE, STRIPE, LINE = "#1a1e27", "#232833", "#282e3a", "#3b4252"
TEXT, MUTED = "#e8eaf0", "#a3abbd"
BEHIND, AHEAD = "#e66767", "#3987e5"  # bars and marks; checked for colour-blind readers on SURFACE
BEHIND_TEXT, AHEAD_TEXT = "#f08c8c", "#7db4f5"  # the same hues, light enough for small text
# Sizes here are in pixels at normal display scaling. Everything is enlarged together on scaled displays.
FAMILIES = ("Ubuntu", "Segoe UI", "Helvetica Neue", "Noto Sans", "DejaVu Sans")
MARGIN, ROW = 24, 26


def pick_family(root):
    installed = set(font.families(root))
    return next((f for f in FAMILIES if f in installed), "TkDefaultFont")


def display_scale(root):
    """1 for a normal display, 1.5 for one set to 150%, and so on. macOS does this itself."""
    if root.tk.call("tk", "windowingsystem") == "aqua":
        return 1
    return max(1, round(root.winfo_fpixels("1i") / 96, 2))


@dataclass
class Column:
    title: str
    width: int = 0  # 0 takes whatever space is left
    align: str = "e"
    bar: bool = False  # draw the value as a bar left or right of zero
    note: str = ""  # explains the column when pointing at its heading


@dataclass
class Cell:
    text: str
    color: str = TEXT


class Sheet(ttk.Frame):
    def __init__(self, parent, family, scale=1):
        super().__init__(parent)
        self.display = self.scale = scale  # scale is the display's scaling times the zoom
        self.canvas = tk.Canvas(self, bg=SURFACE, highlightthickness=0, takefocus=True)
        down = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.across = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=down.set, xscrollcommand=self.across.set)
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        down.grid(row=0, column=1, sticky="ns")
        self.fonts = {
            "title": font.Font(self, family=family, weight="bold"),
            "heading": font.Font(self, family=family, weight="bold"),
            "strong": font.Font(self, family=family, weight="bold"),
            "body": font.Font(self, family=family),
            "small": font.Font(self, family=family),
        }
        self.content = lambda sheet: None
        self.pending = None
        self.y = MARGIN
        self.canvas.bind("<Configure>", lambda e: self.redraw_soon())
        self.canvas.bind("<Button-1>", lambda e: self.canvas.focus_set())
        for key, amount, unit in (("Up", -2, "units"), ("Down", 2, "units"), ("Prior", -1, "pages"),
                                  ("Next", 1, "pages")):
            self.canvas.bind(f"<{key}>", lambda e, a=amount, u=unit: self.scroll(a, u))
        self.canvas.bind("<Home>", lambda e: self.canvas.yview_moveto(0))
        self.canvas.bind("<End>", lambda e: self.canvas.yview_moveto(1))
        self.canvas.bind("<MouseWheel>", lambda e: self.scroll(-3 if e.delta > 0 else 3, "units"))
        self.canvas.bind("<Button-4>", lambda e: self.scroll(-3, "units"))
        self.canvas.bind("<Button-5>", lambda e: self.scroll(3, "units"))
        for key, amount in (("Left", -1), ("Right", 1), ("Shift-Button-4", -1), ("Shift-Button-5", 1)):
            self.canvas.bind(f"<{key}>", lambda e, a=amount: self.scroll_across(a))
        self.canvas.bind("<Shift-MouseWheel>", lambda e: self.scroll_across(-1 if e.delta > 0 else 1))
        self.zoom(1)

    def scroll(self, amount, unit):
        if self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(amount, unit)

    def scroll_across(self, amount):
        if self.canvas.xview() != (0.0, 1.0):
            self.canvas.xview_scroll(amount, "units")

    def zoom(self, level):
        """Enlarge or shrink the page, keeping roughly the same part in view."""
        place = self.canvas.yview()[0]
        self.scale = self.display * level
        for name, size in (("title", 24), ("heading", 17), ("strong", 13), ("body", 13), ("small", 12)):
            self.fonts[name].configure(size=-round(size * self.scale))
        self.canvas.configure(yscrollincrement=round(ROW * self.scale), xscrollincrement=round(ROW * self.scale))
        self.redraw()
        self.canvas.yview_moveto(place)

    # ------------------------------------------------------- drawing

    def show(self, content, keep_place=False):
        """Draw a page. content is called with this sheet, and again whenever the width changes."""
        self.content = content
        self.redraw()
        if not keep_place:
            self.canvas.yview_moveto(0)

    def redraw_soon(self):
        if self.pending:
            self.after_cancel(self.pending)
        self.pending = self.after(40, self.redraw)

    def redraw(self):
        if self.pending:
            self.after_cancel(self.pending)
            self.pending = None
        self.canvas.delete("all")
        self.canvas.configure(cursor="")
        self.y = MARGIN
        self.content(self)
        # Everything above was placed as if at normal scaling; the fonts are already the right size.
        self.canvas.scale("all", 0, 0, self.scale, self.scale)
        self.canvas.configure(scrollregion=(0, 0, self.width * self.scale,
                                            max((self.y + MARGIN) * self.scale, self.canvas.winfo_height())))
        if self.width * self.scale > self.canvas.winfo_width() + 1:
            self.across.grid(row=1, column=0, sticky="ew")
        else:
            self.across.grid_remove()
            self.canvas.xview_moveto(0)

    @property
    def width(self):
        # Zooming in scrolls sideways rather than dropping the columns that fit before.
        window = self.canvas.winfo_width()
        return max(window / self.scale, min(window / self.display, 860), 560)

    def write(self, x, y, text, color=TEXT, style="body", anchor="w"):
        return self.canvas.create_text(x, y, text=text, fill=color, font=self.fonts[style], anchor=anchor)

    def fit(self, text, width, style="body"):
        width *= self.scale
        measure = self.fonts[style].measure
        if measure(text) <= width:
            return text
        while text and measure(text + "…") > width:
            text = text[:-1]
        return text.rstrip() + "…"

    def size(self, item):
        x0, y0, x1, y1 = self.canvas.bbox(item)
        return (x1 - x0) / self.scale, (y1 - y0) / self.scale

    def title(self, text, color=TEXT):
        self.write(MARGIN, self.y + 12, self.fit(text, self.width - 2 * MARGIN, "title"), color, "title")
        self.y += 34

    def heading(self, text, note=""):
        self.y += 30
        self.write(MARGIN, self.y, text, style="heading")
        self.y += 20
        if note:
            self.paragraph(note)
        self.y += 4

    def paragraph(self, text, color=MUTED):
        item = self.canvas.create_text(MARGIN, self.y, text=text, fill=color, font=self.fonts["body"], anchor="nw",
                                       width=min(self.width - 2 * MARGIN, 760) * self.scale)
        self.y += self.size(item)[1] + 4

    def link(self, text, action):
        item = self.canvas.create_text(MARGIN, self.y, text=text, fill=AHEAD_TEXT, anchor="nw",
                                       font=self.fonts["body"])
        width, height = self.size(item)
        self.canvas.create_line(MARGIN, self.y + height - 1, MARGIN + width, self.y + height - 1, fill=AHEAD_TEXT)
        self.canvas.tag_bind(item, "<Button-1>", lambda e: action())
        self.canvas.tag_bind(item, "<Enter>", lambda e: self.canvas.configure(cursor="hand2"))
        self.canvas.tag_bind(item, "<Leave>", lambda e: self.canvas.configure(cursor=""))
        self.y += height + 4

    def tip(self, item, text):
        """Show a note next to an item while the pointer is on it."""
        def show(event):
            self.canvas.delete("tip")
            x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
            anchor, dx = ("se", -10) if x > self.width * self.scale * 0.7 else ("sw", 10)
            label = self.canvas.create_text(x + dx, y - 10, text=text, fill=TEXT, font=self.fonts["small"],
                                            anchor=anchor, tags="tip", state="disabled")
            # Keep all of it in view: beside the pointer, or below it at the top of the window.
            x0, y0, x1, y1 = self.canvas.bbox(label)
            left, top = self.canvas.canvasx(0) + 12, self.canvas.canvasy(0) + 8
            right = left + self.canvas.winfo_width() - 24
            self.canvas.move(label, max(left - x0, min(0, right - x1)), y1 - y0 + 34 if y0 < top else 0)
            x0, y0, x1, y1 = self.canvas.bbox(label)
            self.canvas.create_rectangle(x0 - 8, y0 - 5, x1 + 8, y1 + 5, fill=WINDOW, outline=LINE, tags="tip",
                                         state="disabled")
            self.canvas.tag_raise(label)
        self.canvas.tag_bind(item, "<Enter>", show)
        self.canvas.tag_bind(item, "<Leave>", lambda e: self.canvas.delete("tip"))

    def table(self, columns, rows, max_width=None):
        """rows hold text, Cell or, in a bar column, (value, tooltip). A plain string row is a group heading."""
        left = MARGIN
        full = min(self.width - 2 * MARGIN, max_width or 1e9)
        spare = full - sum(col.width for col in columns)
        flexible = sum(not col.width for col in columns)
        widths = [col.width or max(spare / flexible, 120) for col in columns]
        right = left + sum(widths)
        edges = [left + sum(widths[:i]) for i in range(len(widths))]

        def put(i, text, y, color, style="body"):
            text = self.fit(text, widths[i] - 20, style)
            x = edges[i] + 10 if columns[i].align == "w" else edges[i] + widths[i] - 10
            self.write(x, y, text, color, style, columns[i].align)

        mid = self.y + ROW / 2
        for i, col in enumerate(columns):
            put(i, col.title, mid, MUTED, "strong")
            if col.note:
                length = self.fonts["strong"].measure(col.title) / self.scale
                start = edges[i] + 10 if col.align == "w" else edges[i] + widths[i] - 10 - length
                self.canvas.create_line(start, mid + 9, start + length, mid + 9, fill=MUTED, dash=(2, 2))
                self.tip(self.canvas.create_rectangle(edges[i], self.y, edges[i] + widths[i], self.y + ROW,
                                                      fill="", outline=""), col.note)
        self.y += ROW
        self.canvas.create_line(left, self.y, right, self.y, fill=LINE)

        biggest = max((abs(row[i][0]) for row in rows if not isinstance(row, str)
                       for i, col in enumerate(columns) if col.bar), default=0) or 1
        stripe = False
        for row in rows:
            mid = self.y + ROW / 2
            if isinstance(row, str):
                self.y += 6
                self.write(left + 10, mid + 6, row, style="strong")
                self.y += ROW
                stripe = False
                continue
            if stripe:
                self.canvas.create_rectangle(left, self.y, right, self.y + ROW, fill=STRIPE, width=0)
            stripe = not stripe
            for i, (col, cell) in enumerate(zip(columns, row)):
                if col.bar:
                    value, tooltip = cell
                    zero, reach = edges[i] + widths[i] / 2, widths[i] / 2 - 10
                    self.canvas.create_line(zero, self.y, zero, self.y + ROW, fill=LINE)
                    end = zero + reach * value / biggest
                    if abs(end - zero) >= 1:
                        self.canvas.create_rectangle(zero, mid - 5, end, mid + 5, width=0,
                                                     fill=BEHIND if value < 0 else AHEAD)
                    # The whole cell reacts, so short bars are easy to point at.
                    area = self.canvas.create_rectangle(edges[i], self.y, edges[i] + widths[i], self.y + ROW,
                                                        fill="", outline="")
                    self.tip(area, tooltip)
                else:
                    cell = cell if isinstance(cell, Cell) else Cell(cell)
                    put(i, cell.text, mid, cell.color)
            self.y += ROW
        self.canvas.create_line(left, self.y, right, self.y, fill=LINE)
        self.y += 6

    def timeline(self, me, top_name, top_seconds, starts, cooldowns, color):
        """Two lanes per cooldown, yours over theirs, with a line joining each matched pair of uses."""
        label, lane = 230, 20
        x0, x1 = MARGIN + label + 44, self.width - MARGIN - 16
        edges = me.window or (0, max(me.seconds, top_seconds))
        used = [t for cd in cooldowns for u in cd.uses for t in (u.mine, u.top) if t is not None]
        first, last = min([edges[0], *used]), max([edges[1], *used])

        def at(seconds):
            return x0 + (x1 - x0) * (min(max(seconds, first), last) - first) / (last - first)

        # Axis
        top_y = self.y + 12
        room = min(12, (x1 - x0) * self.scale / (1.5 * self.fonts["small"].measure("00:00")))
        step = next(s for s in (5, 10, 30, 60, 120, 300, 600) if (last - first) / s <= room or s == 600)
        ticks = range(math.ceil(first / step) * step, int(last) + 1, step)
        for t in ticks:
            self.write(at(t), top_y, c.clock(t), MUTED, "small", "center")
        self.y += 26
        grid_top = self.y

        def lanes(name):
            mine, theirs = self.y + 12, self.y + 12 + lane
            self.write(MARGIN + 10, (mine + theirs) / 2, self.fit(name, label - 20, "strong"), style="strong")
            for y, who, seconds in ((mine, "You", me.fight_seconds), (theirs, top_name, top_seconds)):
                self.write(x0 - 10, y, who, MUTED, "small", "e")
                self.canvas.create_line(at(edges[0]), y, at(min(seconds, edges[1])), y, fill=LINE, width=2)
            self.y += lane + 24
            return mine, theirs

        if starts:
            mine, theirs = lanes("Boss phases")
            for y, which in ((mine, 1), (theirs, 2)):
                marks = [(1, 0)] + [(s[0], s[which]) for s in starts]
                # Start with the phase already going on, when only a part of the fight is shown.
                marks = [m for m, after in zip(marks, [*marks[1:], (0, math.inf)]) if m[1] <= last and after[1] > first]
                for number, start in marks:
                    x = at(start)
                    self.canvas.create_line(x, y - 7, x, y + 7, fill=MUTED, width=2)
                    self.write(x + 6, y - 7, f"P{number}", MUTED, "small")
        for cd in cooldowns:
            mine, theirs = lanes(cd.name)
            for u in cd.uses:
                if u.mine is not None and u.top is not None:
                    self.canvas.create_line(at(u.mine), mine, at(u.top), theirs, fill=MUTED)
            for u in cd.uses:
                words = f"{cd.name}: {u.note}"
                if u.mine is not None:
                    self.dot(at(u.mine), mine, color, f"{words}\nYou {c.clock(u.mine)}")
                if u.top is not None:
                    self.dot(at(u.top), theirs, TEXT, f"{words}\n{top_name} {c.clock(u.top)}")
                if u.missed and cd.used:
                    x = at(u.top)
                    cross = [self.canvas.create_line(x - 4, mine + a, x + 5, mine - a, fill=BEHIND, width=2)
                             for a in (-4, 4)]
                    for item in cross:
                        self.tip(item, f"{words}\n{top_name} {c.clock(u.top)}")
        for t in ticks:
            line = self.canvas.create_line(at(t), grid_top, at(t), self.y, fill=STRIPE)
            self.canvas.tag_lower(line)
        self.y += 2

    def dot(self, x, y, color, tooltip):
        self.tip(self.canvas.create_oval(x - 6, y - 6, x + 6, y + 6, fill=color, outline=SURFACE, width=2), tooltip)

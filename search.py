"""Forgiving search, and a box that searches a list as you type."""

import tkinter as tk
import unicodedata
from tkinter import ttk


def simplify(text):
    """Lower case without accents, spaces or punctuation, so "nekzali" finds "Nek'zali"."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.casefold()) if ch.isalnum())


def search(text, labels):
    """Positions of the labels matching every word, best first. Falls back to letters in order, for typos."""
    words = [w for w in map(simplify, text.split()) if w]
    if not words:
        return list(range(len(labels)))
    simple = [simplify(label) for label in labels]
    found = [i for i, label in enumerate(simple) if all(w in label for w in words)]
    if found:
        # Labels that start with the search come first, then those where any word does.
        starts = [[simplify(w) for w in label.split()] for label in labels]
        return sorted(found, key=lambda i: (not simple[i].startswith("".join(words)),
                                            not any(s.startswith(words[0]) for s in starts[i])))

    def in_order(label):
        letters = iter(label)
        return all(ch in letters for ch in "".join(words))
    return [i for i, label in enumerate(simple) if in_order(label)]


class SearchBox(ttk.Frame):
    """A dropdown you can type in. The list is drawn inside the window, so typing keeps the focus."""

    ROWS = 12

    def __init__(self, parent, on_pick, on_enter, colors):
        super().__init__(parent)
        self.on_pick, self.on_enter = on_pick, on_enter
        self.values, self.shown, self.picked = [], [], -1
        self.text = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.text)
        self.entry.pack(side="left", fill="x", expand=True)
        self.arrow = ttk.Label(self, text="▾", padding=(8, 0), cursor="hand2")
        self.arrow.pack(side="left")
        window = self.winfo_toplevel()
        self.list = tk.Listbox(window, activestyle="none", exportselection=False, takefocus=False, **colors)

        self.entry.bind("<KeyRelease>", self.typed)
        self.entry.bind("<FocusIn>", lambda e: self.entry.select_range(0, "end"))
        self.entry.bind("<FocusOut>", lambda e: self.close())
        self.entry.bind("<Button-1>", self.clicked)
        self.entry.bind("<Down>", lambda e: self.move(1))
        self.entry.bind("<Up>", lambda e: self.move(-1))
        self.entry.bind("<Next>", lambda e: self.move(self.ROWS - 1))
        self.entry.bind("<Prior>", lambda e: self.move(1 - self.ROWS))
        self.entry.bind("<Return>", self.enter)
        self.entry.bind("<KP_Enter>", self.enter)
        self.entry.bind("<Escape>", self.escape)
        self.arrow.bind("<Button-1>", self.toggle)
        self.list.bind("<Button-1>", self.click_row)
        self.list.bind("<Motion>", lambda e: self.highlight(self.list.nearest(e.y)))
        window.bind("<Button-1>", self.clicked_elsewhere, add="+")

    # ---- what the rest of the window uses

    def set_values(self, values):
        self.values = list(values)
        self.current(-1)

    def current(self, index=None):
        if index is None:
            return self.picked
        self.picked = index
        self.close()

    def get(self):
        return self.values[self.picked] if self.picked >= 0 else ""

    def set_enabled(self, enabled):
        self.entry.state(["!disabled" if enabled else "disabled"])
        if not enabled:
            self.close()

    def focus(self):
        self.entry.focus_set()

    # ---- the list

    @property
    def is_open(self):
        return bool(self.list.place_info())

    def enabled(self):
        return not self.entry.instate(["disabled"])

    def open(self, text=""):
        self.shown = search(text, self.values)
        self.list.delete(0, "end")
        for i in self.shown:
            self.list.insert("end", "  " + self.values[i])
        if not self.shown:
            self.list.insert("end", "  Nothing matches")
        self.list.configure(height=min(max(len(self.shown), 1), self.ROWS))
        window = self.winfo_toplevel()
        self.list.place(x=self.winfo_rootx() - window.winfo_rootx(),
                        y=self.winfo_rooty() - window.winfo_rooty() + self.winfo_height() + 2, width=self.winfo_width())
        tk.Misc.lift(self.list)
        self.highlight(self.shown.index(self.picked) if not text and self.picked in self.shown else 0)

    def close(self):
        """Hide the list and go back to showing what is picked."""
        self.list.place_forget()
        self.text.set(self.get())

    def highlight(self, row):
        self.list.selection_clear(0, "end")
        if self.shown:
            row = max(0, min(row, len(self.shown) - 1))
            self.list.selection_set(row)
            self.list.see(row)

    def pick(self, row):
        self.current(self.shown[row])
        self.on_pick()

    # ---- keys and clicks

    def typed(self, event):
        if event.keysym in ("Tab", "ISO_Left_Tab") or not self.enabled():
            return
        if self.text.get() != (self.last_text if self.is_open else self.get()):
            self.open(self.text.get())
        self.last_text = self.text.get()

    last_text = ""

    def move(self, by):
        if self.enabled():
            if self.is_open:
                row = self.list.curselection()
                self.highlight((row[0] if row else 0) + by)
            else:
                self.open()
                self.last_text = self.text.get()
        return "break"

    def enter(self, event):
        row = self.list.curselection() if self.is_open else ()
        if row and self.shown:
            self.pick(row[0])
        elif not self.is_open:
            self.on_enter()
        return "break"

    def escape(self, event):
        self.close()
        self.entry.select_range(0, "end")
        return "break"

    def toggle(self, event):
        if self.is_open:
            self.close()
        elif self.enabled():
            self.focus()
            self.open()
            self.last_text = self.text.get()
        return "break"

    def clicked(self, event):
        if self.enabled() and not self.is_open:
            self.focus()
            self.open()
            self.last_text = self.text.get()
            self.entry.select_range(0, "end")
            return "break"

    def click_row(self, event):
        if self.shown:
            self.pick(self.list.nearest(event.y))
        return "break"

    def clicked_elsewhere(self, event):
        if self.is_open and event.widget not in (self.entry, self.arrow, self.list):
            self.close()

"""The dupe-finder window, built with Tkinter (included with Python).

This file only draws things and passes clicks to AppController. All file
logic lives in the controller and the dupefinder engine.

Slow work (scanning, moving, undoing) runs on a background thread so the
window doesn't freeze. While it runs, the buttons are disabled, so the
controller is never used by two things at once.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from . import messages
from .controller import AppController, Preview

TICKED = "☑"  # ☑
UNTICKED = "☐"  # ☐
KEEP = "KEEP"


class MainWindow:
    def __init__(self, root: tk.Tk | tk.Toplevel, controller: AppController | None = None) -> None:
        self.root = root
        self.app = controller or AppController()
        self._busy = False
        self._results: queue.Queue = queue.Queue()
        self._row_path: dict[str, str] = {}  # tree row id -> duplicate file path

        root.title("dupe-finder")
        root.geometry("900x650")
        root.minsize(640, 480)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        self._build_folder_area()
        self._build_results_area()
        self._build_action_bar()
        self._build_messages_area()
        self.refresh()

    # --- Layout -----------------------------------------------------------------

    def _build_folder_area(self) -> None:
        frame = ttk.LabelFrame(self.root, text="Folders to scan", padding=8)
        frame.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        frame.columnconfigure(0, weight=1)

        self.folder_list = tk.Listbox(frame, height=4, activestyle="none")
        self.folder_list.grid(row=0, column=0, rowspan=3, sticky="nsew", padx=(0, 8))

        self.add_button = ttk.Button(frame, text="Add folder…", command=self.on_add_folder)
        self.add_button.grid(row=0, column=1, sticky="ew")
        self.remove_button = ttk.Button(frame, text="Remove", command=self.on_remove_folder)
        self.remove_button.grid(row=1, column=1, sticky="ew", pady=4)

        options = ttk.Frame(frame)
        options.grid(row=2, column=1, sticky="ew")
        ttk.Label(options, text="Keep:").pack(side="left")
        self.keep_var = tk.StringVar(value=self.app.keep_mode)
        self.keep_buttons = [
            ttk.Radiobutton(options, text=label, value=value, variable=self.keep_var,
                            command=self.on_keep_mode)
            for label, value in (("oldest", "oldest"), ("newest", "newest"))
        ]
        for b in self.keep_buttons:
            b.pack(side="left")

        self.scan_button = ttk.Button(frame, text="Scan", command=self.on_scan)
        self.scan_button.grid(row=0, column=2, rowspan=3, sticky="ns", padx=(8, 0))

    def _build_results_area(self) -> None:
        frame = ttk.LabelFrame(self.root, text="Duplicates (click a row to tick or untick it)", padding=8)
        frame.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        self.tree = ttk.Treeview(frame, columns=("size",), show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="File")
        self.tree.heading("size", text="Size")
        self.tree.column("#0", stretch=True, width=650)
        self.tree.column("size", stretch=False, width=100, anchor="e")
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)

        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._on_tree_space)

    def _build_action_bar(self) -> None:
        frame = ttk.Frame(self.root, padding=(8, 0))
        frame.grid(row=2, column=0, sticky="ew")
        frame.columnconfigure(0, weight=1)

        self.status = ttk.Label(frame, text="")
        self.status.grid(row=0, column=0, sticky="w")
        self.move_button = ttk.Button(frame, text="Preview & Move…", command=self.on_preview_and_move)
        self.move_button.grid(row=0, column=1, padx=4)
        self.undo_button = ttk.Button(frame, text="Undo last move", command=self.on_undo)
        self.undo_button.grid(row=0, column=2)

    def _build_messages_area(self) -> None:
        frame = ttk.LabelFrame(self.root, text="Messages", padding=8)
        frame.grid(row=3, column=0, sticky="ew", padx=8, pady=(4, 8))
        frame.columnconfigure(0, weight=1)

        self.message_box = tk.Text(frame, height=7, wrap="word", state="disabled", font="TkDefaultFont")
        self.message_box.grid(row=0, column=0, sticky="ew")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.message_box.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.message_box.configure(yscrollcommand=scroll.set)

    # --- Showing the current state ----------------------------------------------

    def refresh(self) -> None:
        """Redraw everything from the controller's current state."""
        self.folder_list.delete(0, "end")
        for folder in self.app.folders:
            self.folder_list.insert("end", folder)
        self.keep_var.set(self.app.keep_mode)
        self._fill_tree()
        self._update_status_and_buttons()
        self._show_new_messages()

    def _fill_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._row_path.clear()
        for number, group in enumerate(self.app.groups, start=1):
            copies = len(group.duplicates) + 1
            group_row = self.tree.insert(
                "", "end", open=True,
                text=f"Group {number} · {copies} identical copies",
                values=(messages.format_size(group.size) + " each",),
            )
            self.tree.insert(group_row, "end", text=f"{KEEP}   {group.keep.path}",
                             values=(messages.format_size(group.keep.size),))
            for dup in group.duplicates:
                row = self.tree.insert(group_row, "end", text=self._row_text(dup.path),
                                       values=(messages.format_size(dup.size),))
                self._row_path[row] = dup.path

    def _row_text(self, path: str) -> str:
        mark = TICKED if self.app.is_ticked(path) else UNTICKED
        return f"{mark}      {path}"

    def _update_status_and_buttons(self) -> None:
        if self._busy:
            return
        if self.app.scan is None:
            text = "Add folders, then click Scan." if not self.app.folders else "Click Scan to look for duplicates."
        elif not self.app.groups:
            text = "No duplicates found."
        else:
            count, size = self.app.ticked_count()
            total = sum(len(g.duplicates) for g in self.app.groups)
            text = f"{count} of {total} duplicates ticked · {messages.format_size(size)}"
        self.status.configure(text=text)

        self._enable(self.add_button, True)
        self._enable(self.remove_button, bool(self.app.folders))
        for b in self.keep_buttons:
            self._enable(b, True)
        self._enable(self.scan_button, bool(self.app.folders))
        self._enable(self.move_button, self.app.ticked_count()[0] > 0)
        self._enable(self.undo_button, self.app.can_undo)

    def _show_new_messages(self) -> None:
        new = self.app.take_messages()
        if not new:
            return
        self.message_box.configure(state="normal")
        for line in new:
            self.message_box.insert("end", "• " + line + "\n")
        self.message_box.configure(state="disabled")
        self.message_box.see("end")

    @staticmethod
    def _enable(widget: ttk.Widget, enabled: bool) -> None:
        widget.state(["!disabled"] if enabled else ["disabled"])

    # --- Ticking ----------------------------------------------------------------

    def toggle_row(self, row: str) -> None:
        """Tick or untick the duplicate shown on this row."""
        if self._busy or row not in self._row_path:
            return  # group rows and KEEP rows can't be ticked
        path = self._row_path[row]
        self.app.toggle(path)
        self.tree.item(row, text=self._row_text(path))
        self._update_status_and_buttons()

    def _on_tree_click(self, event: tk.Event) -> None:
        if self.tree.identify_element(event.x, event.y) == "Treeitem.indicator":
            return  # the little open/close arrow of a group
        row = self.tree.identify_row(event.y)
        if row:
            self.toggle_row(row)

    def _on_tree_space(self, _event: tk.Event) -> str:
        for row in self.tree.selection():
            self.toggle_row(row)
        return "break"

    # --- Buttons ----------------------------------------------------------------

    def on_add_folder(self) -> None:
        path = filedialog.askdirectory(parent=self.root, title="Choose a folder to scan", mustexist=True)
        if path:
            self.app.add_folder(path)
            self.refresh()

    def on_remove_folder(self) -> None:
        chosen = self.folder_list.curselection()
        if not chosen:
            messagebox.showinfo("dupe-finder", "Click a folder in the list first, then Remove.", parent=self.root)
            return
        self.app.remove_folder(self.folder_list.get(chosen[0]))
        self.refresh()

    def on_keep_mode(self) -> None:
        self.app.set_keep_mode(self.keep_var.get())
        self.refresh()

    def on_scan(self) -> None:
        if not self.app.folders:
            return
        self._run_in_background("Scanning…", self.app.run_scan, self.app.load_scan)

    def on_preview_and_move(self) -> None:
        preview = self.app.preview()
        if not PreviewDialog(self.root, preview).confirmed:
            return
        self._run_in_background(
            f"Moving {len(preview.moves)} files…", lambda: self.app.move(preview), lambda _r: None
        )

    def on_undo(self) -> None:
        if not self.app.can_undo:
            return
        if not messagebox.askyesno(
            "Undo last move",
            "Put the files from the last move back where they came from?\n\n"
            "Nothing will be overwritten: if a new file is now in a file's old place, "
            "that file is left in the review folder and you'll get a message.",
            parent=self.root,
        ):
            return
        self._run_in_background("Putting files back…", self.app.undo_last_move, lambda _r: None)

    # --- Background work --------------------------------------------------------

    def _run_in_background(self, label: str, work: Callable, when_done: Callable) -> None:
        """Run ``work`` on a thread; then call ``when_done(result)`` here."""
        self._set_busy(True, label)

        def runner() -> None:
            try:
                self._results.put((True, work()))
            except Exception as exc:  # report anything unexpected; never crash silently
                self._results.put((False, exc))

        threading.Thread(target=runner, daemon=True).start()
        self.root.after(100, self._check_background, when_done)

    def _check_background(self, when_done: Callable) -> None:
        try:
            ok, value = self._results.get_nowait()
        except queue.Empty:
            self.root.after(100, self._check_background, when_done)
            return
        self._set_busy(False)
        if ok:
            when_done(value)
        else:
            self.app.messages.append(f"Something went wrong: {value}. No further files were changed.")
        self.refresh()

    def _set_busy(self, busy: bool, label: str = "") -> None:
        self._busy = busy
        self.root.configure(cursor="watch" if busy else "")
        if busy:
            self.status.configure(text=label)
            for w in (self.add_button, self.remove_button, self.scan_button,
                      self.move_button, self.undo_button, *self.keep_buttons):
                self._enable(w, False)

    def _on_close(self) -> None:
        if self._busy:
            messagebox.showinfo(
                "dupe-finder", "Please wait until the current task finishes before closing.",
                parent=self.root,
            )
            return
        self.root.destroy()


class PreviewDialog:
    """Shows exactly what will move. Nothing moves unless Move is clicked."""

    def __init__(self, parent: tk.Misc, preview: Preview) -> None:
        self.confirmed = False
        self.window = tk.Toplevel(parent)
        self.window.title("Preview: files that will be moved")
        self.window.geometry("900x450")
        self.window.transient(parent)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        count = len(preview.moves)
        summary = (
            f"{count} file{'s' if count != 1 else ''} ({messages.format_size(preview.total_bytes)}) "
            "will be moved to the review folder. Nothing has moved yet.\n"
            "Each file is checked again just before it moves, and every move can be undone."
        )
        ttk.Label(self.window, text=summary, padding=8, wraplength=860).grid(row=0, column=0, sticky="w")

        frame = ttk.Frame(self.window, padding=(8, 0))
        frame.grid(row=1, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(frame, columns=("from", "to"), show="headings")
        self.tree.heading("from", text="File now")
        self.tree.heading("to", text="Will move to")
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        for move in preview.moves:
            self.tree.insert("", "end", values=(move.source.path, move.destination))

        if preview.problems:
            ttk.Label(self.window, text="\n".join(preview.problems), padding=8,
                      wraplength=860, foreground="#a33").grid(row=2, column=0, sticky="w")

        buttons = ttk.Frame(self.window, padding=8)
        buttons.grid(row=3, column=0, sticky="e")
        self.move_button = ttk.Button(buttons, text=f"Move {count} file{'s' if count != 1 else ''}",
                                      command=self._confirm)
        self.move_button.pack(side="left", padx=4)
        if count == 0:
            self.move_button.state(["disabled"])
        cancel = ttk.Button(buttons, text="Cancel", command=self.window.destroy)
        cancel.pack(side="left")
        cancel.focus_set()  # Enter / Escape on the dialog never moves files by accident
        self.window.bind("<Escape>", lambda _e: self.window.destroy())

        self.window.grab_set()
        self.window.wait_window()

    def _confirm(self) -> None:
        self.confirmed = True
        self.window.destroy()

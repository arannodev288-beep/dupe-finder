"""The window's "brain": everything the window does, without any drawing.

The window (window.py) only shows things and passes button clicks here.
Keeping the logic in this class means it can be tested on temporary
folders without opening a window.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dupefinder.review import (
    MoveReport,
    PlannedMove,
    UndoReport,
    apply_moves,
    plan_moves,
    undo_session,
)
from dupefinder.scanner import (
    KEEP_NEWEST,
    KEEP_OLDEST,
    DuplicateGroup,
    ScanResult,
    find_duplicates,
)

from . import messages


@dataclass
class ScanOutput:
    """What a scan produced, plus the settings it was run with."""

    result: ScanResult
    folders: list[str]
    keep_mode: str


@dataclass
class Preview:
    """Exactly what will move if the person confirms."""

    moves: list[PlannedMove] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # plain-language

    @property
    def total_bytes(self) -> int:
        return sum(m.source.size for m in self.moves)


class AppController:
    def __init__(self) -> None:
        self.folders: list[str] = []
        self.keep_mode: str = KEEP_OLDEST
        self.scan: ScanOutput | None = None
        self.messages: list[str] = []
        # Log files written by the most recent move made since the app opened.
        self.last_move_logs: list[str] = []
        self._unticked: set[str] = set()
        self._duplicate_keys: set[str] = set()

    # --- Folders ----------------------------------------------------------------

    def add_folder(self, path: str) -> bool:
        """Add a folder to scan. Returns False (with a message) if refused."""
        path = os.path.abspath(path)
        if not os.path.isdir(path):
            self._say(f"{path} is not a folder, so it was not added.")
            return False
        if any(_same(path, f) for f in self.folders):
            self._say(f"{path} is already in the list.")
            return False
        self.folders.append(path)
        self._results_out_of_date()
        return True

    def remove_folder(self, path: str) -> None:
        self.folders = [f for f in self.folders if not _same(f, path)]
        self._results_out_of_date()

    def set_keep_mode(self, mode: str) -> None:
        if mode not in (KEEP_OLDEST, KEEP_NEWEST):
            raise ValueError(f"unknown keep mode: {mode!r}")
        if mode != self.keep_mode:
            self.keep_mode = mode
            self._results_out_of_date()

    # --- Scanning ---------------------------------------------------------------

    def run_scan(self) -> ScanOutput:
        """Do the slow part of a scan. Changes nothing in this object, so
        the window can run it on a background thread."""
        folders = list(self.folders)
        result = find_duplicates(folders, keep=self.keep_mode)
        return ScanOutput(result, folders, self.keep_mode)

    def load_scan(self, output: ScanOutput) -> None:
        """Show a finished scan. Every duplicate starts ticked."""
        self.scan = output
        self._unticked.clear()
        self._duplicate_keys = {
            _key(d.path) for g in output.result.groups for d in g.duplicates
        }
        self._say(messages.scan_summary(output.result))
        for error in output.result.errors:
            self._say(messages.explain_scan_error(error))

    def scan_now(self) -> ScanOutput:
        """Scan and load in one go (used by tests and simple callers)."""
        if not self.folders:
            raise ValueError("add at least one folder before scanning")
        output = self.run_scan()
        self.load_scan(output)
        return output

    @property
    def groups(self) -> list[DuplicateGroup]:
        return self.scan.result.groups if self.scan else []

    # --- Ticking ----------------------------------------------------------------

    def is_ticked(self, path: str) -> bool:
        return self._is_duplicate(path) and _key(path) not in self._unticked

    def set_ticked(self, path: str, ticked: bool) -> None:
        if not self._is_duplicate(path):
            raise ValueError(f"{path} is not a duplicate in the current scan")
        if ticked:
            self._unticked.discard(_key(path))
        else:
            self._unticked.add(_key(path))

    def toggle(self, path: str) -> bool:
        """Flip a duplicate's tick. Returns the new state."""
        new_state = not self.is_ticked(path)
        self.set_ticked(path, new_state)
        return new_state

    def ticked_count(self) -> tuple[int, int]:
        """(number of ticked duplicates, their total size in bytes)."""
        files = [d for g in self.groups for d in g.duplicates if self.is_ticked(d.path)]
        return len(files), sum(f.size for f in files)

    # --- Preview and move -------------------------------------------------------

    def preview(self) -> Preview:
        """Work out exactly where each ticked duplicate will go. Moves nothing.

        Destinations use the current time for the run folder name, so the
        preview shows the real paths that Move will use.
        """
        if self.scan is None:
            return Preview()
        plan = plan_moves(self.scan.result, self.scan.folders)
        moves = [m for m in plan.moves if self.is_ticked(m.source.path)]
        problems = [messages.explain_scan_error(e) for e in plan.errors]
        return Preview(moves, problems)

    def move(self, preview: Preview) -> MoveReport:
        """Move exactly the files in the preview the person confirmed."""
        report = apply_moves(preview.moves)
        if report.moved:
            self.last_move_logs = list(report.log_paths)
        self._say(messages.move_summary(report))
        for error in report.errors:
            self._say(messages.explain_move_error(error))
        self._results_out_of_date(after_change=True)
        return report

    # --- Undo -------------------------------------------------------------------

    @property
    def can_undo(self) -> bool:
        return bool(self.last_move_logs)

    def undo_last_move(self) -> list[UndoReport]:
        """Put back every file from the most recent move."""
        if not self.last_move_logs:
            self._say("There is no move to undo.")
            return []
        reports = [undo_session(log) for log in self.last_move_logs]
        self.last_move_logs = []
        self._say(messages.undo_summary(reports))
        for report in reports:
            for error in report.errors:
                self._say(messages.explain_undo_error(error))
        self._results_out_of_date(after_change=True)
        return reports

    # --- Helpers ----------------------------------------------------------------

    def take_messages(self) -> list[str]:
        """Return new messages and clear the list (the window shows them)."""
        out, self.messages = self.messages, []
        return out

    def _say(self, text: str) -> None:
        self.messages.append(text)

    def _results_out_of_date(self, after_change: bool = False) -> None:
        if self.scan is None:
            return
        self.scan = None
        self._unticked.clear()
        self._duplicate_keys = set()
        if after_change:
            self._say("Files have changed, so the list was cleared. Scan again to see the current duplicates.")
        else:
            self._say("Settings changed, so the list was cleared. Scan again to see results.")

    def _is_duplicate(self, path: str) -> bool:
        return _key(path) in self._duplicate_keys


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _same(a: str, b: str) -> bool:
    return _key(a) == _key(b)

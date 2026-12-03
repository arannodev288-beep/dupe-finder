"""Turn engine results and errors into plain-language sentences.

The engine reports problems as short technical messages. These functions
rewrite them so a person who has never seen the code understands what
happened and what (if anything) to do about it.
"""

from __future__ import annotations

import os

from dupefinder.review import MoveReport, UndoReport
from dupefinder.scanner import ScanError, ScanResult


def format_size(num_bytes: int) -> str:
    """1536 -> '1.5 KB'. Uses 1024-based units, like Windows Explorer."""
    size = float(num_bytes)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            if unit == "bytes":
                return f"{int(size)} byte" + ("" if int(size) == 1 else "s")
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"  # pragma: no cover


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


# --- Summaries ----------------------------------------------------------------


def scan_summary(result: ScanResult) -> str:
    if not result.groups:
        return f"Scan finished. Checked {_plural(result.files_scanned, 'file')}; no duplicates found."
    return (
        f"Scan finished. Checked {_plural(result.files_scanned, 'file')} and found "
        f"{_plural(result.duplicate_count, 'duplicate')} in "
        f"{_plural(len(result.groups), 'group')}. "
        f"Moving them all would free {format_size(result.wasted_bytes)}."
    )


def move_summary(report: MoveReport) -> str:
    moved = len(report.moved)
    skipped = len(report.errors)
    text = f"Moved {_plural(moved, 'file')} to the review folder."
    if skipped:
        text += f" {_plural(skipped, 'problem')} (see below)."
    if moved:
        text += " Use 'Undo last move' to put them back."
    return text


def undo_summary(reports: list[UndoReport]) -> str:
    restored = sum(len(r.restored) for r in reports)
    problems = sum(len(r.errors) for r in reports)
    text = f"Put back {_plural(restored, 'file')} where they came from."
    if problems:
        text += f" {_plural(problems, 'file')} could not be put back (see below)."
    return text


# --- Single problems ----------------------------------------------------------


def explain_scan_error(error: ScanError) -> str:
    name = _name(error.path)
    msg = error.message
    if msg == "Folder not found":
        return f"The folder {error.path} was not found, so it was not scanned."
    if msg == "Permission denied":
        return f"Windows did not allow reading {name} ({error.path}), so it was left out of the scan."
    if msg.startswith("File not found"):
        return f"{name} disappeared during the scan, so it was left out ({error.path})."
    if msg == "Not inside any of the scanned folders":
        return f"{name} is not inside any of the scanned folders, so it will not be moved ({error.path})."
    return f"{name} was left out of the scan: {msg} ({error.path})."


# Phrases the engine uses after "Skipped: this file ...", with advice to add.
_FILE_ADVICE = {
    "no longer exists": "It may have been moved or deleted after the scan.",
    "has changed size since the scan": "Scan again to check it.",
    "has been modified since the scan": "Scan again to check it.",
    "has different contents than at scan time": "Scan again to check it.",
    "is no longer a regular file": "Scan again to check it.",
}


def explain_move_error(error: ScanError) -> str:
    name = _name(error.path)
    msg = error.message

    prefix = "Skipped: this file "
    if msg.startswith(prefix):
        reason = msg[len(prefix):]
        advice = _FILE_ADVICE.get(reason, "")
        return f"{name} was not moved because it {reason}. {advice}".strip() + f" ({error.path})"

    if msg.startswith("Skipped: the copy being kept"):
        # "Skipped: the copy being kept (C:\...\x.txt) no longer exists"
        inside = msg[msg.find("(") + 1 : msg.rfind(")")]
        reason = msg[msg.rfind(")") + 1 :].strip()
        return (
            f"{name} was not moved because the copy being kept ({_name(inside)}) {reason}. "
            f"Moving it could have left you with no copy at all. Scan again to check. ({error.path})"
        )
    if msg == "Skipped: this is the copy being kept":
        return f"{name} is the copy being kept, so it was not moved ({error.path})."
    if msg.startswith("Skipped: something already exists at"):
        return (
            f"{name} was not moved because a file with the same name is already in "
            f"the review folder. Nothing was overwritten. ({error.path})"
        )
    if msg == "Skipped: the review folder is on a different drive":
        return (
            f"{name} was not moved because the review folder is on a different drive. "
            f"dupe-finder only moves files within the same drive. ({error.path})"
        )
    if msg.startswith("Skipped: could not prepare the review folder"):
        return f"{name} was not moved because the review folder could not be created or written to ({error.path})."
    if msg.startswith("Skipped: could not check the drive"):
        return f"{name} was not moved because its drive could not be checked ({error.path})."
    if msg.startswith("Not moved: "):
        return f"{name} could not be moved: {msg[len('Not moved: '):]}. It is still in its original place ({error.path})."
    if msg.startswith("Could not update the undo log"):
        return (
            f"The undo log could not be updated ({error.path}). The files listed in it "
            f"may not match what happened, so check the review folder before deleting anything."
        )
    return f"{name}: {msg} ({error.path})"


def explain_undo_error(error: ScanError) -> str:
    name = _name(error.path)
    msg = error.message
    if msg.startswith("Not restored: a file already exists at the original location"):
        where = msg.split("The duplicate is still at ", 1)[-1]
        return (
            f"{name} was not put back because a different file is now in its place "
            f"({error.path}). Nothing was overwritten. The duplicate is still at {where}."
        )
    if msg.startswith("Not restored: not found in the review folder"):
        return f"{name} was not put back because it is no longer in the review folder ({error.path})."
    if msg.startswith("Not restored: "):
        return f"{name} could not be put back: {msg[len('Not restored: '):]} ({error.path})."
    if msg.startswith("Could not read the undo log"):
        return f"The undo log could not be read, so nothing was put back ({error.path})."
    if msg.startswith("Could not update the undo log"):
        return f"Files were put back, but the undo log could not be updated ({error.path})."
    return f"{name}: {msg} ({error.path})"


def _name(path: str) -> str:
    return os.path.basename(path.rstrip("\\/")) or path

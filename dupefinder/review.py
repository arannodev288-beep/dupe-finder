"""Move duplicates into a review folder, and undo that move.

Nothing here deletes a file. Duplicates are *moved* (renamed) into a review
folder inside the scanned folder, and every move is written to an undo log
so it can be reversed.

The steps are:

1. ``plan_moves`` works out where each duplicate would go. It changes
   nothing, so a user interface can show the plan and let the person untick
   files before anything happens.
2. ``apply_moves`` moves the approved files. Right before each move it checks
   the file again, and it saves the undo log after every single move.
3. ``undo_session`` reads an undo log and moves every file back.

Layout of one run inside a scanned folder::

    C:\\Photos\\Duplicates_Review\\2026-12-03_143005\\
        undo_log.json
        files\\2024\\beach copy.jpg     <- was C:\\Photos\\2024\\beach copy.jpg

Safety rules:

* Each duplicate, and the copy being kept, must still exist with the same
  size, modified time and SHA-256 hash as at scan time. Otherwise the move
  is skipped and reported.
* The kept copy is never moved, so no group is ever left with zero copies.
* Nothing is ever overwritten, when moving or when undoing.
* Moves only happen within one drive (a plain rename). Cross-drive moves are
  refused rather than done as copy-then-delete.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from . import scanner
from .scanner import FileInfo, ScanError, ScanResult, _describe

REVIEW_DIR_NAME = "Duplicates_Review"
FILES_DIR_NAME = "files"
LOG_FILE_NAME = "undo_log.json"
LOG_FORMAT_VERSION = 1

# Status values stored in the undo log for each file.
STATUS_PENDING = "pending"  # about to be moved (or the app stopped mid-move)
STATUS_MOVED = "moved"  # now in the review folder
STATUS_FAILED = "failed"  # the move was tried and did not happen
STATUS_RESTORED = "restored"  # moved back by undo
STATUS_NOT_MOVED = "not_moved"  # was pending, but undo found it never moved

# Modified times are stored as decimal numbers of seconds. Two readings of
# the same time can differ in the last digit, so allow a tiny difference.
_MTIME_TOLERANCE = 1e-6

_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


@dataclass(frozen=True)
class PlannedMove:
    """One duplicate and where it would be moved to."""

    source: FileInfo
    destination: str
    keep: FileInfo  # the identical copy that stays where it is
    sha256: str
    session_dir: str  # the run's folder, where its undo log lives


@dataclass
class MovePlan:
    moves: list[PlannedMove] = field(default_factory=list)
    errors: list[ScanError] = field(default_factory=list)


@dataclass
class MoveReport:
    moved: list[PlannedMove] = field(default_factory=list)
    errors: list[ScanError] = field(default_factory=list)
    log_paths: list[str] = field(default_factory=list)


@dataclass
class UndoReport:
    restored: list[str] = field(default_factory=list)
    errors: list[ScanError] = field(default_factory=list)


# --- Step 1: plan -------------------------------------------------------------


def plan_moves(
    scan_result: ScanResult,
    folders: Iterable[str | os.PathLike],
    now: datetime | None = None,
) -> MovePlan:
    """Work out where each duplicate would be moved. Changes nothing on disk.

    ``folders`` should be the same folders that were scanned. Each duplicate
    goes into the review folder of the scanned folder that contains it (the
    outermost one, if the folders overlap).
    """
    plan = MovePlan()
    # Shortest path first, so the outermost folder wins when folders overlap.
    roots = sorted({os.path.abspath(os.fspath(f)) for f in folders}, key=len)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    session_for_root: dict[str, str] = {}

    for group in scan_result.groups:
        for dup in group.duplicates:
            root = _find_root(dup.path, roots)
            if root is None:
                plan.errors.append(
                    ScanError(dup.path, "Not inside any of the scanned folders")
                )
                continue
            if root not in session_for_root:
                session_for_root[root] = _new_session_dir(root, stamp)
            session = session_for_root[root]
            relative = os.path.relpath(os.path.abspath(dup.path), root)
            plan.moves.append(
                PlannedMove(
                    source=dup,
                    destination=os.path.join(session, FILES_DIR_NAME, relative),
                    keep=group.keep,
                    sha256=group.sha256,
                    session_dir=session,
                )
            )
    return plan


def _find_root(path: str, roots: list[str]) -> str | None:
    target = os.path.normcase(os.path.abspath(path))
    for root in roots:
        prefix = os.path.normcase(root).rstrip("\\/") + os.sep
        if target.startswith(prefix):
            return root
    return None


def _new_session_dir(root: str, stamp: str) -> str:
    """A run folder name that doesn't exist yet, e.g. ``2026-12-03_143005``."""
    base = os.path.join(root, REVIEW_DIR_NAME, stamp)
    candidate, n = base, 2
    while os.path.lexists(candidate):
        candidate = f"{base}_{n}"
        n += 1
    return candidate


# --- Step 2: move -------------------------------------------------------------


def apply_moves(moves: Iterable[PlannedMove]) -> MoveReport:
    """Move the given duplicates into their review folders.

    Pass only the moves the person approved. Every file is checked again
    right before it is moved, and the undo log is saved after every move.
    Problems are reported in ``errors`` and the remaining moves carry on.
    """
    report = MoveReport()
    logs: dict[str, dict] = {}  # session folder -> undo log contents
    keeper_problems: dict[tuple[str, str], str | None] = {}

    for move in moves:
        src = move.source.path

        if _same_path(src, move.keep.path):
            report.errors.append(ScanError(src, "Skipped: this is the copy being kept"))
            continue

        # The kept copy must still be there and unchanged, otherwise moving
        # this duplicate could leave no copy at all.
        key = (move.keep.path, move.sha256)
        if key not in keeper_problems:
            keeper_problems[key] = _check_unchanged(move.keep, move.sha256)
        if keeper_problems[key]:
            report.errors.append(
                ScanError(
                    src,
                    f"Skipped: the copy being kept ({move.keep.path}) "
                    f"{keeper_problems[key]}",
                )
            )
            continue

        problem = _check_unchanged(move.source, move.sha256)
        if problem:
            report.errors.append(ScanError(src, f"Skipped: this file {problem}"))
            continue

        if os.path.lexists(move.destination):
            report.errors.append(
                ScanError(src, f"Skipped: something already exists at {move.destination}")
            )
            continue

        try:
            same_drive = _same_drive(src, os.path.dirname(move.destination))
        except OSError as exc:
            report.errors.append(
                ScanError(src, f"Skipped: could not check the drive ({_describe(exc)})")
            )
            continue
        if not same_drive:
            report.errors.append(
                ScanError(src, "Skipped: the review folder is on a different drive")
            )
            continue

        # Write the log entry *before* moving, so that if the app stops
        # half-way the log still says which file was being moved.
        log_path = os.path.join(move.session_dir, LOG_FILE_NAME)
        try:
            os.makedirs(os.path.dirname(move.destination), exist_ok=True)
            if move.session_dir not in logs:
                logs[move.session_dir] = _new_log(move.session_dir)
                report.log_paths.append(log_path)
            log = logs[move.session_dir]
            entry = {
                "original": src,
                "moved_to": move.destination,
                "size": move.source.size,
                "modified": move.source.modified,
                "sha256": move.sha256,
                "kept_copy": move.keep.path,
                "status": STATUS_PENDING,
            }
            log["moves"].append(entry)
            _save_log(log_path, log)
        except OSError as exc:
            report.errors.append(
                ScanError(src, f"Skipped: could not prepare the review folder ({_describe(exc)})")
            )
            continue

        try:
            # os.rename never copies: across drives it fails instead.
            os.rename(src, move.destination)
        except OSError as exc:
            entry["status"] = STATUS_FAILED
            entry["error"] = _describe(exc)
            _try_save_log(log_path, log, report.errors)
            report.errors.append(ScanError(src, f"Not moved: {_describe(exc)}"))
            continue

        entry["status"] = STATUS_MOVED
        entry["moved_at"] = _now_iso()
        _try_save_log(log_path, log, report.errors)
        report.moved.append(move)

    return report


def _check_unchanged(info: FileInfo, sha256: str) -> str | None:
    """Return why a file differs from the scan, or None if it is unchanged."""
    try:
        st = os.stat(info.path, follow_symlinks=False)
    except FileNotFoundError:
        return "no longer exists"
    except OSError as exc:
        return f"could not be checked ({_describe(exc)})"

    attrs = getattr(st, "st_file_attributes", 0)
    if not stat.S_ISREG(st.st_mode) or attrs & _REPARSE_POINT:
        return "is no longer a regular file"
    if st.st_size != info.size:
        return "has changed size since the scan"
    if abs(st.st_mtime - info.modified) > _MTIME_TOLERANCE:
        return "has been modified since the scan"
    try:
        digest = scanner.hash_file(info.path)
    except OSError as exc:
        return f"could not be read ({_describe(exc)})"
    if digest != sha256:
        return "has different contents than at scan time"
    return None


def _same_drive(src: str, dest_dir: str) -> bool:
    """True if ``src`` and ``dest_dir`` are on the same drive.

    ``dest_dir`` may not exist yet, so its nearest existing parent is used.
    """
    existing = os.path.abspath(dest_dir)
    while not os.path.exists(existing):
        parent = os.path.dirname(existing)
        if parent == existing:
            break
        existing = parent
    return os.stat(src).st_dev == os.stat(existing).st_dev


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


# --- Step 3: undo -------------------------------------------------------------


def undo_session(log_path: str | os.PathLike) -> UndoReport:
    """Move every file listed in an undo log back to where it came from.

    A file is never moved back on top of something that now exists at its
    original location; that case is reported instead. Running undo twice
    is safe: files already restored are left alone.
    """
    log_path = os.fspath(log_path)
    report = UndoReport()
    try:
        with open(log_path, encoding="utf-8") as f:
            log = json.load(f)
    except (OSError, ValueError) as exc:
        message = _describe(exc) if isinstance(exc, OSError) else "the file is damaged"
        report.errors.append(ScanError(log_path, f"Could not read the undo log ({message})"))
        return report

    for entry in log.get("moves", []):
        status = entry.get("status")
        if status not in (STATUS_MOVED, STATUS_PENDING):
            continue
        original, moved_to = entry["original"], entry["moved_to"]

        if not os.path.lexists(moved_to):
            if status == STATUS_PENDING and os.path.lexists(original):
                # The app stopped before this file was moved; nothing to undo.
                entry["status"] = STATUS_NOT_MOVED
                _try_save_log(log_path, log, report.errors)
                continue
            report.errors.append(
                ScanError(original, f"Not restored: not found in the review folder ({moved_to})")
            )
            continue

        if os.path.lexists(original):
            report.errors.append(
                ScanError(
                    original,
                    "Not restored: a file already exists at the original location. "
                    f"The duplicate is still at {moved_to}",
                )
            )
            continue

        try:
            os.makedirs(os.path.dirname(original), exist_ok=True)
            os.rename(moved_to, original)
        except OSError as exc:
            report.errors.append(ScanError(original, f"Not restored: {_describe(exc)}"))
            continue

        entry["status"] = STATUS_RESTORED
        entry["restored_at"] = _now_iso()
        _try_save_log(log_path, log, report.errors)
        report.restored.append(original)

    return report


# --- Undo log helpers ---------------------------------------------------------


def _new_log(session_dir: str) -> dict:
    return {
        "app": "dupe-finder",
        "format_version": LOG_FORMAT_VERSION,
        "session": os.path.basename(session_dir),
        "created": _now_iso(),
        "review_folder": session_dir,
        "moves": [],
    }


def _save_log(path: str, log: dict) -> None:
    """Save the log safely: write a temporary file, then swap it in.

    The swap is a single step, so the log on disk is always either the old
    version or the new one, never half-written.
    """
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(log, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _try_save_log(path: str, log: dict, errors: list[ScanError]) -> None:
    try:
        _save_log(path, log)
    except OSError as exc:
        errors.append(ScanError(path, f"Could not update the undo log ({_describe(exc)})"))


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")

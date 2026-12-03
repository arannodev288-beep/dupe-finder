"""Tests for moving duplicates to the review folder and undoing it.

Every test works inside its own temporary folder (pytest's ``tmp_path``).
No real user files are touched.
"""

import errno
import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from dupefinder import review, scanner
from dupefinder.review import apply_moves, plan_moves, undo_session
from dupefinder.scanner import find_duplicates

FIXED_NOW = datetime(2026, 12, 3, 14, 30, 5)
STAMP = "2026-12-03_143005"

OLD = 1_000_000_000  # modified times, so the kept copy is predictable
NEW = 1_700_000_000


def make_file(path, content=b"hello", modified=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if modified is not None:
        os.utime(path, (modified, modified))
    return path


@pytest.fixture
def pair(tmp_path):
    """An original (older, kept) and a duplicate (newer) in a scanned folder."""
    root = tmp_path / "scan"
    keep = make_file(root / "original.txt", b"same bytes", modified=OLD)
    dup = make_file(root / "sub" / "copy.txt", b"same bytes", modified=NEW)
    return root, keep, dup


def scan_and_plan(*roots):
    result = find_duplicates(roots)
    return plan_moves(result, roots, now=FIXED_NOW)


def read_log(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def session_dir(root, stamp=STAMP):
    return root / review.REVIEW_DIR_NAME / stamp


# --- Planning -----------------------------------------------------------------


def test_plan_changes_nothing(pair):
    root, keep, dup = pair

    plan = scan_and_plan(root)

    assert len(plan.moves) == 1
    assert keep.exists() and dup.exists()
    assert not (root / review.REVIEW_DIR_NAME).exists()


def test_plan_keeps_original_folder_path(pair):
    root, keep, dup = pair

    move = scan_and_plan(root).moves[0]

    assert move.source.path == str(dup)
    assert move.keep.path == str(keep)
    assert move.destination == str(session_dir(root) / "files" / "sub" / "copy.txt")


def test_plan_picks_a_new_run_folder_if_one_exists(pair):
    root, _, _ = pair
    session_dir(root).mkdir(parents=True)  # an earlier run at the same second

    move = scan_and_plan(root).moves[0]

    assert move.session_dir == str(session_dir(root, STAMP + "_2"))


def test_each_scanned_folder_gets_its_own_review_folder(tmp_path):
    a = tmp_path / "A"
    b = tmp_path / "B"
    make_file(a / "x.txt", b"same", modified=OLD)
    make_file(a / "x copy.txt", b"same", modified=NEW)
    make_file(b / "y.txt", b"other", modified=OLD)
    make_file(b / "y copy.txt", b"other", modified=NEW)

    plan = scan_and_plan(a, b)
    report = apply_moves(plan.moves)

    assert report.errors == []
    assert (session_dir(a) / "files" / "x copy.txt").exists()
    assert (session_dir(b) / "files" / "y copy.txt").exists()
    assert len(report.log_paths) == 2


def test_overlapping_folders_use_the_outer_review_folder(pair):
    root, _, _ = pair

    result = find_duplicates([root, root / "sub"])
    move = plan_moves(result, [root / "sub", root], now=FIXED_NOW).moves[0]

    assert move.session_dir == str(session_dir(root))


def test_plan_reports_file_outside_scanned_folders(pair, tmp_path):
    root, _, dup = pair
    result = find_duplicates([root])

    plan = plan_moves(result, [tmp_path / "somewhere_else"], now=FIXED_NOW)

    assert plan.moves == []
    assert [e.path for e in plan.errors] == [str(dup)]


# --- Moving -------------------------------------------------------------------


def test_moves_duplicate_and_leaves_kept_copy(pair):
    root, keep, dup = pair
    plan = scan_and_plan(root)

    report = apply_moves(plan.moves)

    dest = session_dir(root) / "files" / "sub" / "copy.txt"
    assert report.errors == []
    assert len(report.moved) == 1
    assert not dup.exists()
    assert dest.read_bytes() == b"same bytes"
    assert keep.read_bytes() == b"same bytes"


def test_writes_json_undo_log(pair):
    root, keep, dup = pair

    report = apply_moves(scan_and_plan(root).moves)

    log_path = session_dir(root) / "undo_log.json"
    assert report.log_paths == [str(log_path)]
    log = read_log(log_path)
    assert log["app"] == "dupe-finder"
    assert log["session"] == STAMP
    [entry] = log["moves"]
    assert entry["original"] == str(dup)
    assert entry["moved_to"] == str(session_dir(root) / "files" / "sub" / "copy.txt")
    assert entry["kept_copy"] == str(keep)
    assert entry["status"] == "moved"
    assert entry["size"] == len(b"same bytes")
    assert len(entry["sha256"]) == 64


def test_only_approved_moves_happen(tmp_path):
    root = tmp_path / "scan"
    make_file(root / "a.txt", b"one", modified=OLD)
    a2 = make_file(root / "a2.txt", b"one", modified=NEW)
    make_file(root / "b.txt", b"two!", modified=OLD)
    b2 = make_file(root / "b2.txt", b"two!", modified=NEW)
    plan = scan_and_plan(root)

    approved = [m for m in plan.moves if m.source.path == str(a2)]
    apply_moves(approved)

    assert not a2.exists()
    assert b2.exists()


def test_moved_files_are_not_found_by_the_next_scan(pair):
    root, _, _ = pair
    apply_moves(scan_and_plan(root).moves)

    assert find_duplicates([root]).groups == []


def test_log_is_saved_after_every_move(tmp_path, monkeypatch):
    root = tmp_path / "scan"
    for i in range(3):
        make_file(root / f"f{i}.txt", b"triplet", modified=OLD + i)
    plan = scan_and_plan(root)

    saved_statuses = []
    real_save = review._save_log

    def spy(path, log):
        real_save(path, log)
        saved_statuses.append([e["status"] for e in read_log(path)["moves"]])

    monkeypatch.setattr(review, "_save_log", spy)
    apply_moves(plan.moves)

    # Two duplicates: each is saved as "pending" before moving, then as "moved".
    assert saved_statuses == [
        ["pending"],
        ["moved"],
        ["moved", "pending"],
        ["moved", "moved"],
    ]


# --- Re-checking each file before moving --------------------------------------


def test_skips_duplicate_whose_size_changed(pair):
    root, _, dup = pair
    plan = scan_and_plan(root)
    dup.write_bytes(b"now longer than before")

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert "changed size" in report.errors[0].message
    assert dup.exists()


def test_skips_duplicate_whose_modified_time_changed(pair):
    root, _, dup = pair
    plan = scan_and_plan(root)
    os.utime(dup, (NEW + 60, NEW + 60))

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert "modified since the scan" in report.errors[0].message
    assert dup.exists()


def test_skips_duplicate_whose_contents_changed_secretly(pair):
    # Same size and same modified time, but different bytes: only the
    # re-hash can catch this.
    root, _, dup = pair
    plan = scan_and_plan(root)
    make_file(dup, b"SAME BYTES", modified=NEW)

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert "different contents" in report.errors[0].message
    assert dup.exists()


def test_skips_duplicate_that_disappeared(pair):
    root, _, dup = pair
    plan = scan_and_plan(root)
    dup.unlink()

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert "no longer exists" in report.errors[0].message


def test_skips_group_when_kept_copy_is_missing(pair):
    root, keep, dup = pair
    plan = scan_and_plan(root)
    keep.unlink()

    report = apply_moves(plan.moves)

    # Moving the duplicate now would leave no copy at all.
    assert report.moved == []
    assert dup.exists()
    assert "copy being kept" in report.errors[0].message


def test_skips_group_when_kept_copy_contents_changed(pair):
    root, keep, dup = pair
    plan = scan_and_plan(root)
    make_file(keep, b"SAME BYTES", modified=OLD)

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert dup.exists()
    assert "copy being kept" in report.errors[0].message


def test_skips_file_that_cannot_be_read(pair, monkeypatch):
    root, _, dup = pair
    plan = scan_and_plan(root)
    real_hash = scanner.hash_file

    def fake_hash(path):
        if path == str(dup):
            raise PermissionError(13, "Permission denied", path)
        return real_hash(path)

    monkeypatch.setattr(scanner, "hash_file", fake_hash)

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert "could not be read (Permission denied)" in report.errors[0].message
    assert dup.exists()


def test_never_moves_the_kept_copy_itself(pair):
    root, keep, _ = pair
    move = scan_and_plan(root).moves[0]
    bad = review.PlannedMove(move.keep, move.destination, move.keep, move.sha256, move.session_dir)

    report = apply_moves([bad])

    assert report.moved == []
    assert keep.exists()


# --- Never overwriting --------------------------------------------------------


def test_never_overwrites_something_at_the_destination(pair):
    root, _, dup = pair
    move = scan_and_plan(root).moves[0]
    make_file(Path(move.destination), b"already here")

    report = apply_moves([move])

    assert report.moved == []
    assert "already exists" in report.errors[0].message
    assert dup.exists()
    assert open(move.destination, "rb").read() == b"already here"


# --- Same drive only ----------------------------------------------------------


def test_refuses_move_to_another_drive(pair, monkeypatch):
    root, _, dup = pair
    plan = scan_and_plan(root)
    monkeypatch.setattr(review, "_same_drive", lambda src, dest: False)

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert "different drive" in report.errors[0].message
    assert dup.exists()


def test_failed_rename_is_reported_and_logged(pair, monkeypatch):
    # If the operating system refuses the rename (for example because it
    # would cross drives), the file stays put and the log says "failed".
    root, _, dup = pair
    plan = scan_and_plan(root)

    def refuse(src, dst):
        raise OSError(errno.EXDEV, "Cross-device link")

    monkeypatch.setattr(review.os, "rename", refuse)

    report = apply_moves(plan.moves)

    assert report.moved == []
    assert report.errors[0].message.startswith("Not moved")
    assert dup.exists()
    assert read_log(report.log_paths[0])["moves"][0]["status"] == "failed"


# --- Undo ---------------------------------------------------------------------


def test_undo_puts_everything_back(tmp_path):
    root = tmp_path / "scan"
    files = {
        "a.txt": make_file(root / "a.txt", b"alpha", modified=OLD),
        "deep/a.txt": make_file(root / "deep" / "er" / "a.txt", b"alpha", modified=NEW),
        "b.txt": make_file(root / "b.txt", b"beta!", modified=OLD),
        "b2.txt": make_file(root / "b2.txt", b"beta!", modified=NEW),
    }
    report = apply_moves(scan_and_plan(root).moves)
    assert len(report.moved) == 2

    undo = undo_session(report.log_paths[0])

    assert undo.errors == []
    assert len(undo.restored) == 2
    for path in files.values():
        assert path.exists()
    statuses = {e["status"] for e in read_log(report.log_paths[0])["moves"]}
    assert statuses == {"restored"}


def test_undo_twice_is_harmless(pair):
    root, _, dup = pair
    report = apply_moves(scan_and_plan(root).moves)

    undo_session(report.log_paths[0])
    second = undo_session(report.log_paths[0])

    assert second.restored == []
    assert second.errors == []
    assert dup.exists()


def test_undo_never_overwrites_a_new_file(pair):
    root, _, dup = pair
    report = apply_moves(scan_and_plan(root).moves)
    make_file(dup, b"a brand new file the user made later")

    undo = undo_session(report.log_paths[0])

    assert undo.restored == []
    assert "already exists at the original location" in undo.errors[0].message
    assert dup.read_bytes() == b"a brand new file the user made later"
    moved = session_dir(root) / "files" / "sub" / "copy.txt"
    assert moved.read_bytes() == b"same bytes"


def test_undo_reports_file_missing_from_review_folder(pair):
    root, _, dup = pair
    report = apply_moves(scan_and_plan(root).moves)
    (session_dir(root) / "files" / "sub" / "copy.txt").unlink()

    undo = undo_session(report.log_paths[0])

    assert undo.restored == []
    assert "not found in the review folder" in undo.errors[0].message


def test_undo_reports_damaged_log(tmp_path):
    log = tmp_path / "undo_log.json"
    log.write_text("{ this is not json", encoding="utf-8")

    undo = undo_session(log)

    assert undo.restored == []
    assert "damaged" in undo.errors[0].message


def test_crash_part_way_leaves_an_accurate_log(tmp_path, monkeypatch):
    # Pretend the app stops (crash, power cut) during the second move.
    root = tmp_path / "scan"
    first_keep = make_file(root / "a.txt", b"alpha", modified=OLD)
    first_dup = make_file(root / "a2.txt", b"alpha", modified=NEW)
    make_file(root / "b.txt", b"beta!", modified=OLD)
    second_dup = make_file(root / "b2.txt", b"beta!", modified=NEW)
    plan = scan_and_plan(root)
    moves = sorted(plan.moves, key=lambda m: m.source.path)  # a2 first, then b2

    real_rename = os.rename
    calls = []

    def rename_then_crash(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise KeyboardInterrupt("simulated crash")
        return real_rename(src, dst)

    monkeypatch.setattr(review.os, "rename", rename_then_crash)
    with pytest.raises(KeyboardInterrupt):
        apply_moves(moves)
    monkeypatch.undo()

    log_path = session_dir(root) / "undo_log.json"
    statuses = [e["status"] for e in read_log(log_path)["moves"]]
    assert statuses == ["moved", "pending"]
    assert not first_dup.exists()
    assert second_dup.exists()

    undo = undo_session(log_path)

    assert undo.errors == []
    assert undo.restored == [str(first_dup)]
    assert first_dup.exists() and first_keep.exists() and second_dup.exists()
    statuses = [e["status"] for e in read_log(log_path)["moves"]]
    assert statuses == ["restored", "not_moved"]

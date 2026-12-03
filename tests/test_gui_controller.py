"""Tests for the window's logic (controller) and its plain-language messages.

No window is opened here. Every test uses its own temporary folder
(pytest's ``tmp_path``); no real user folders are touched.
"""

import os
from pathlib import Path

import pytest

from dupefinder import review, scanner
from dupefinder.review import MoveReport, UndoReport
from dupefinder.scanner import ScanError, ScanResult
from dupefinder_gui import messages
from dupefinder_gui.controller import AppController

OLD = 1_000_000_000
NEW = 1_700_000_000


def make_file(path, content=b"hello", modified=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if modified is not None:
        os.utime(path, (modified, modified))
    return path


@pytest.fixture
def folder(tmp_path):
    """A scanned folder with two duplicate groups.

    Group "photo": keep photo.jpg, duplicates photo copy.jpg and backup/photo.jpg
    Group "notes": keep notes.txt, duplicate old/notes.txt
    """
    root = tmp_path / "scan"
    files = {
        "photo": make_file(root / "photo.jpg", b"P" * 300, modified=OLD),
        "photo_copy": make_file(root / "photo copy.jpg", b"P" * 300, modified=NEW),
        "photo_backup": make_file(root / "backup" / "photo.jpg", b"P" * 300, modified=NEW + 1),
        "notes": make_file(root / "notes.txt", b"N" * 50, modified=OLD),
        "notes_old": make_file(root / "old" / "notes.txt", b"N" * 50, modified=NEW),
        "unique": make_file(root / "unique.txt", b"only one of me"),
    }
    return root, files


@pytest.fixture
def app(folder):
    root, _ = folder
    c = AppController()
    c.add_folder(str(root))
    c.scan_now()
    c.take_messages()
    return c


def all_messages(c):
    return "\n".join(c.take_messages())


# --- Folders ------------------------------------------------------------------


def test_add_folder_accepts_folders_once(tmp_path):
    c = AppController()
    a = tmp_path / "a"
    a.mkdir()

    assert c.add_folder(str(a)) is True
    assert c.add_folder(str(a)) is False
    assert c.add_folder(str(a).upper()) is False  # same folder on Windows
    assert c.folders == [str(a)]
    assert "already in the list" in all_messages(c)


def test_add_folder_refuses_missing_folder_and_files(tmp_path):
    c = AppController()
    f = make_file(tmp_path / "file.txt")

    assert c.add_folder(str(tmp_path / "nope")) is False
    assert c.add_folder(str(f)) is False
    assert c.folders == []


def test_remove_folder(tmp_path):
    c = AppController()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    c.add_folder(str(tmp_path / "a"))
    c.add_folder(str(tmp_path / "b"))

    c.remove_folder(str(tmp_path / "a"))

    assert c.folders == [str(tmp_path / "b")]


def test_scan_without_folders_is_refused():
    with pytest.raises(ValueError):
        AppController().scan_now()


def test_changing_folders_clears_old_results(app, tmp_path):
    (tmp_path / "another").mkdir()

    app.add_folder(str(tmp_path / "another"))

    assert app.scan is None
    assert app.groups == []
    assert "Scan again" in all_messages(app)


def test_changing_keep_mode_clears_old_results(app):
    app.set_keep_mode("newest")

    assert app.scan is None


def test_unknown_keep_mode_is_refused():
    with pytest.raises(ValueError):
        AppController().set_keep_mode("biggest")


# --- Scanning -----------------------------------------------------------------


def test_scan_shows_groups_with_kept_and_moved_copies(app, folder):
    _, f = folder
    by_keep = {g.keep.path: g for g in app.groups}

    assert set(by_keep) == {str(f["photo"]), str(f["notes"])}
    assert {d.path for d in by_keep[str(f["photo"])].duplicates} == {
        str(f["photo_copy"]),
        str(f["photo_backup"]),
    }
    assert [d.path for d in by_keep[str(f["notes"])].duplicates] == [str(f["notes_old"])]


def test_scan_reports_a_summary(folder):
    root, _ = folder
    c = AppController()
    c.add_folder(str(root))

    c.scan_now()

    assert "found 3 duplicates in 2 groups" in all_messages(c)


def test_keep_newest_changes_which_copy_is_kept(folder):
    root, f = folder
    c = AppController()
    c.add_folder(str(root))
    c.set_keep_mode("newest")

    c.scan_now()

    keeps = {g.keep.path for g in c.groups}
    assert str(f["photo_backup"]) in keeps
    assert str(f["notes_old"]) in keeps


def test_scan_problems_are_reported_in_plain_language(folder, monkeypatch):
    root, f = folder
    real_hash = scanner.hash_file

    def fake_hash(path):
        if path == str(f["notes_old"]):
            raise PermissionError(13, "Permission denied", path)
        return real_hash(path)

    monkeypatch.setattr(scanner, "hash_file", fake_hash)
    c = AppController()
    c.add_folder(str(root))

    c.scan_now()

    text = all_messages(c)
    assert "Windows did not allow reading notes.txt" in text
    assert "left out of the scan" in text


def test_run_scan_does_not_change_the_controller(folder):
    # The window runs this part on a background thread, so it must not
    # touch the controller's state.
    root, _ = folder
    c = AppController()
    c.add_folder(str(root))

    output = c.run_scan()

    assert c.scan is None
    assert len(output.result.groups) == 2


# --- Ticking ------------------------------------------------------------------


def test_every_duplicate_starts_ticked(app):
    assert app.ticked_count() == (3, 300 + 300 + 50)


def test_untick_and_retick(app, folder):
    _, f = folder

    app.set_ticked(str(f["photo_copy"]), False)
    assert not app.is_ticked(str(f["photo_copy"]))
    assert app.ticked_count() == (2, 350)

    assert app.toggle(str(f["photo_copy"])) is True
    assert app.ticked_count() == (3, 650)


def test_kept_copy_cannot_be_ticked(app, folder):
    _, f = folder

    assert not app.is_ticked(str(f["photo"]))
    with pytest.raises(ValueError):
        app.set_ticked(str(f["photo"]), True)


def test_files_that_are_not_duplicates_cannot_be_ticked(app, folder):
    _, f = folder
    with pytest.raises(ValueError):
        app.toggle(str(f["unique"]))


# --- Preview ------------------------------------------------------------------


def test_preview_lists_only_ticked_files_and_moves_nothing(app, folder):
    root, f = folder
    app.set_ticked(str(f["notes_old"]), False)

    preview = app.preview()

    assert {m.source.path for m in preview.moves} == {
        str(f["photo_copy"]),
        str(f["photo_backup"]),
    }
    assert preview.total_bytes == 600
    for path in f.values():
        assert path.exists()
    assert not (root / review.REVIEW_DIR_NAME).exists()


def test_preview_shows_real_destinations(app, folder):
    root, f = folder

    preview = app.preview()

    dest = {m.source.path: m.destination for m in preview.moves}
    expected_tail = os.path.join("files", "backup", "photo.jpg")
    assert dest[str(f["photo_backup"])].startswith(str(root / review.REVIEW_DIR_NAME))
    assert dest[str(f["photo_backup"])].endswith(expected_tail)


def test_preview_before_any_scan_is_empty():
    assert AppController().preview().moves == []


# --- Move ---------------------------------------------------------------------


def test_move_moves_exactly_the_previewed_files(app, folder):
    _, f = folder
    app.set_ticked(str(f["photo_backup"]), False)
    preview = app.preview()

    report = app.move(preview)

    assert len(report.moved) == 2
    assert not f["photo_copy"].exists()
    assert not f["notes_old"].exists()
    assert f["photo_backup"].exists()  # unticked, so it stayed
    assert f["photo"].exists() and f["notes"].exists()  # kept copies stayed
    for m in preview.moves:
        assert Path(m.destination).exists()


def test_move_reports_and_clears_list(app):
    app.move(app.preview())

    text = all_messages(app)
    assert "Moved 3 files to the review folder" in text
    assert "Scan again" in text
    assert app.scan is None
    assert app.can_undo


def test_skipped_file_gets_plain_language_message(app, folder):
    _, f = folder
    preview = app.preview()
    f["notes_old"].write_bytes(b"changed after the scan, different size")

    report = app.move(preview)

    assert len(report.moved) == 2
    text = all_messages(app)
    assert "notes.txt was not moved because it has changed size since the scan" in text
    assert "Scan again to check it" in text


def test_move_with_nothing_moved_does_not_enable_undo(app, folder):
    _, f = folder
    preview = app.preview()
    for key in ("photo_copy", "photo_backup", "notes_old"):
        f[key].unlink()

    report = app.move(preview)

    assert report.moved == []
    assert not app.can_undo


# --- Undo ---------------------------------------------------------------------


def test_undo_restores_the_most_recent_move(app, folder):
    root, f = folder
    before = {k: p.read_bytes() for k, p in f.items()}
    app.move(app.preview())
    app.take_messages()

    reports = app.undo_last_move()

    assert sum(len(r.restored) for r in reports) == 3
    for key, path in f.items():
        assert path.read_bytes() == before[key]
    assert "Put back 3 files" in all_messages(app)
    assert not app.can_undo


def test_undo_only_covers_the_latest_move(app, folder):
    root, f = folder
    # First move: only photo copy.jpg.
    for key in ("photo_backup", "notes_old"):
        app.set_ticked(str(f[key]), False)
    app.move(app.preview())
    # Second move: the rest.
    app.scan_now()
    app.move(app.preview())

    app.undo_last_move()

    assert f["photo_backup"].exists() and f["notes_old"].exists()
    assert not f["photo_copy"].exists()  # from the first move; still in review


def test_undo_with_nothing_to_undo():
    c = AppController()

    assert c.undo_last_move() == []
    assert "no move to undo" in all_messages(c)


def test_undo_problem_gets_plain_language_message(app, folder):
    _, f = folder
    app.move(app.preview())
    make_file(f["notes_old"], b"a new file the user made later")
    app.take_messages()

    app.undo_last_move()

    text = all_messages(app)
    assert "Put back 2 files" in text
    assert "notes.txt was not put back because a different file is now in its place" in text
    assert f["notes_old"].read_bytes() == b"a new file the user made later"


# --- Messages -----------------------------------------------------------------


@pytest.mark.parametrize(
    "num_bytes, text",
    [(0, "0 bytes"), (1, "1 byte"), (1023, "1023 bytes"), (1536, "1.5 KB"),
     (5 * 1024 * 1024, "5.0 MB"), (3 * 1024**3, "3.0 GB")],
)
def test_format_size(num_bytes, text):
    assert messages.format_size(num_bytes) == text


def test_scan_summary_with_no_duplicates():
    text = messages.scan_summary(ScanResult(files_scanned=1))
    assert text == "Scan finished. Checked 1 file; no duplicates found."


ENGINE_MOVE_ERRORS = [
    ("Skipped: this file no longer exists", "may have been moved or deleted"),
    ("Skipped: this file has changed size since the scan", "Scan again"),
    ("Skipped: this file has been modified since the scan", "Scan again"),
    ("Skipped: this file has different contents than at scan time", "Scan again"),
    ("Skipped: this file could not be read (Permission denied)", "could not be read"),
    ("Skipped: the copy being kept (C:\\x\\keep.txt) no longer exists", "no copy at all"),
    ("Skipped: this is the copy being kept", "is the copy being kept"),
    ("Skipped: something already exists at C:\\r\\a.txt", "Nothing was overwritten"),
    ("Skipped: the review folder is on a different drive", "same drive"),
    ("Skipped: could not prepare the review folder (Permission denied)", "could not be created"),
    ("Skipped: could not check the drive (Permission denied)", "drive could not be checked"),
    ("Not moved: Permission denied", "still in its original place"),
    ("Could not update the undo log (Permission denied)", "check the review folder"),
]


@pytest.mark.parametrize("engine_text, expected", ENGINE_MOVE_ERRORS)
def test_every_move_error_is_explained(engine_text, expected):
    text = messages.explain_move_error(ScanError("C:\\data\\a.txt", engine_text))

    assert expected in text
    assert not text.startswith("a.txt: ")  # not the generic fallback
    assert "C:\\data\\a.txt" in text


def test_keep_copy_message_names_the_kept_file():
    text = messages.explain_move_error(
        ScanError("C:\\d\\dup.txt", "Skipped: the copy being kept (C:\\x\\keep.txt) no longer exists")
    )
    assert text.startswith("dup.txt was not moved because the copy being kept (keep.txt) no longer exists.")


@pytest.mark.parametrize(
    "engine_text, expected",
    [
        ("Not restored: a file already exists at the original location. "
         "The duplicate is still at C:\\r\\a.txt", "still at C:\\r\\a.txt"),
        ("Not restored: not found in the review folder (C:\\r\\a.txt)", "no longer in the review folder"),
        ("Not restored: Permission denied", "could not be put back"),
        ("Could not read the undo log (the file is damaged)", "nothing was put back"),
        ("Could not update the undo log (Permission denied)", "could not be updated"),
    ],
)
def test_every_undo_error_is_explained(engine_text, expected):
    text = messages.explain_undo_error(ScanError("C:\\data\\a.txt", engine_text))

    assert expected in text
    assert not text.startswith("a.txt: ")


@pytest.mark.parametrize(
    "engine_text, expected",
    [
        ("Folder not found", "was not found"),
        ("Permission denied", "Windows did not allow reading"),
        ("File not found (it may have been moved or deleted during the scan)", "disappeared"),
        ("Not inside any of the scanned folders", "will not be moved"),
    ],
)
def test_every_scan_error_is_explained(engine_text, expected):
    assert expected in messages.explain_scan_error(ScanError("C:\\data\\a.txt", engine_text))


def test_real_engine_errors_are_all_recognised(folder, monkeypatch):
    """Produce real errors from the engine and check none fall through to
    the generic fallback, so the messages stay in step with the engine."""
    root, f = folder
    c = AppController()
    c.add_folder(str(root))
    c.scan_now()
    preview = c.preview()
    f["photo_copy"].unlink()  # no longer exists
    make_file(f["notes_old"], b"M" * 50, modified=NEW)  # same size/time, new contents
    report = review.apply_moves(preview.moves)

    assert len(report.errors) == 2
    for error in report.errors:
        assert not messages.explain_move_error(error).startswith(os.path.basename(error.path) + ": ")


def test_summaries_count_correctly():
    move = MoveReport(moved=[object()], errors=[ScanError("p", "x")])
    assert messages.move_summary(move) == (
        "Moved 1 file to the review folder. 1 problem (see below). "
        "Use 'Undo last move' to put them back."
    )
    undo = [UndoReport(restored=["a", "b"], errors=[])]
    assert messages.undo_summary(undo) == "Put back 2 files where they came from."

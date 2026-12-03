"""Tests for the scanning engine.

Every test builds its own small set of files inside a temporary folder
(pytest's ``tmp_path``), which is deleted afterwards. No real user files
are touched.
"""

import os
import sys

import pytest

from dupefinder import scanner
from dupefinder.scanner import find_duplicates


def make_file(path, content=b"hello", modified=None):
    """Create a file (and its parent folders), optionally setting its time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if modified is not None:
        os.utime(path, (modified, modified))
    return path


def all_paths(result):
    """Every file path that appears in any group, kept or duplicate."""
    paths = set()
    for group in result.groups:
        paths.add(group.keep.path)
        paths.update(f.path for f in group.duplicates)
    return paths


# --- Finding duplicates -----------------------------------------------------


def test_finds_identical_files(tmp_path):
    a = make_file(tmp_path / "a.txt", b"same content")
    b = make_file(tmp_path / "sub" / "deeper" / "b.txt", b"same content")
    make_file(tmp_path / "c.txt", b"diff content")  # same size, different bytes
    make_file(tmp_path / "d.txt", b"unique size, never hashed")

    result = find_duplicates([tmp_path])

    assert len(result.groups) == 1
    group = result.groups[0]
    assert {group.keep.path, *(f.path for f in group.duplicates)} == {str(a), str(b)}
    assert group.size == len(b"same content")
    assert group.wasted_bytes == len(b"same content")
    assert result.files_scanned == 4
    assert result.errors == []


def test_groups_three_copies_together(tmp_path):
    for name in ("one.bin", "two.bin", "three.bin"):
        make_file(tmp_path / name, b"x" * 100)

    result = find_duplicates([tmp_path])

    assert len(result.groups) == 1
    assert len(result.groups[0].duplicates) == 2
    assert result.duplicate_count == 2
    assert result.wasted_bytes == 200


def test_finds_duplicates_across_several_folders(tmp_path):
    a = make_file(tmp_path / "photos" / "cat.jpg", b"meow")
    b = make_file(tmp_path / "backup" / "cat copy.jpg", b"meow")

    result = find_duplicates([tmp_path / "photos", tmp_path / "backup"])

    assert all_paths(result) == {str(a), str(b)}


def test_overlapping_folders_do_not_count_a_file_twice(tmp_path):
    # Scanning a folder and its own subfolder must not make a file look like
    # a duplicate of itself. Otherwise a later "remove duplicates" step could
    # remove the only copy.
    make_file(tmp_path / "sub" / "only_copy.txt", b"precious")

    result = find_duplicates([tmp_path, tmp_path / "sub"])

    assert result.groups == []
    assert result.files_scanned == 1


def test_only_same_size_files_are_hashed(tmp_path, monkeypatch):
    make_file(tmp_path / "a.txt", b"1234")
    make_file(tmp_path / "b.txt", b"1234")
    make_file(tmp_path / "lonely.txt", b"a different size")

    hashed = []
    real_hash = scanner.hash_file
    monkeypatch.setattr(scanner, "hash_file", lambda p: hashed.append(p) or real_hash(p))

    find_duplicates([tmp_path])

    assert sorted(os.path.basename(p) for p in hashed) == ["a.txt", "b.txt"]


def test_scan_never_changes_files(tmp_path):
    files = [
        make_file(tmp_path / "a.txt", b"dup"),
        make_file(tmp_path / "b.txt", b"dup"),
    ]

    find_duplicates([tmp_path])

    for f in files:
        assert f.exists()
        assert f.read_bytes() == b"dup"


# --- Keeping oldest vs newest ------------------------------------------------


@pytest.fixture
def three_ages(tmp_path):
    """Three identical files with different modified times."""
    return {
        "old": make_file(tmp_path / "old.txt", b"data", modified=1_000_000_000),
        "middle": make_file(tmp_path / "middle.txt", b"data", modified=1_500_000_000),
        "new": make_file(tmp_path / "new.txt", b"data", modified=1_700_000_000),
    }


def test_keeps_oldest_by_default(tmp_path, three_ages):
    group = find_duplicates([tmp_path]).groups[0]

    assert group.keep.path == str(three_ages["old"])
    assert {f.path for f in group.duplicates} == {
        str(three_ages["middle"]),
        str(three_ages["new"]),
    }


def test_keeps_newest_when_requested(tmp_path, three_ages):
    group = find_duplicates([tmp_path], keep="newest").groups[0]

    assert group.keep.path == str(three_ages["new"])
    assert {f.path for f in group.duplicates} == {
        str(three_ages["old"]),
        str(three_ages["middle"]),
    }


def test_same_time_is_broken_by_path_so_results_are_stable(tmp_path):
    make_file(tmp_path / "b.txt", b"data", modified=1_000_000_000)
    make_file(tmp_path / "a.txt", b"data", modified=1_000_000_000)

    group = find_duplicates([tmp_path]).groups[0]

    assert os.path.basename(group.keep.path) == "a.txt"


def test_rejects_unknown_keep_option(tmp_path):
    with pytest.raises(ValueError):
        find_duplicates([tmp_path], keep="biggest")


# --- Skipping excluded folders ----------------------------------------------


@pytest.mark.parametrize(
    "folder_name",
    [
        "AppData",
        "Library",
        "OneDrive",
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
        "$RECYCLE.BIN",
        "Duplicates_Review",
        ".hidden",  # any folder starting with a dot
        "appdata",  # matching ignores upper/lower case, like Windows does
    ],
)
def test_skips_excluded_folders(tmp_path, folder_name):
    make_file(tmp_path / "keep_me.txt", b"twin")
    make_file(tmp_path / folder_name / "inside.txt", b"twin")
    make_file(tmp_path / folder_name / "nested" / "deep.txt", b"twin")

    result = find_duplicates([tmp_path])

    assert result.groups == []
    assert result.files_scanned == 1


def test_does_not_skip_folders_that_only_contain_an_excluded_word(tmp_path):
    a = make_file(tmp_path / "MyLibrary" / "a.txt", b"twin")
    b = make_file(tmp_path / "OneDrive notes" / "b.txt", b"twin")

    result = find_duplicates([tmp_path])

    assert all_paths(result) == {str(a), str(b)}


# --- Skipping empty files ----------------------------------------------------


def test_skips_empty_files(tmp_path):
    make_file(tmp_path / "empty1.txt", b"")
    make_file(tmp_path / "empty2.txt", b"")
    make_file(tmp_path / "sub" / "empty3.txt", b"")

    result = find_duplicates([tmp_path])

    assert result.groups == []
    assert result.files_scanned == 0


# --- Skipping symbolic links -------------------------------------------------


def _symlink_or_skip(link, target, is_dir=False):
    """Create a symlink, or skip the test if this computer doesn't allow it.

    On Windows, creating symlinks needs Developer Mode or admin rights.
    """
    try:
        os.symlink(target, link, target_is_directory=is_dir)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create symlinks here: {exc}")


def test_skips_symlinked_files(tmp_path):
    real = make_file(tmp_path / "real.txt", b"content")
    _symlink_or_skip(tmp_path / "link.txt", real)

    result = find_duplicates([tmp_path])

    assert result.groups == []
    assert result.files_scanned == 1


def test_skips_symlinked_folders(tmp_path):
    make_file(tmp_path / "real_dir" / "file.txt", b"content")
    _symlink_or_skip(tmp_path / "linked_dir", tmp_path / "real_dir", is_dir=True)

    result = find_duplicates([tmp_path])

    assert result.groups == []
    assert result.files_scanned == 1


@pytest.mark.skipif(sys.platform != "win32", reason="junctions only exist on Windows")
def test_skips_windows_junctions(tmp_path):
    # Junctions are Windows' older kind of folder link. Normal users can
    # create them without special rights, and Windows uses them in user
    # folders (for example "My Music" inside Documents).
    import _winapi

    make_file(tmp_path / "real_dir" / "file.txt", b"content")
    _winapi.CreateJunction(str(tmp_path / "real_dir"), str(tmp_path / "junction"))

    result = find_duplicates([tmp_path])

    assert result.groups == []
    assert result.files_scanned == 1


# --- Handling unreadable files ----------------------------------------------


def test_unreadable_file_is_reported_and_scan_continues(tmp_path, monkeypatch):
    # Windows can't easily make a file unreadable in a test, so we pretend:
    # reading "locked.txt" raises PermissionError, just as it would for a
    # file that is open in another program or owned by another user.
    a = make_file(tmp_path / "a.txt", b"same")
    b = make_file(tmp_path / "b.txt", b"same")
    locked = make_file(tmp_path / "locked.txt", b"same")

    real_hash = scanner.hash_file

    def fake_hash(path):
        if path == str(locked):
            raise PermissionError(13, "Permission denied", path)
        return real_hash(path)

    monkeypatch.setattr(scanner, "hash_file", fake_hash)

    result = find_duplicates([tmp_path])

    assert len(result.errors) == 1
    assert result.errors[0].path == str(locked)
    assert result.errors[0].message == "Permission denied"
    # The readable copies are still found, and the locked one is left out.
    assert all_paths(result) == {str(a), str(b)}


def test_unreadable_file_leaves_group_too_small(tmp_path, monkeypatch):
    make_file(tmp_path / "a.txt", b"same")
    locked = make_file(tmp_path / "locked.txt", b"same")

    real_hash = scanner.hash_file

    def fake_hash(path):
        if path == str(locked):
            raise PermissionError(13, "Permission denied", path)
        return real_hash(path)

    monkeypatch.setattr(scanner, "hash_file", fake_hash)

    result = find_duplicates([tmp_path])

    assert result.groups == []  # one readable copy is not a duplicate
    assert len(result.errors) == 1


def test_unreadable_folder_is_reported_and_scan_continues(tmp_path, monkeypatch):
    a = make_file(tmp_path / "a.txt", b"same")
    b = make_file(tmp_path / "open" / "b.txt", b"same")
    make_file(tmp_path / "private" / "c.txt", b"same")
    private = str(tmp_path / "private")

    real_scandir = os.scandir

    def fake_scandir(path):
        if os.fspath(path) == private:
            raise PermissionError(13, "Permission denied", path)
        return real_scandir(path)

    monkeypatch.setattr(scanner.os, "scandir", fake_scandir)

    result = find_duplicates([tmp_path])

    assert [e.path for e in result.errors] == [private]
    assert all_paths(result) == {str(a), str(b)}


def test_missing_folder_is_reported(tmp_path):
    result = find_duplicates([tmp_path / "does_not_exist"])

    assert result.groups == []
    assert len(result.errors) == 1
    assert result.errors[0].message == "Folder not found"

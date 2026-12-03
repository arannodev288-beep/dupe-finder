"""Small checks that the window opens and shows the controller's state.

The window is hidden while these run. They use temporary folders only, and
they never click Move or Undo (those are covered by test_gui_controller.py).
"""

import os

import pytest

tk = pytest.importorskip("tkinter")

from dupefinder_gui.controller import AppController  # noqa: E402
from dupefinder_gui.window import KEEP, TICKED, UNTICKED, MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def tk_app():
    # Create Tk once for all tests: creating it again and again in one
    # process sometimes fails on Windows.
    try:
        app = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display available for a window: {exc}")
    app.withdraw()
    yield app
    app.destroy()


@pytest.fixture
def root(tk_app):
    """A fresh, hidden window for each test."""
    window = tk.Toplevel(tk_app)
    window.withdraw()
    yield window
    window.destroy()


@pytest.fixture
def scanned_folder(tmp_path):
    folder = tmp_path / "scan"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"same")
    (folder / "b.txt").write_bytes(b"same")
    os.utime(folder / "a.txt", (1_000_000_000, 1_000_000_000))
    os.utime(folder / "b.txt", (1_700_000_000, 1_700_000_000))
    return folder


def rows(window):
    out = []
    for group in window.tree.get_children():
        out.append(group)
        out.extend(window.tree.get_children(group))
    return out


def test_window_opens_empty(root):
    window = MainWindow(root)

    assert window.tree.get_children() == ()
    assert "Add folders" in window.status.cget("text")
    assert window.scan_button.instate(["disabled"])
    assert window.move_button.instate(["disabled"])
    assert window.undo_button.instate(["disabled"])


def test_window_shows_groups_and_ticks(root, scanned_folder):
    app = AppController()
    app.add_folder(str(scanned_folder))
    app.scan_now()

    window = MainWindow(root, app)

    group, keep_row, dup_row = rows(window)
    assert window.tree.item(group, "text").startswith("Group 1")
    assert window.tree.item(keep_row, "text").startswith(KEEP)
    assert window.tree.item(keep_row, "text").endswith("a.txt")
    assert window.tree.item(dup_row, "text").startswith(TICKED)
    assert window.move_button.instate(["!disabled"])
    assert "1 of 1 duplicates ticked" in window.status.cget("text")
    assert "found 1 duplicate" in window.message_box.get("1.0", "end")


def test_clicking_a_duplicate_unticks_it(root, scanned_folder):
    app = AppController()
    app.add_folder(str(scanned_folder))
    app.scan_now()
    window = MainWindow(root, app)
    group, keep_row, dup_row = rows(window)

    window.toggle_row(dup_row)

    assert window.tree.item(dup_row, "text").startswith(UNTICKED)
    assert not app.is_ticked(str(scanned_folder / "b.txt"))
    assert window.move_button.instate(["disabled"])  # nothing ticked any more

    window.toggle_row(keep_row)  # KEEP rows and group rows ignore clicks
    window.toggle_row(group)
    assert window.tree.item(keep_row, "text").startswith(KEEP)

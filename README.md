# dupe-finder

A free, open-source tool that finds and removes duplicate files on your own computer.

- **Private:** files are checked on your machine. Nothing is uploaded.
- **Safe by default:** duplicates are moved to a review folder, not deleted. Every move can be undone.
- **Open source:** MIT licensed.

## Status

Early development. Version one targets Windows first, with macOS to follow.

## How it works

1. Choose the folders to scan.
2. Files are grouped by size, then compared by SHA-256 hash.
3. In each group of identical files, one copy is kept and the rest are marked as duplicates.
4. Duplicates are moved to a review folder. Permanent deletion requires explicit confirmation.

## Running it (from source)

You need Python 3.10 or newer. In PowerShell, from the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m dupefinder_gui
```

In the window:

1. **Add folder…** for each folder you want to check, choose whether to keep the oldest or newest copy, then **Scan**.
2. Each group shows the copy that will be **KEEP**t and the duplicates (☑). Click a duplicate to untick it.
3. **Preview & Move…** lists every file and where it will go. Nothing moves until you click **Move** there.
4. Moved files go to a `Duplicates_Review` folder inside the scanned folder, with an `undo_log.json`.
5. **Undo last move** puts the files from the most recent move back.

## Running the tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

The tests only create and use temporary folders.

## Project layout

- `dupefinder/` – the engine: scanning (`scanner.py`) and moving/undo (`review.py`). No window code.
- `dupefinder_gui/` – the window (`window.py`) and the logic behind it (`controller.py`, `messages.py`).
- `tests/` – automated tests.

## License

MIT. See [LICENSE](LICENSE).

Copyright (c) 2026 Aranna Chandra Dev

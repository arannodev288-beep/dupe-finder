"""Find duplicate files.

How it works, step by step:

1. Walk the chosen folders and list every regular file, skipping excluded
   folders, symbolic links (and Windows junctions) and empty files.
2. Group the files by size. Two files with different sizes can never be
   identical, so any file with a unique size is dropped without reading it.
3. For the remaining files, compute a SHA-256 hash of the contents. Files with
   the same hash are identical.
4. In each group of identical files, pick one copy to keep (the oldest by
   default, or the newest) and mark the rest as duplicates.

This module only reports results. It never deletes or moves files.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Iterator

# Folder names that are never scanned. Compared without regard to upper/lower
# case, because Windows treats "AppData" and "appdata" as the same folder.
EXCLUDED_DIR_NAMES = frozenset(
    name.casefold()
    for name in (
        "AppData",
        "Library",
        "OneDrive",
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
        "$RECYCLE.BIN",
        "Duplicates_Review",
    )
)

KEEP_OLDEST = "oldest"
KEEP_NEWEST = "newest"

# Read files in 1 MiB pieces so large files don't have to fit in memory.
_CHUNK_SIZE = 1024 * 1024

# Windows marks symlinks and junctions with this attribute. (stat has the
# constant on all platforms in Python 3.8+, but only Windows sets it.)
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


@dataclass(frozen=True)
class FileInfo:
    """One file found during the scan."""

    path: str
    size: int
    modified: float  # last-modified time, in seconds since 1970


@dataclass(frozen=True)
class ScanError:
    """A file or folder that could not be read. The scan carries on."""

    path: str
    message: str


@dataclass
class DuplicateGroup:
    """A set of files with identical contents."""

    sha256: str
    size: int
    keep: FileInfo
    duplicates: list[FileInfo]

    @property
    def wasted_bytes(self) -> int:
        """Space that would be freed by removing the duplicates."""
        return self.size * len(self.duplicates)


@dataclass
class ScanResult:
    """Everything a scan found."""

    groups: list[DuplicateGroup] = field(default_factory=list)
    errors: list[ScanError] = field(default_factory=list)
    files_scanned: int = 0

    @property
    def duplicate_count(self) -> int:
        return sum(len(g.duplicates) for g in self.groups)

    @property
    def wasted_bytes(self) -> int:
        return sum(g.wasted_bytes for g in self.groups)


def is_excluded_dir(name: str) -> bool:
    """True if a folder with this name should be skipped."""
    return name.startswith(".") or name.casefold() in EXCLUDED_DIR_NAMES


def _is_link(entry: os.DirEntry) -> bool:
    """True for symbolic links and, on Windows, junctions."""
    if entry.is_symlink():
        return True
    try:
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & _REPARSE_POINT)


def _path_key(path: str) -> str:
    """A normalized form of a path, used to spot the same file seen twice."""
    return os.path.normcase(os.path.realpath(path))


def iter_files(
    folders: Iterable[str | os.PathLike], errors: list[ScanError]
) -> Iterator[FileInfo]:
    """Yield every non-empty regular file under the given folders.

    Problems (missing folders, permission errors) are added to ``errors``
    and the walk continues. Each file is yielded at most once, even when the
    folders overlap (for example ``C:\\Photos`` and ``C:\\Photos\\2024``).
    """
    seen: set[str] = set()
    for folder in folders:
        folder = os.fspath(folder)
        if not os.path.isdir(folder):
            errors.append(ScanError(folder, "Folder not found"))
            continue

        # Walk with an explicit list instead of recursion, so very deep folder
        # trees can't hit Python's recursion limit.
        pending = [folder]
        while pending:
            current = pending.pop()
            try:
                with os.scandir(current) as entries:
                    entries = list(entries)
            except OSError as exc:
                errors.append(ScanError(current, _describe(exc)))
                continue

            for entry in entries:
                try:
                    if _is_link(entry):
                        continue  # never follow links: avoids loops and double counting
                    if entry.is_dir(follow_symlinks=False):
                        if not is_excluded_dir(entry.name):
                            pending.append(entry.path)
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue  # devices, sockets and other special files
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    errors.append(ScanError(entry.path, _describe(exc)))
                    continue

                if info.st_size == 0:
                    continue  # empty files are all "identical"; not useful to report

                key = _path_key(entry.path)
                if key in seen:
                    continue
                seen.add(key)
                yield FileInfo(entry.path, info.st_size, info.st_mtime)


def hash_file(path: str) -> str:
    """Return the SHA-256 hash of a file's contents as a hex string."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def find_duplicates(
    folders: Iterable[str | os.PathLike], keep: str = KEEP_OLDEST
) -> ScanResult:
    """Scan folders and return groups of identical files.

    ``keep`` chooses which copy in each group is kept: ``"oldest"`` (the
    default) or ``"newest"``, by last-modified time. If two copies have the
    same time, the one whose path sorts first alphabetically is kept, so the
    result is always the same for the same files.

    This function only reads files. It never deletes or moves anything.
    """
    if keep not in (KEEP_OLDEST, KEEP_NEWEST):
        raise ValueError(f"keep must be {KEEP_OLDEST!r} or {KEEP_NEWEST!r}, not {keep!r}")

    result = ScanResult()

    # Step 1 and 2: list files and group them by size.
    by_size: dict[int, list[FileInfo]] = defaultdict(list)
    for info in iter_files(folders, result.errors):
        result.files_scanned += 1
        by_size[info.size].append(info)

    # Step 3: hash only files that share their size with another file.
    by_hash: dict[str, list[FileInfo]] = defaultdict(list)
    for size, files in by_size.items():
        if len(files) < 2:
            continue
        for info in files:
            try:
                digest = hash_file(info.path)
            except OSError as exc:
                result.errors.append(ScanError(info.path, _describe(exc)))
                continue
            by_hash[digest].append(info)

    # Step 4: choose which copy to keep in each group.
    for digest, files in by_hash.items():
        if len(files) < 2:
            continue
        ordered = _order_for_keeping(files, keep)
        result.groups.append(
            DuplicateGroup(
                sha256=digest,
                size=ordered[0].size,
                keep=ordered[0],
                duplicates=ordered[1:],
            )
        )

    # Biggest savings first, which is the most useful order to show a person.
    result.groups.sort(key=lambda g: (-g.wasted_bytes, g.keep.path))
    return result


def _order_for_keeping(files: list[FileInfo], keep: str) -> list[FileInfo]:
    """Sort files so the one to keep comes first."""
    if keep == KEEP_NEWEST:
        return sorted(files, key=lambda f: (-f.modified, f.path))
    return sorted(files, key=lambda f: (f.modified, f.path))


def _describe(exc: OSError) -> str:
    """A short, readable explanation of a file-system error."""
    if isinstance(exc, PermissionError):
        return "Permission denied"
    if isinstance(exc, FileNotFoundError):
        return "File not found (it may have been moved or deleted during the scan)"
    return exc.strerror or str(exc)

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

## License

MIT. See [LICENSE](LICENSE).

Copyright (c) 2026 Aranna Chandra Dev

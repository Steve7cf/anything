# Linux file search tool

A personal "everything search" for Linux: index the contents of a folder
tree and search across filenames and file contents with a desktop GUI.
Built with nothing but the Python standard library — `sqlite3`'s FTS5
extension does the heavy lifting for full-text search, and `tkinter` does
the GUI.

## Running it

```bash
python3 main.py
```

If you get `ModuleNotFoundError: No module named 'tkinter'`, install the
system package (it's not a pip package — it's bundled with the Python
interpreter at the OS level):

```bash
sudo apt install python3-tk      # Debian/Ubuntu
sudo dnf install python3-tkinter # Fedora
sudo pacman -S tk                # Arch
```

## How it works

- `db.py` — owns the SQLite database. A small `files` table tracks each
  indexed path's mtime/size so re-indexing can skip unchanged files. An
  FTS5 virtual table (`content_fts`) holds the actual searchable text and
  gives you ranked results (`bm25`) plus highlighted snippets for free.
- `indexer.py` — walks a directory tree, skips noisy folders (`.git`,
  `node_modules`, build/venv dirs, anything hidden), sniffs each file to
  tell text from binary (rather than trusting extensions), and feeds
  content into the index. Re-running indexing on the same folder only
  touches files that actually changed.
- `gui.py` — the tkinter window: pick a folder, hit Index (runs on a
  background thread so the UI doesn't freeze), then type in the search box
  for live, debounced, prefix-matching search across everything indexed so
  far. Double-click a result to open it with your system's default app.
- The index lives at `~/.local/share/linux-search-tool/index.db` by
  default, so it persists between runs — you don't need to re-index every
  time you open the app.

## Known limits (v1)

- Only plain-text and code files are indexed (binary formats like PDF/DOCX
  are skipped, not parsed).
- Files over 5 MB are skipped by default to keep indexing fast.
- Indexing is on-demand (press the button), not automatic/live.

## Ideas to extend it

- **Live indexing**: the `watchdog` package wraps Linux's `inotify` and can
  watch indexed folders for changes, re-indexing automatically instead of
  needing a manual re-scan.
- **More file types**: plug in `pypdf` for PDFs and `python-docx` for Word
  docs — add a dict in `indexer.py` mapping extension to a reader function.
- **Multiple folders**: the indexer already accepts a list of roots; the
  GUI just needs a multi-folder picker instead of a single text field.
- **Better ranking**: FTS5's `bm25()` already ranks by relevance — you
  could weight filename matches higher than body matches by giving the
  `path` column its own weight in `bm25(content_fts, 10.0, 1.0)`.
- **Fuzzy/typo-tolerant search**: FTS5 doesn't do fuzzy matching natively;
  a trigram index or a library like `rapidfuzz` could sit on top for
  "didn't find an exact match, here's what's close" suggestions.

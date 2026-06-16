"""
Filesystem walker that feeds files into the db module's index.

Strategy: walk each root directory, skip noisy/heavy directories (.git,
node_modules, venvs, caches), skip anything over the size cap, sniff each
candidate file for binary content rather than trusting extensions alone (so
a README with no extension still gets indexed, and a .dat binary blob
doesn't crash the reader). Files are only re-read and re-indexed if their
mtime changed since the last run.
"""

import os
import time

import db

SKIP_DIR_NAMES = {
    ".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv",
    "env", ".env", "site-packages", "dist-packages", ".cache", ".cargo",
    ".rustup", "target", "build", "dist", ".idea", ".vscode", ".tox",
    ".mypy_cache", ".pytest_cache",
}

DEFAULT_MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 MB
SNIFF_BYTES = 1024


# Bytes considered "text-like": printable ASCII/Latin-1 plus a small set of
# control characters that legitimately show up in text (tab, newline, CR,
# form feed, bell, backspace, escape). Anything else (NUL, most other C0
# control codes) marks a sample as binary. This is the same trick used by
# tools like `file` and git's binary detection.
_TEXT_BYTES = bytearray({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)))


def looks_like_text(sample: bytes) -> bool:
    """Heuristic binary sniff based on the ratio of non-text bytes."""
    if not sample:
        return True
    non_text = bytes(b for b in sample if b not in _TEXT_BYTES)
    return (len(non_text) / len(sample)) < 0.05


def read_text_file(path: str, max_size: int):
    """Return the file's text content, or None if it should be skipped."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None, 0
    if size == 0 or size > max_size:
        return None, size

    try:
        with open(path, "rb") as f:
            sample = f.read(SNIFF_BYTES)
            if not looks_like_text(sample):
                return None, size
            rest = f.read()
        raw = sample + rest
        content = raw.decode("utf-8", errors="replace")
    except (OSError, PermissionError):
        return None, size

    return content, size


def iter_candidate_files(roots, skip_dirs=SKIP_DIR_NAMES):
    """Yield file paths under the given roots, pruning noisy directories."""
    for root in roots:
        root = os.path.expanduser(root)
        for dirpath, dirnames, filenames in os.walk(root):
            # Prune in place so os.walk doesn't descend into noisy or hidden
            # directories (.git, node_modules, __pycache__, ...).
            dirnames[:] = [
                d for d in dirnames if d not in skip_dirs and not d.startswith(".")
            ]
            for name in filenames:
                yield os.path.join(dirpath, name)


def index_paths(
    conn,
    roots,
    max_file_size: int = DEFAULT_MAX_FILE_SIZE,
    progress_callback=None,
    should_cancel=None,
):
    """
    Walk `roots` and bring the index up to date.

    progress_callback(scanned_count, indexed_count, current_path) is called
    periodically if provided, useful for a GUI progress display.
    should_cancel() may be passed to allow cooperative cancellation from a
    background thread.
    """
    scanned = 0
    indexed = 0
    seen_paths = set()

    for path in iter_candidate_files(roots):
        if should_cancel and should_cancel():
            break

        scanned += 1
        seen_paths.add(path)

        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue

        existing_mtime = db.get_file_mtime(conn, path)
        if existing_mtime is not None and existing_mtime == mtime:
            if progress_callback and scanned % 200 == 0:
                progress_callback(scanned, indexed, path)
            continue

        content, size = read_text_file(path, max_file_size)
        if content is not None:
            db.upsert_file(conn, path, content, mtime, size)
            indexed += 1

        if progress_callback and scanned % 50 == 0:
            progress_callback(scanned, indexed, path)

    conn.commit()

    if progress_callback:
        progress_callback(scanned, indexed, None)

    return {"scanned": scanned, "indexed": indexed}


def prune_missing(conn, roots):
    """Remove index entries whose underlying file no longer exists."""
    removed = 0
    for path in db.all_indexed_paths(conn):
        under_a_root = any(
            os.path.abspath(path).startswith(os.path.abspath(os.path.expanduser(r)))
            for r in roots
        )
        if under_a_root and not os.path.exists(path):
            db.remove_file(conn, path)
            removed += 1
    if removed:
        conn.commit()
    return removed
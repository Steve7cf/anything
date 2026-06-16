"""
SQLite + FTS5 backed index for the search tool.

Design: a regular 'files' table holds metadata (path, mtime, size) so we can
cheaply check "has this file changed since last index?" without touching the
full-text index. A separate FTS5 virtual table 'content_fts' holds the actual
searchable text, keyed by the same path. The two are kept in sync by the
upsert_file/remove_file functions below.
"""

import sqlite3
import os
from pathlib import Path

DEFAULT_DB_PATH = os.path.expanduser("~/.local/share/linux-search-tool/index.db")


def get_connection(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open (creating if needed) the index database and ensure schema exists."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            indexed_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS content_fts
        USING fts5(path UNINDEXED, content, tokenize='porter unicode61')
        """
    )
    conn.commit()


def get_file_mtime(conn: sqlite3.Connection, path: str):
    """Return the stored mtime for a path, or None if it isn't indexed yet."""
    row = conn.execute("SELECT mtime FROM files WHERE path = ?", (path,)).fetchone()
    return row[0] if row else None


def upsert_file(conn: sqlite3.Connection, path: str, content: str, mtime: float, size: int) -> None:
    """Insert or replace a file's metadata and indexed content."""
    import time

    conn.execute(
        """
        INSERT INTO files (path, mtime, size, indexed_at) VALUES (?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, indexed_at=excluded.indexed_at
        """,
        (path, mtime, size, time.time()),
    )
    # FTS5 has no natural upsert by arbitrary key, so delete + reinsert.
    conn.execute("DELETE FROM content_fts WHERE path = ?", (path,))
    conn.execute("INSERT INTO content_fts (path, content) VALUES (?, ?)", (path, content))


def remove_file(conn: sqlite3.Connection, path: str) -> None:
    conn.execute("DELETE FROM files WHERE path = ?", (path,))
    conn.execute("DELETE FROM content_fts WHERE path = ?", (path,))


def all_indexed_paths(conn: sqlite3.Connection):
    return [row[0] for row in conn.execute("SELECT path FROM files")]


def file_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]


def clear_index(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM files")
    conn.execute("DELETE FROM content_fts")
    conn.commit()


def search(conn: sqlite3.Connection, query: str, limit: int = 50):
    """
    Full-text search over indexed file contents.

    Returns a list of dicts: {path, snippet, rank}. Lower rank = better match
    (bm25 convention). The query string accepts FTS5 syntax (AND/OR/NOT,
    "phrase matches", prefix* etc.) directly.
    """
    if not query or not query.strip():
        return []
    try:
        rows = conn.execute(
            """
            SELECT path,
                   snippet(content_fts, 1, '[', ']', ' ... ', 12) AS snip,
                   bm25(content_fts) AS rank
            FROM content_fts
            WHERE content_fts MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (query, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        # Likely an invalid FTS5 query (unbalanced quotes etc.) - treat as no results
        # rather than crashing the GUI on every keystroke.
        return []
    return [{"path": r[0], "snippet": r[1], "rank": r[2]} for r in rows]
"""SQLite storage + FTS5 auto-indexing."""
import sqlite3
import sys
from pathlib import Path

from textnorm import fold_d, nfc

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "search_engine.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"


def get_connection(db_path=DB_PATH):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path=DB_PATH):
    """Create the database file and schema if they don't exist."""
    conn = get_connection(db_path)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(pages)")]
    if cols and "title_idx" not in cols:
        conn.close()
        raise RuntimeError(
            "Old Phase-1 schema found. Delete search_engine.db (and its -wal/-shm files) and run again."
        )
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.commit()
    return conn


def upsert_page(conn, url, title, content):
    """Insert a page, or update it if the URL exists.
    Original text is stored as-is (NFC); the folded copy (d-stroke -> d) goes to the *_idx columns.
    Do NOT use INSERT OR REPLACE: it bypasses the delete trigger."""
    title, content = nfc(title), nfc(content)
    conn.execute(
        """INSERT INTO pages(url, title, content, title_idx, content_idx)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(url) DO UPDATE SET
               title = excluded.title,
               content = excluded.content,
               title_idx = excluded.title_idx,
               content_idx = excluded.content_idx,
               crawled_at = datetime('now')""",
        (url, title, content, fold_d(title), fold_d(content)),
    )
    conn.commit()


def url_exists(conn, url):
    return conn.execute("SELECT 1 FROM pages WHERE url = ?", (url,)).fetchone() is not None


def count_pages(conn):
    return conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]


def rebuild_index(conn):
    """Rebuild the FTS5 index from `pages` (e.g. after changing the tokenizer)."""
    conn.execute("INSERT INTO pages_fts(pages_fts) VALUES ('rebuild')")
    conn.commit()


def top_terms(conn, limit=20, min_len=3):
    """Most frequent indexed terms (by total occurrences)."""
    return conn.execute(
        """SELECT term, cnt FROM pages_vocab
           WHERE length(term) >= ? ORDER BY cnt DESC LIMIT ?""",
        (min_len, limit),
    ).fetchall()


def _selftest():
    conn = init_db(":memory:")
    upsert_page(conn, "https://a.test/1", "Đại học Bách Khoa", "Cấu trúc dữ liệu và giải thuật. Nguyễn Thị Hương.")
    upsert_page(conn, "https://a.test/2", "Cooking", "Nothing about the topic here.")

    def hits(q):
        rows = conn.execute(
            """SELECT p.url FROM pages_fts JOIN pages p ON p.id = pages_fts.rowid
               WHERE pages_fts MATCH ? ORDER BY bm25(pages_fts, 10.0, 1.0)""",
            ('"%s"' % fold_d(q).replace('"', ""),),
        ).fetchall()
        return [r["url"] for r in rows]

    for q in ("dai hoc", "đại học", "du lieu", "dữ liệu", "giai thuat", "nguyen thi huong", "ĐẠI HỌC"):
        assert hits(q) == ["https://a.test/1"], (q, hits(q))
    # Originals are untouched for display
    row = conn.execute("SELECT title, content FROM pages WHERE id = 1").fetchone()
    assert row["title"] == "Đại học Bách Khoa" and "dữ liệu" in row["content"]
    # Update must re-index
    upsert_page(conn, "https://a.test/1", "Đã đổi", "Nội dung mới về python.")
    assert hits("dai hoc") == [] and hits("python") == ["https://a.test/1"]
    assert count_pages(conn) == 2
    rebuild_index(conn)
    assert hits("python") == ["https://a.test/1"]
    print("Self-test OK. Top terms:", [tuple(r) for r in top_terms(conn, 5)])


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        conn = init_db()
        print(f"Database ready: {DB_PATH} ({count_pages(conn)} pages)")

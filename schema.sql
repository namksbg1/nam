PRAGMA journal_mode = WAL;

-- Raw crawled data. title/content keep the ORIGINAL text (with diacritics) for display.
-- title_idx/content_idx are the folded copies (đ->d) that FTS5 indexes.
CREATE TABLE IF NOT EXISTS pages (
    id          INTEGER PRIMARY KEY,
    url         TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL DEFAULT '',
    content     TEXT NOT NULL DEFAULT '',
    title_idx   TEXT NOT NULL DEFAULT '',
    content_idx TEXT NOT NULL DEFAULT '',
    crawled_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- External-content FTS5: reads columns of the SAME NAME from `pages`.
-- Column order matters: bm25(pages_fts, w_title, w_content)
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    title_idx, content_idx,
    content = 'pages',
    content_rowid = 'id',
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
    INSERT INTO pages_fts(rowid, title_idx, content_idx)
    VALUES (new.id, new.title_idx, new.content_idx);
END;

CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
    INSERT INTO pages_fts(pages_fts, rowid, title_idx, content_idx)
    VALUES ('delete', old.id, old.title_idx, old.content_idx);
END;

CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN
    INSERT INTO pages_fts(pages_fts, rowid, title_idx, content_idx)
    VALUES ('delete', old.id, old.title_idx, old.content_idx);
    INSERT INTO pages_fts(rowid, title_idx, content_idx)
    VALUES (new.id, new.title_idx, new.content_idx);
END;

-- Live view of index terms (most frequent keywords)
CREATE VIRTUAL TABLE IF NOT EXISTS pages_vocab USING fts5vocab(pages_fts, 'row');

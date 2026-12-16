"""Phase 3 - query parsing, FTS5 ranking, pure-Python BM25 ranking and a side-by-side comparison.

Query syntax:   word   "exact phrase"   pre*   (all words must match; --any for OR)
Everything the user types is reduced to letters/digits and quoted, so FTS5 syntax errors
(unbalanced quotes, AND/OR/NOT, NEAR(, colons, ...) cannot happen.

CLI:  python search_core.py "dai hoc" --ranker both --preset fts5
"""
import argparse
import html
import re
import sys
import threading
from dataclasses import dataclass

import database
from textnorm import fold_aligned, nfc, tokenize

PRESET_NAMES = ("classic", "fts5")
W_TITLE, W_CONTENT = 10.0, 1.0
MAX_UNITS = 10
_QUERY_RE = re.compile(r'"([^"]*)"(\*)?|([^\s"]+)')


@dataclass(frozen=True)
class Unit:
    """One thing to match: a word, a prefix (word*) or a phrase (consecutive words)."""
    tokens: tuple
    prefix: bool = False

    @property
    def text(self):
        return " ".join(self.tokens)


def parse_query(raw):
    units, seen = [], set()
    for m in _QUERY_RE.finditer(raw or ""):
        phrase, star, word = m.groups()
        src = phrase if phrase is not None else word
        prefix = bool(star) or (word is not None and word.endswith("*"))
        tokens = tokenize(src)
        if not tokens:
            continue
        if prefix and len(tokens[-1]) < 2:          # "a*" would match everything
            prefix = False
        unit = Unit(tuple(tokens), prefix)
        if unit not in seen:
            seen.add(unit)
            units.append(unit)
    return units[:MAX_UNITS]


def to_fts5(units, mode="all"):
    parts = ['"%s"%s' % (u.text, "*" if u.prefix else "") for u in units]
    return (" OR " if mode == "any" else " AND ").join(parts)


# ----------------------------------------------------------------------------- rankers
def _fts_rank(conn, units, mode, top_k):
    if not units:
        return []
    rows = conn.execute(
        f"""SELECT rowid, -bm25(pages_fts, {W_TITLE}, {W_CONTENT}) AS score
            FROM pages_fts WHERE pages_fts MATCH ?
            ORDER BY bm25(pages_fts, {W_TITLE}, {W_CONTENT}), rowid LIMIT ?""",
        (to_fts5(units, mode), top_k),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


_ENGINES = {}
_ENGINE_LOCK = threading.Lock()


def get_python_engine(conn, preset):
    """Build the in-memory index once; rebuild automatically when `pages` changed."""
    from mini_bm25 import MiniBM25
    sig = tuple(conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(crawled_at), '') FROM pages").fetchone())
    path = conn.execute("PRAGMA database_list").fetchone()[2] or id(conn)
    with _ENGINE_LOCK:                                   # Flask serves requests in threads
        cached = _ENGINES.get((path, preset))
        if cached is None or cached[0] != sig:
            cached = (sig, MiniBM25.from_db(conn, preset))
            _ENGINES[(path, preset)] = cached
    return cached[1]


def rank(conn, units, ranker="fts5", top_k=10, mode="all", preset="classic"):
    if ranker == "fts5":
        return _fts_rank(conn, units, mode, top_k)
    if ranker == "python":
        return get_python_engine(conn, preset).rank(units, mode, top_k)
    raise ValueError("ranker must be 'fts5' or 'python'")


# ---------------------------------------------------------------------------- snippets
def make_snippet(text, units, width=220, scan_limit=100_000):
    """HTML-safe excerpt of the ORIGINAL text with <mark> around matches.
    Matching is accent/d-stroke insensitive, but the text shown keeps its diacritics."""
    full_len = len(text or "")
    text = nfc(text)[:scan_limit]
    if not text:
        return ""
    esc = html.escape
    pats = []
    for u in sorted(units, key=lambda u: -len(u.tokens)):
        body = r"[\W_]+".join(re.escape(t) for t in u.tokens)
        pats.append(r"(?<![^\W_])" + body + (r"[^\W_]*" if u.prefix else r"(?![^\W_])"))
    matches = list(re.compile("|".join(pats)).finditer(fold_aligned(text)))[:200] if pats else []
    if not matches:
        return esc(text[:width]) + ("…" if full_len > width else "")

    def hits_in_window(i):
        s = matches[i].start()
        return sum(1 for m in matches if s <= m.start() < s + width)

    best = max(range(min(len(matches), 60)), key=lambda i: (hits_in_window(i), -i))
    start = max(0, matches[best].start() - 60)
    if start:
        sp = text.rfind(" ", 0, start)
        start = sp + 1 if sp != -1 else 0
    end = min(len(text), start + width)
    sp = text.find(" ", end)
    if sp != -1 and sp - end < 20:
        end = sp

    out, pos = [], start
    for m in matches:
        s, e = max(m.start(), pos), min(m.end(), end)
        if m.start() >= end:
            break
        if e > s:
            out.append(esc(text[pos:s]) + "<mark>" + esc(text[s:e]) + "</mark>")
            pos = e
    out.append(esc(text[pos:end]))
    return ("…" if start else "") + "".join(out) + ("…" if end < full_len else "")


# -------------------------------------------------------------------------- public API
def hydrate(conn, ranked, units):
    ids = [i for i, _ in ranked]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = {r["id"]: r for r in conn.execute(
        f"SELECT id, url, title, content FROM pages WHERE id IN ({marks})", ids)}
    return [{
        "rank": n, "id": i, "url": rows[i]["url"], "title": rows[i]["title"],
        "score": round(score, 4), "snippet": make_snippet(rows[i]["content"], units),
    } for n, (i, score) in enumerate(ranked, 1)]


def search(conn, query, ranker="fts5", top_k=10, mode="all", preset="classic"):
    """-> list of {rank, id, url, title, score, snippet(html with <mark>)}. Higher score = better."""
    units = parse_query(query)
    return hydrate(conn, rank(conn, units, ranker, top_k, mode, preset), units)


def compare(conn, query, top_k=10, mode="all", preset="classic"):
    """Run both rankers. Compare ORDER and overlap; raw scores only match with preset='fts5'."""
    units = parse_query(query)
    a = rank(conn, units, "fts5", top_k, mode, preset)
    b = rank(conn, units, "python", top_k, mode, preset)
    ids_a, ids_b = [i for i, _ in a], [i for i, _ in b]
    sa, sb = dict(a), dict(b)
    common = set(sa) & set(sb)
    return {
        "query": query, "units": units, "fts5": a, "python": b,
        "overlap": len(set(ids_a) & set(ids_b)), "top_k": top_k,
        "same_order": ids_a == ids_b,
        "max_score_diff": max((abs(sa[i] - sb[i]) for i in common), default=0.0),
    }


# ------------------------------------------------------------------------------- CLI
def _plain(s):
    return s.replace("<mark>", "[").replace("</mark>", "]").replace("&amp;", "&") \
            .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&#x27;", "'")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="Search the crawled pages")
    ap.add_argument("query")
    ap.add_argument("--ranker", choices=["fts5", "python", "both"], default="fts5")
    ap.add_argument("--preset", choices=["classic", "fts5"], default="classic",
                    help="pure-Python BM25 flavour (use 'fts5' to reproduce FTS5 scores exactly)")
    ap.add_argument("--any", action="store_true", help="match ANY word instead of ALL")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--db", default=str(database.DB_PATH))
    args = ap.parse_args()

    conn = database.get_connection(args.db)
    mode = "any" if args.any else "all"
    units = parse_query(args.query)
    print(f"Query units: {[u.text + ('*' if u.prefix else '') for u in units]}  mode={mode}\n")

    if args.ranker == "both":
        cmp = compare(conn, args.query, args.top, mode, args.preset)
        pos_a = {i: n for n, (i, _) in enumerate(cmp["fts5"], 1)}
        pos_b = {i: n for n, (i, _) in enumerate(cmp["python"], 1)}
        titles = {r["id"]: r["title"] for r in conn.execute("SELECT id, title FROM pages")}
        print(f"FTS5 bm25                      | python rank ({args.preset})")
        for i, s in cmp["fts5"]:
            print(f"{pos_a[i]:>2}. {s:8.4f}  {titles[i][:45]:<45} | {pos_b.get(i, '-')}")
        print(f"\nPython BM25 ({args.preset})      | fts5 rank")
        for i, s in cmp["python"]:
            print(f"{pos_b[i]:>2}. {s:8.4f}  {titles[i][:45]:<45} | {pos_a.get(i, '-')}")
        print(f"\noverlap@{cmp['top_k']}: {cmp['overlap']}   identical order: {cmp['same_order']}"
              f"   max |score diff| on shared docs: {cmp['max_score_diff']:.6f}")
        return

    for r in search(conn, args.query, args.ranker, args.top, mode, args.preset):
        print(f"{r['rank']:>2}. [{r['score']:.4f}] {r['title']}\n    {r['url']}\n    {_plain(r['snippet'])}\n")


if __name__ == "__main__":
    main()

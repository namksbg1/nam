"""Pure-Python BM25 over the `pages` table (your MiniSearchEngine, generalised).

Two presets:
  "classic" - your original engine: k1=1.5, IDF = ln(1 + ...), title bonus, whole-phrase bonus.
  "fts5"    - an exact replica of SQLite FTS5's bm25(pages_fts, 10, 1): k1=1.2, b=0.75,
              IDF floored at 1e-6, every title hit counts 10x. Scores should equal FTS5's.
Accent / d-stroke folding comes from textnorm.tokenize, the same folding the query parser uses.
"""
import math
from collections import defaultdict

from textnorm import tokenize

PRESETS = {
    "classic": dict(k1=1.5, b=0.75, idf="plus1", weights=None, title_bonus=1.5, phrase_bonus=2.0),
    "fts5": dict(k1=1.2, b=0.75, idf="fts5", weights=(10.0, 1.0), title_bonus=0.0, phrase_bonus=0.0),
}


def _count_phrase(toks, unit):
    """Occurrences of unit.tokens as consecutive tokens (last token may be a prefix)."""
    n = len(unit.tokens)
    head, last = list(unit.tokens[:-1]), unit.tokens[-1]
    count = 0
    for i in range(len(toks) - n + 1):
        t = toks[i + n - 1]
        if (t.startswith(last) if unit.prefix else t == last) and toks[i:i + n - 1] == head:
            count += 1
    return count


class MiniBM25:
    def __init__(self, preset="classic"):
        if preset not in PRESETS:
            raise ValueError(f"unknown preset {preset!r}; choose from {sorted(PRESETS)}")
        self.preset = preset
        self.cfg = PRESETS[preset]
        self.docs = {}                                   # id -> dict(title_tokens, content_tokens, length)
        self.index = defaultdict(dict)                   # term -> {doc_id: [tf_title, tf_content]}
        self.avgdl = 0.0

    @classmethod
    def from_db(cls, conn, preset="classic"):
        engine = cls(preset)
        for row in conn.execute("SELECT id, title, content FROM pages ORDER BY id"):
            engine.add_document(row["id"], row["title"], row["content"])
        engine.finalize()
        return engine

    def add_document(self, doc_id, title, content):
        tt, tc = tokenize(title), tokenize(content)
        self.docs[doc_id] = {"title_tokens": tt, "content_tokens": tc, "length": len(tt) + len(tc)}
        for col, toks in enumerate((tt, tc)):
            for term in toks:
                self.index[term].setdefault(doc_id, [0, 0])[col] += 1

    def finalize(self):
        total = sum(d["length"] for d in self.docs.values())
        self.avgdl = total / len(self.docs) if self.docs else 0.0

    # -- per query unit: {doc_id: (title_hits, content_hits)} ---------------------------
    def _unit_tf(self, unit):
        last = unit.tokens[-1]
        if len(unit.tokens) == 1:
            if not unit.prefix:
                return {d: tuple(v) for d, v in self.index.get(last, {}).items()}
            agg = {}
            for term, postings in self.index.items():
                if term.startswith(last):
                    for d, (a, c) in postings.items():
                        x = agg.get(d, (0, 0))
                        agg[d] = (x[0] + a, x[1] + c)
            return agg

        cands = None                                       # docs containing every token
        for i, tok in enumerate(unit.tokens):
            if i == len(unit.tokens) - 1 and unit.prefix:
                docs = {d for term, p in self.index.items() if term.startswith(tok) for d in p}
            else:
                docs = set(self.index.get(tok, {}))
            cands = docs if cands is None else cands & docs
            if not cands:
                return {}
        out = {}
        for d in cands:
            doc = self.docs[d]
            a = _count_phrase(doc["title_tokens"], unit)
            c = _count_phrase(doc["content_tokens"], unit)
            if a or c:
                out[d] = (a, c)
        return out

    def rank(self, units, mode="all", top_k=10):
        """units: parsed query units (see search_core.parse_query). Returns [(doc_id, score)]."""
        if not units or not self.docs:
            return []
        cfg, n_docs, avgdl = self.cfg, len(self.docs), self.avgdl or 1.0
        k1, b, w = cfg["k1"], cfg["b"], cfg["weights"]
        scores, hit_units = defaultdict(float), defaultdict(int)

        for unit in units:
            tfs = self._unit_tf(unit)
            df = len(tfs)
            if df == 0:
                continue
            ratio = (n_docs - df + 0.5) / (df + 0.5)
            if cfg["idf"] == "fts5":
                idf = math.log(ratio)
                if idf <= 0.0:
                    idf = 1e-6
            else:
                idf = math.log(ratio + 1.0)
            for d, (tt, tc) in tfs.items():
                tf = (w[0] * tt + w[1] * tc) if w else (tt + tc)
                dl = self.docs[d]["length"]
                scores[d] += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / avgdl))
                if cfg["title_bonus"] and tt:
                    scores[d] += cfg["title_bonus"] * idf
                hit_units[d] += 1

        if mode == "all":
            scores = {d: s for d, s in scores.items() if hit_units[d] == len(units)}
        if cfg["phrase_bonus"] and len(units) > 1:
            whole = " ".join(u.text for u in units)
            for d in list(scores):
                doc = self.docs[d]
                if whole in " ".join(doc["title_tokens"]) or whole in " ".join(doc["content_tokens"]):
                    scores[d] += cfg["phrase_bonus"]
        return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k]

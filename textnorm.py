"""Shared text normalization: ONE place, used by indexer, FTS5 query and pure-Python BM25."""
import unicodedata

_D_MAP = str.maketrans({"đ": "d", "Đ": "D"})


def nfc(text):
    """Canonical composed form, so equal-looking Vietnamese strings compare equal."""
    return unicodedata.normalize("NFC", text or "")


def fold_d(text):
    """FTS5 layer: NFC + đ->d. Other accents are removed by the FTS5 tokenizer
    (remove_diacritics 2), so apply this to indexed text AND to the user query."""
    return nfc(text).translate(_D_MAP)


def fold_full(text):
    """Pure-Python ranker: lowercase, đ->d and strip every combining accent.
    Meant to behave the same as fold_d + FTS5 unicode61 tokenizer."""
    s = unicodedata.normalize("NFD", fold_d(text).lower())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFC", s)


# ---- tokenizing + offset-preserving folding (Phase 3) -------------------------------
import functools
import re

TOKEN_RE = re.compile(r"[^\W_]+")      # letters/digits only; "_" and punctuation separate tokens


def tokenize(text):
    """Tokens used by the pure-Python ranker and the query parser (accent/case/d-stroke folded)."""
    return TOKEN_RE.findall(fold_full(text))


@functools.lru_cache(maxsize=None)
def _fold_char(ch):
    r = fold_full(ch)
    if len(r) == 1:
        return r
    low = ch.lower()
    return low if len(low) == 1 else ch


def fold_aligned(text):
    """Folded copy with EXACTLY the same length as nfc(text), so a match offset in the
    folded text is the same offset in the original (used for snippet highlighting)."""
    return "".join(map(_fold_char, nfc(text)))

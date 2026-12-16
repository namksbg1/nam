"""Web-layer checks (Flask test client, temp database). Run:  python test_app.py"""
import os
import tempfile

import database
import i18n
import test_phase3
from app import create_app


def make_client():
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "t.db")
    conn = database.init_db(path)
    for r in test_phase3.build_corpus().execute("SELECT url, title, content FROM pages"):
        database.upsert_page(conn, r["url"], r["title"], r["content"])
    conn.close()
    app = create_app(path)
    app.config["TESTING"] = True
    return app.test_client()


def run():
    c = make_client()

    r = c.get("/")
    assert r.status_code == 200 and "trang đã thu thập" in r.text and "t.test" in r.text
    print("index + stats OK")

    r = c.get("/search?q=dai+hoc&ranker=fts5")                    # accent-insensitive, display keeps diacritics
    assert r.status_code == 200 and "Đại học Bách Khoa" in r.text and "<mark>" in r.text
    assert "<b>&amp; co</b>" not in r.text and "&lt;b&gt;" in r.text, "title must be HTML-escaped"
    print("FTS5 search + highlight + escaping OK")

    r = c.get("/search?q=%3Cscript%3Ealert(1)%3C/script%3E")        # XSS in the query box
    assert r.status_code == 200 and "<script>alert(1)" not in r.text
    print("XSS in query OK")

    r = c.get('/search?q="du lieu" gia*&ranker=python&preset=fts5&any=1&top=20')
    assert r.status_code == 200 and "BM25" in r.text and "chip" in r.text
    r = c.get("/search?q=dai+hoc&ranker=compare&preset=fts5")
    assert "Trùng nhau" in r.text and "hạng bên Python" in r.text and "hạng bên FTS5" in r.text
    print("python + compare views OK")

    r = c.get("/search?q=dai+hoc&ranker=hack&preset=x&top=9999")   # bad params fall back to defaults
    assert r.status_code == 200
    assert c.get("/search?q=").status_code == 302
    r = c.get('/search?q="%27;+DROP+TABLE+pages;--')
    assert r.status_code == 200
    print("bad params / empty / injection OK")

    r = c.get("/api/search?q=python&top=10")
    data = r.get_json()
    assert r.status_code == 200 and data["results"] and {"url", "title", "score", "snippet"} <= set(data["results"][0])
    assert c.get("/api/search").status_code == 400
    print("JSON API OK")

    base_keys = set(i18n.TRANSLATIONS[i18n.DEFAULT_LANG])
    for code, _ in i18n.LANG_CHOICES:
        assert set(i18n.TRANSLATIONS[code]) == base_keys, f"missing/extra keys in {code}"

    r = c.get("/?lang=zh-Hant")
    assert r.status_code == 200 and '<html lang="zh-Hant">' in r.text and "資料庫統計" in r.text
    r = c.get("/")                                                # cookie persists zh-Hant
    assert r.status_code == 200 and '<html lang="zh-Hant">' in r.text
    r = c.get("/search?q=dai+hoc&ranker=compare&preset=fts5&lang=en")
    assert r.status_code == 200 and '<html lang="en">' in r.text and "Overlap:" in r.text and "Python rank" in r.text
    r = c.get("/?lang=%3Cscript%3Ealert(1)%3C/script%3E")          # invalid lang falls back cleanly
    assert r.status_code == 200 and "<script>alert(1)" not in r.text and '<html lang="en">' in r.text
    print("i18n (vi / zh-Hant / en + cookie) OK")


if __name__ == "__main__":
    run()
    print("\nALL WEB TESTS PASSED")

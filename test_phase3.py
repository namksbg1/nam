"""Offline checks for Phase 3. Run:  python test_phase3.py"""
import random

import database
import search_core as sc
from search_core import parse_query, to_fts5

WORDS = ("đại học dữ liệu giải thuật cấu trúc python list tree graph sắp xếp tìm kiếm Nguyễn Hương "
         "thuật toán mảng chuỗi hàm lớp đối tượng module search index query 2024 data structure").split()


def build_corpus(n=60, seed=7):
    rnd = random.Random(seed)
    conn = database.init_db(":memory:")
    for i in range(n):
        title = " ".join(rnd.choices(WORDS, k=rnd.randint(2, 4)))
        body = " ".join(rnd.choices(WORDS, k=rnd.randint(40, 160)))
        database.upsert_page(conn, f"https://t.test/{i}", title, body)
    database.upsert_page(conn, "https://t.test/special", "Đại học Bách Khoa <b>& co</b>",
                         "Môn dữ liệu và giải thuật tại Đại học Bách Khoa. Nguyễn Thị Hương dạy lớp này.")
    return conn


def test_parse_and_sanitize():
    assert [u.text for u in parse_query('Đại học "dữ liệu" giải*')] == ["dai", "hoc", "du lieu", "giai"]
    assert parse_query('giải*')[0].prefix and not parse_query('a*')[0].prefix
    assert to_fts5(parse_query('"du lieu" gi*'), "any") == '"du lieu" OR "gi"*'
    conn = build_corpus()
    for nasty in ['"unbalanced', 'AND OR NOT', 'NEAR(', 'a:b', '*', '"', '()', "'; DROP TABLE pages;--", '-', '^x', '']:
        for ranker in ("fts5", "python"):
            sc.search(conn, nasty, ranker)          # must not raise
    print("parse/sanitize OK")


def test_accent_insensitive():
    conn = build_corpus()
    for q in ("dai hoc", "đại học", "ĐẠI HỌC", "du lieu", "nguyen thi huong"):
        for ranker in ("fts5", "python"):
            urls = [r["url"] for r in sc.search(conn, q, ranker, 100)]
            assert "https://t.test/special" in urls, (q, ranker)
    r = sc.search(conn, "bach khoa", "fts5")[0]
    assert r["title"].startswith("Đại học Bách Khoa")            # display text keeps diacritics
    print("accent-insensitive OK")


def test_snippet():
    conn = build_corpus()
    r = [x for x in sc.search(conn, "du lieu giai thuat", "fts5", 100) if x["url"].endswith("special")][0]
    assert "<mark>dữ</mark>" in r["snippet"] and "<mark>thuật</mark>" in r["snippet"], r["snippet"]   # words marked separately
    p = [x for x in sc.search(conn, '"du lieu" "giai thuat"', "fts5", 100) if x["url"].endswith("special")][0]
    assert "<mark>dữ liệu</mark>" in p["snippet"] and "<mark>giải thuật</mark>" in p["snippet"], p["snippet"]  # phrases as one block
    t = sc.make_snippet("a <script>x</script> & dữ liệu", parse_query('"du lieu"'))
    assert "<script>" not in t and "&lt;script&gt;" in t and "<mark>dữ liệu</mark>" in t, t
    print("snippet OK:", r["snippet"][:90])


def test_python_replica_matches_fts5():
    conn = build_corpus()
    queries = ["python", "dai hoc", "du lieu giai thuat", '"du lieu"', '"sap xep" python', "gia*", "tim kiem*",
               '"cau truc" du*', "nguyen huong", "2024", "thuat toan mang chuoi"]
    worst = 0.0
    for q in queries:
        for mode in ("all", "any"):
            units = parse_query(q)
            a = dict(sc.rank(conn, units, "fts5", 1000, mode))
            b = dict(sc.rank(conn, units, "python", 1000, mode, preset="fts5"))
            assert set(a) == set(b), (q, mode, sorted(set(a) ^ set(b))[:5])
            diff = max((abs(a[i] - b[i]) for i in a), default=0.0)
            worst = max(worst, diff)
            assert diff < 1e-6, (q, mode, diff)
    print(f"python 'fts5' preset == FTS5 bm25 on {len(queries) * 2} queries (max diff {worst:.2e})")


def test_classic_preset_and_compare():
    conn = build_corpus()
    cmp = sc.compare(conn, "dai hoc du lieu", top_k=10, preset="classic")
    assert cmp["overlap"] >= 1 and cmp["python"], cmp
    cmp2 = sc.compare(conn, "dai hoc du lieu", top_k=10, preset="fts5")
    assert cmp2["same_order"] or cmp2["max_score_diff"] < 1e-6
    print(f"compare OK: classic overlap@10={cmp['overlap']}, identical order={cmp['same_order']}")


def test_cache_refreshes():
    conn = build_corpus(10)
    n1 = len(sc.search(conn, "zzzunique", "python"))
    database.upsert_page(conn, "https://t.test/new", "zzzunique title", "zzzunique body " * 10)
    assert n1 == 0 and len(sc.search(conn, "zzzunique", "python")) == 1
    print("engine cache refresh OK")


if __name__ == "__main__":
    test_parse_and_sanitize(); test_accent_insensitive(); test_snippet()
    test_python_replica_matches_fts5(); test_classic_preset_and_compare(); test_cache_refreshes()
    print("\nALL PHASE 3 TESTS PASSED")

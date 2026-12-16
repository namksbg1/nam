"""Phase 4 - Flask web interface.

    python app.py                 # http://127.0.0.1:5000
    python app.py --port 8000 --db other.db --debug
"""
import argparse
import os
import sqlite3
import time
from collections import Counter
from urllib.parse import urlsplit

from flask import Flask, g, jsonify, redirect, render_template, request, url_for

import database
import search_core as sc
from i18n import LANG_CHOICES, TRANSLATIONS, DEFAULT_LANG, normalize_lang

RANKERS = ("fts5", "python", "compare")
PRESETS = ("classic", "fts5")
TOP_CHOICES = (10, 20, 50)
MAX_QUERY_CHARS = 200

# Index terms are accent-folded (d-stroke -> d), so the stop list is folded too.
STOPWORDS = set("""
the and for are was were with that this from not but you your have has had can will all any one two
use used using also more than then into such may its they them their there which when what how who
cua va la co cac nhung mot trong duoc cho voi khi cung nay den tu khong ra da se nhu theo hay hoac
tai ve nen boi vi neu thi ma de sau truoc tren duoi nhieu rat nhat nam nguoi nhung
""".split())


def create_app(db_path=None):
    app = Flask(__name__)
    app.config["DB_PATH"] = str(db_path or os.environ.get("SEARCH_DB") or database.DB_PATH)
    database.init_db(app.config["DB_PATH"]).close()          # creates the file/schema if missing

    # ---- helpers ---------------------------------------------------------------
    def get_db():
        if "db" not in g:
            g.db = database.get_connection(app.config["DB_PATH"])
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.after_request
    def security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        explicit = normalize_lang(request.args.get("lang"))
        if explicit:
            resp.set_cookie("lang", explicit, samesite="Lax")
        return resp

    def read_lang():
        return (
            normalize_lang(request.args.get("lang"))
            or normalize_lang(request.cookies.get("lang"))
            or DEFAULT_LANG
        )

    @app.context_processor
    def inject_i18n():
        lang = read_lang()

        def lang_url(code):
            if request.endpoint == "search":
                args = {k: v for k, v in request.args.items() if k in ("q", "ranker", "preset", "any", "top")}
                args["lang"] = code
                return url_for("search", **args)
            return url_for("index", lang=code)

        return {
            "lang": lang,
            "t": TRANSLATIONS[lang],
            "langs": LANG_CHOICES,
            "lang_url": lang_url,
        }

    def read_params():
        ranker = request.args.get("ranker", "fts5")
        preset = request.args.get("preset", "classic")
        try:
            top = int(request.args.get("top", 10))
        except ValueError:
            top = 10
        return {
            "q": (request.args.get("q") or "").strip()[:MAX_QUERY_CHARS],
            "ranker": ranker if ranker in RANKERS else "fts5",
            "preset": preset if preset in PRESETS else "classic",
            "mode": "any" if request.args.get("any") else "all",
            "top": top if top in TOP_CHOICES else 10,
            "lang": read_lang(),
        }

    def site_stats(conn):
        domains = Counter(urlsplit(r[0]).netloc for r in conn.execute("SELECT url FROM pages"))
        terms = [(r["term"], r["cnt"]) for r in database.top_terms(conn, limit=200, min_len=3)
                 if r["term"] not in STOPWORDS and not r["term"].isdigit()][:20]
        return {
            "pages": database.count_pages(conn),
            "last_crawl": conn.execute("SELECT MAX(crawled_at) FROM pages").fetchone()[0],
            "domains": domains.most_common(),
            "terms": terms,
        }

    def unit_labels(units):
        return [("“%s”" if len(u.tokens) > 1 else "%s") % u.text + ("*" if u.prefix else "") for u in units]

    # ---- routes ----------------------------------------------------------------
    @app.route("/")
    def index():
        p = {"q": "", "ranker": "fts5", "preset": "classic", "mode": "all", "top": 10, "lang": read_lang()}
        return render_template("index.html", p=p, stats=site_stats(get_db()), tops=TOP_CHOICES)

    @app.route("/search")
    def search():
        p = read_params()
        if not p["q"]:
            return redirect(url_for("index", lang=p["lang"]))
        conn = get_db()
        units = sc.parse_query(p["q"])
        ctx = {"p": p, "tops": TOP_CHOICES, "units": unit_labels(units),
               "results": [], "left": [], "right": [], "cmp": None, "error": None, "ms": 0.0}
        started = time.perf_counter()
        try:
            if p["ranker"] == "compare":
                cmp = sc.compare(conn, p["q"], p["top"], p["mode"], p["preset"])
                left, right = sc.hydrate(conn, cmp["fts5"], units), sc.hydrate(conn, cmp["python"], units)
                rank_left, rank_right = {r["id"]: r["rank"] for r in left}, {r["id"]: r["rank"] for r in right}
                for r in left:
                    r["other_rank"] = rank_right.get(r["id"])
                for r in right:
                    r["other_rank"] = rank_left.get(r["id"])
                ctx.update(cmp=cmp, left=left, right=right)
            else:
                ctx["results"] = sc.search(conn, p["q"], p["ranker"], p["top"], p["mode"], p["preset"])
        except sqlite3.Error as exc:
            ctx["error"] = f"{TRANSLATIONS[p['lang']]['db_error']}: {exc}"
        ctx["ms"] = (time.perf_counter() - started) * 1000
        return render_template("search.html", **ctx)

    @app.route("/api/search")
    def api_search():
        p = read_params()
        if not p["q"]:
            return jsonify(error="missing q"), 400
        ranker = "python" if p["ranker"] == "python" else "fts5"
        results = sc.search(get_db(), p["q"], ranker, p["top"], p["mode"], p["preset"])
        return jsonify(query=p["q"], ranker=ranker, mode=p["mode"], results=results)

    return app


def main():
    ap = argparse.ArgumentParser(description="Mini Search web interface")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--db", default=None)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    app = create_app(args.db)
    with app.app_context():                                  # warm up the pure-Python index once
        conn = database.get_connection(app.config["DB_PATH"])
        n = database.count_pages(conn)
        if n:
            print(f"Loading pure-Python BM25 index for {n} pages ...")
            for preset in sc.PRESET_NAMES:
                sc.get_python_engine(conn, preset)
        else:
            print("The database is empty - run `python crawler.py` first.")
        conn.close()
    print(f"Open http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()

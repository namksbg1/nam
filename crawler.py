"""Phase 2 - polite BFS web crawler.

Usage:
    python crawler.py                       # default seeds, 200 pages
    python crawler.py --max-pages 50 --delay-min 1 --delay-max 2
"""
import argparse
import random
import re
import sys
import time
from collections import Counter, deque
from dataclasses import dataclass
from urllib import robotparser
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

import database

# Wikimedia asks bots for a descriptive User-Agent WITH contact info. Please edit this.
USER_AGENT = "MiniSearchBot/1.0 (educational project; contact: namksbg@gmail.com)"

SEEDS = [
    "https://vi.wikipedia.org/wiki/C%E1%BA%A5u_tr%C3%BAc_d%E1%BB%AF_li%E1%BB%87u",
    "https://vi.wikipedia.org/wiki/Thu%E1%BA%ADt_to%C3%A1n",
    "https://docs.python.org/3/tutorial/",
]

MAX_BYTES = 3 * 1024 * 1024      # skip pages bigger than 3 MB
MIN_TEXT_CHARS = 100             # skip near-empty pages (redirect stubs, etc.)
MAX_TEXT_CHARS = 300_000
PATH_SAFE = "/:@!$&'()*+,;=-._~"
SKIP_EXT = (
    ".pdf", ".zip", ".gz", ".tar", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".css", ".js", ".json", ".xml", ".txt", ".epub", ".mp3", ".mp4", ".woff", ".woff2",
)


@dataclass
class Scope:
    """Which URLs of a domain are worth crawling."""
    path_prefix: str = "/"
    exclude: tuple = ()          # regexes matched against the path


SCOPES = {
    # Only articles; skip namespaces such as Đặc_biệt:, Thảo_luận:, Thể_loại:, Tập_tin: ...
    "vi.wikipedia.org": Scope("/wiki/", (r"^/wiki/[^/]*:",)),
    # Python 3 docs only; skip source dumps, static files, indexes and download page
    "docs.python.org": Scope("/3/", (r"/_sources/", r"/_static/", r"/genindex", r"/py-modindex",
                                     r"/search\.html", r"^/3/download")),
}


# --------------------------------------------------------------------------- URLs
def normalize_url(url):
    """Canonical form: lowercase scheme/host, no #fragment, no query, no default port,
    redundant slashes collapsed, consistent percent-encoding. Returns None if not http(s)."""
    try:
        url, _ = urldefrag(url.strip())
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host:
        return None
    netloc = host.lower()
    if port and (scheme, port) not in (("http", 80), ("https", 443)):
        netloc += f":{port}"
    path = quote(unquote(parts.path), safe=PATH_SAFE)
    path = re.sub(r"/{2,}", "/", path) or "/"
    return urlunsplit((scheme, netloc, path, "", ""))


# ------------------------------------------------------------------------ parsing
_JUNK_TAGS = ["script", "style", "noscript", "nav", "header", "footer", "aside", "form",
              "svg", "iframe", "button", "template"]
_JUNK_CSS = ("sup.reference, .mw-editsection, .navbox, .toc, #toc, .catlinks, .printfooter, "
             ".mw-jump-link, .noprint, .sphinxsidebar, div.related, a.headerlink, .vector-toc")
_MAIN_CSS = ("#mw-content-text", "[role=main]", "main", "article", "div.body")


def _clean(text):
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?)\]])", r"\1", text)
    return re.sub(r"([(\[])\s+", r"\1", text)


def extract(html_bytes, base_url):
    """Return (title, text, links). Links are taken BEFORE junk tags are removed."""
    soup = BeautifulSoup(html_bytes, "html.parser")        # bytes -> bs4 detects the charset

    links = [urljoin(base_url, a["href"]) for a in soup.find_all("a", href=True)]

    h1 = soup.find("h1")
    title = _clean(h1.get_text(" ")) if h1 else ""
    if not title and soup.title and soup.title.string:
        title = _clean(soup.title.string)
    title = title.replace("¶", "").strip()

    for tag in soup(_JUNK_TAGS):
        tag.decompose()
    for tag in soup.select(_JUNK_CSS):
        tag.decompose()

    main = None
    for css in _MAIN_CSS:
        main = soup.select_one(css)
        if main:
            break
    main = main or soup.body or soup
    return title, _clean(main.get_text(" "))[:MAX_TEXT_CHARS], links


# ------------------------------------------------------------------------ crawler
class Crawler:
    def __init__(self, conn, seeds, max_pages=200, per_domain=None,
                 delay_min=0.5, delay_max=1.0, timeout=10.0, skip_existing=False):
        self.conn = conn
        self.max_pages = max_pages
        self.delay_min, self.delay_max = delay_min, max(delay_min, delay_max)
        self.timeout = timeout
        self.skip_existing = skip_existing

        self.seeds = [u for u in (normalize_url(s) for s in seeds) if u]
        self.domains = {urlsplit(u).netloc for u in self.seeds}
        self.per_domain = per_domain or max(1, max_pages // max(1, len(self.domains)))
        self.scopes = {d: SCOPES.get(d, Scope()) for d in self.domains}

        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.5"})
        self.robots = {}
        self.last_request = {}
        self.stats = Counter()
        self.per_domain_saved = Counter()

    # -- rules ---------------------------------------------------------------
    def in_scope(self, url):
        parts = urlsplit(url)
        scope = self.scopes.get(parts.netloc)
        if scope is None or not parts.path.startswith(scope.path_prefix):
            return False
        if parts.path.lower().endswith(SKIP_EXT):
            return False
        return not any(re.search(p, parts.path) for p in scope.exclude)

    def _robots_for(self, url):
        parts = urlsplit(url)
        key = (parts.scheme, parts.netloc)
        if key not in self.robots:
            rp = robotparser.RobotFileParser()
            try:
                r = self.session.get(f"{parts.scheme}://{parts.netloc}/robots.txt", timeout=self.timeout)
                if r.status_code == 200:
                    rp.parse(r.content.decode("utf-8", errors="replace").splitlines())
                elif r.status_code in (401, 403) or r.status_code >= 500:
                    rp.disallow_all = True
                else:                                   # 404 etc.: no robots.txt -> everything allowed
                    rp.allow_all = True
            except requests.RequestException as e:
                print(f"   ! cannot read robots.txt of {parts.netloc} ({e.__class__.__name__}); skipping domain")
                rp.disallow_all = True
            self.robots[key] = rp
        return self.robots[key]

    def robots_allows(self, url):
        return self._robots_for(url).can_fetch(USER_AGENT, url)

    def _wait(self, netloc, url):
        """Polite delay per domain: random 0.5-1.0 s (or the site's Crawl-delay if larger)."""
        delay = random.uniform(self.delay_min, self.delay_max)
        try:
            delay = max(delay, float(self._robots_for(url).crawl_delay(USER_AGENT) or 0))
        except Exception:
            pass
        wait = self.last_request.get(netloc, 0.0) + delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)

    # -- network -------------------------------------------------------------
    def _get(self, url):
        """Return (final_url, html_bytes) or None."""
        netloc = urlsplit(url).netloc
        for attempt in (1, 2):
            self._wait(netloc, url)
            try:
                r = self.session.get(url, timeout=self.timeout, stream=True)
            except requests.RequestException as e:
                self.last_request[netloc] = time.monotonic()
                self.stats["errors"] += 1
                print(f"   ! request failed: {e.__class__.__name__}")
                return None
            with r:
                self.last_request[netloc] = time.monotonic()
                if r.status_code in (429, 503) and attempt == 1:
                    try:
                        pause = min(int(r.headers.get("Retry-After", 5)), 30)
                    except ValueError:
                        pause = 5
                    print(f"   ! HTTP {r.status_code}, retrying in {pause}s")
                    time.sleep(pause)
                    continue
                if r.status_code != 200:
                    self.stats["http_errors"] += 1
                    return None
                if "html" not in r.headers.get("Content-Type", "").lower():
                    self.stats["not_html"] += 1
                    return None
                try:
                    if int(r.headers.get("Content-Length", 0)) > MAX_BYTES:
                        self.stats["too_big"] += 1
                        return None
                except ValueError:
                    pass
                body = r.content
                if len(body) > MAX_BYTES:
                    self.stats["too_big"] += 1
                    return None
                return r.url, body
        return None

    # -- main loop -----------------------------------------------------------
    def crawl(self):
        started = time.time()
        queue, seen, saved_urls = deque(), set(), set()
        if self.skip_existing:
            existing = {r[0] for r in self.conn.execute("SELECT url FROM pages")}
            seen.update(existing)
            saved_urls.update(existing)
        for u in self.seeds:
            if u not in seen:
                seen.add(u)
                queue.append(u)

        total = 0
        while queue and total < self.max_pages:
            url = queue.popleft()
            netloc = urlsplit(url).netloc
            if self.per_domain_saved[netloc] >= self.per_domain:
                continue
            if not self.in_scope(url):
                continue
            if not self.robots_allows(url):
                self.stats["robots_blocked"] += 1
                continue

            got = self._get(url)
            if got is None:
                continue
            final_raw, body = got

            final = normalize_url(final_raw)                  # may differ after redirects
            if final is None:
                continue
            if final != url:
                seen.add(final)
                if final in saved_urls or not self.in_scope(final) or not self.robots_allows(final):
                    continue
            final_netloc = urlsplit(final).netloc
            if self.per_domain_saved[final_netloc] >= self.per_domain:
                continue

            title, text, links = extract(body, final)
            if len(text) < MIN_TEXT_CHARS:
                self.stats["too_short"] += 1
                continue

            database.upsert_page(self.conn, final, title or final, text)
            saved_urls.add(final)
            total += 1
            self.per_domain_saved[final_netloc] += 1
            print(f"[{total:>3}/{self.max_pages}] {final_netloc:<18} {title[:60]}")

            for link in links:
                u = normalize_url(link)
                if u and u not in seen and self.in_scope(u):
                    seen.add(u)
                    queue.append(u)

        self.stats["saved"] = total
        self.stats["seconds"] = round(time.time() - started, 1)
        return total


def main():
    if hasattr(sys.stdout, "reconfigure"):                   # avoid crashes on cp950/cp1252 consoles
        sys.stdout.reconfigure(errors="replace")

    ap = argparse.ArgumentParser(description="Polite BFS crawler -> SQLite")
    ap.add_argument("--seeds", nargs="+", default=SEEDS)
    ap.add_argument("--max-pages", type=int, default=200)
    ap.add_argument("--per-domain", type=int, default=None, help="default: max-pages / number of domains")
    ap.add_argument("--delay-min", type=float, default=0.5)
    ap.add_argument("--delay-max", type=float, default=1.0)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--db", default=str(database.DB_PATH))
    ap.add_argument("--skip-existing", action="store_true", help="skip URLs already saved in DB")
    args = ap.parse_args()

    conn = database.init_db(args.db)
    crawler = Crawler(conn, args.seeds, args.max_pages, args.per_domain,
                      args.delay_min, args.delay_max, args.timeout, args.skip_existing)
    print(f"Crawling {sorted(crawler.domains)}  (max {args.max_pages}, {crawler.per_domain} per domain)")
    try:
        crawler.crawl()
    except KeyboardInterrupt:
        print("\nInterrupted - pages saved so far are kept.")
    print("\nDone:", dict(crawler.stats))
    print("Per domain:", dict(crawler.per_domain_saved))
    print("Pages in database:", database.count_pages(conn))


if __name__ == "__main__":
    main()

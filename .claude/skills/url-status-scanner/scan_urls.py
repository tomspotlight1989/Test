#!/usr/bin/env python3
"""URL status scanner, Python 3.9+, standard library only.

Focused adaptation of Onsite's seo-audit crawler:
https://github.com/jakezward/seo-audit-skill
Copyright (c) 2026 Onsite. See LICENSE and ATTRIBUTION.md.
"""
import argparse
import csv
import gzip
import io
import json
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter, deque
from html.parser import HTMLParser
from pathlib import Path
from urllib import error, parse, request, robotparser

UA = "Mozilla/5.0 (compatible; URLStatusScanner/1.0; read-only audit)"
REDIRECTS = {301, 302, 303, 307, 308}
ASSET = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|svg|ico|css|js|woff2?|ttf|mp[34]|webm|zip|exe|dmg)$", re.I)
UNSAFE_PATH = re.compile(r"/(?:logout|log-out|signout|sign-out|delete|unsubscribe)(?:/|$)", re.I)


def url_key(url):
    """Drop fragments only: preserve paths, slash variants, encoding and queries."""
    return parse.urldefrag(url)[0]


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.base = None
        self.links = []
        self._title = False
        self._anchor = None
        self._regions = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("header", "nav", "footer"):
            self._regions.append(tag)
        if tag == "title":
            self._title = True
        if tag == "base" and not self.base:
            self.base = a.get("href")
        if tag == "a" and a.get("href"):
            self._finish_anchor()
            self._anchor = [a["href"], [], self._regions[-1] if self._regions else "body"]
        if tag == "img" and self._anchor and a.get("alt"):
            self._anchor[1].append(a["alt"])

    def handle_endtag(self, tag):
        if tag == "title":
            self._title = False
        if tag == "a":
            self._finish_anchor()
        if tag in self._regions:
            self._regions = self._regions[:len(self._regions) - 1 - self._regions[::-1].index(tag)]

    def handle_data(self, data):
        if self._title:
            self.title += data
        if self._anchor:
            self._anchor[1].append(data)

    def _finish_anchor(self):
        if self._anchor:
            href, words, region = self._anchor
            self.links.append((href, " ".join(" ".join(words).split()), region))
            self._anchor = None

    def close(self):
        super().close()
        self._finish_anchor()


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Scanner:
    def __init__(self, start, out, max_urls=2000, delay=1, timeout=20,
                 max_redirects=10, obey_robots=False, follow_links=True):
        self.start = url_key(start)
        host = parse.urlsplit(start).hostname or ""
        root = host[4:] if host.startswith("www.") else host
        self.hosts = {root, "www." + root}
        port = parse.urlsplit(start).port
        self.ports = {port} if port else {80, 443}
        self.out = Path(out)
        self.max_urls, self.delay, self.timeout = max_urls, delay, timeout
        self.max_redirects = max_redirects
        self.obey_robots, self.follow_links = obey_robots, follow_links
        self.opener = request.build_opener(NoRedirect)
        self.next_request = 0.0
        self.queue, self.seen = deque(), set()
        self.records, self.edges, self.inlinks = [], set(), {}
        self.limit_hit, self.diagnostics = False, []
        self.robots = robotparser.RobotFileParser()
        self.robots.parse([])

    def in_scope(self, url):
        try:
            p = parse.urlsplit(url)
            return (p.scheme in ("http", "https") and p.hostname in self.hosts
                    and (p.port or (443 if p.scheme == "https" else 80)) in self.ports
                    and not p.username and not p.password)
        except ValueError:
            return False

    def enqueue(self, url):
        url = url_key(url)
        if not self.in_scope(url) or ASSET.search(parse.urlsplit(url).path):
            return
        if url not in self.seen:
            if len(self.seen) >= self.max_urls:
                self.limit_hit = True
                return
            self.seen.add(url)
            self.queue.append(url)

    def fetch(self, url):
        """A paced GET; retries 429/503 once without calling them 404s."""
        for attempt in range(2):
            time.sleep(max(0, self.next_request - time.monotonic()))
            started = time.monotonic()
            headers, body, status, message = {}, b"", None, ""
            try:
                req = request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
                try:
                    response = self.opener.open(req, timeout=self.timeout)
                except error.HTTPError as exc:
                    response = exc
                with response:
                    status = response.code
                    headers = dict(response.headers.items())
                    body = response.read(2_000_001)
                    encoding = response.headers.get("Content-Encoding", "").lower()
                if encoding == "gzip":
                    with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                        body = stream.read(2_000_001)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
            self.next_request = time.monotonic() + self.delay
            # Header names are case-insensitive even when plain dicts are used.
            headers = {k.lower(): v for k, v in headers.items()}
            hop = {"url": url, "status": status, "location": headers.get("location", ""),
                   "elapsed_ms": round((time.monotonic() - started) * 1000),
                   "error": message, "attempts": attempt + 1}
            if status not in (429, 503) or attempt:
                return hop, headers, body
            retry_after = headers.get("retry-after", "")
            pause = min(30, int(retry_after)) if retry_after.isdigit() else 5
            self.next_request = max(self.next_request, time.monotonic() + pause)

    def follow(self, url):
        chain, visited, current = [], set(), url
        for _ in range(self.max_redirects + 1):
            visited.add(url_key(current))
            hop, headers, body = self.fetch(current)
            chain.append(hop)
            if hop["status"] not in REDIRECTS:
                return chain, headers, body, ""
            if not hop["location"]:
                return chain, headers, body, "redirect_without_location"
            try:
                destination = url_key(parse.urljoin(current, hop["location"]))
            except ValueError:
                return chain, headers, body, "invalid_redirect_target"
            if destination in visited:
                return chain, headers, body, "redirect_loop"
            if not self.in_scope(destination):
                return chain, headers, body, "external_redirect_not_checked"
            if len(chain) > self.max_redirects:
                return chain, headers, body, "redirect_limit"
            current = destination

    def discover_sitemaps(self, read_maps=True):
        origin = parse.urlunsplit((*parse.urlsplit(self.start)[:2], "/", "", ""))
        chain, _, body, problem = self.follow(parse.urljoin(origin, "robots.txt"))
        robots_text = body.decode("utf-8", "replace") if not problem and chain[-1]["status"] == 200 else ""
        self.robots.parse(robots_text.splitlines())
        if not read_maps:
            return
        maps = [line.split(":", 1)[1].strip() for line in robots_text.splitlines()
                if line.lower().startswith("sitemap:")]
        maps = deque(maps or [parse.urljoin(origin, "sitemap.xml"), parse.urljoin(origin, "sitemap_index.xml")])
        done = set()
        while maps and len(done) < 100:
            url = maps.popleft()
            if url in done or not self.in_scope(url):
                continue
            done.add(url)
            chain, _, body, problem = self.follow(url)
            if problem or chain[-1]["status"] != 200:
                self.diagnostics.append({"sitemap": url, "problem": problem or chain[-1]["status"]})
                continue
            try:
                if body.startswith(b"\x1f\x8b"):
                    with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                        body = stream.read(2_000_001)
                root = ET.fromstring(body)
                if root.tag.rsplit("}", 1)[-1] == "sitemapindex":
                    maps.extend(x.text.strip() for x in root.findall("./{*}sitemap/{*}loc") if x.text)
                else:
                    for loc in root.findall("./{*}url/{*}loc"):
                        if loc.text:
                            self.enqueue(loc.text.strip())
            except (ET.ParseError, OSError, EOFError) as exc:
                self.diagnostics.append({"sitemap": url, "problem": str(exc)})
        if maps:
            self.diagnostics.append({"problem": "Sitemap-file limit reached (100); discovery incomplete"})

    @staticmethod
    def category(chain, problem, headers, title):
        status = chain[-1]["status"]
        if problem:
            return problem
        if status is None or chain[-1]["error"]:
            return "network_error"
        if status in (401, 403):
            return "blocked_or_auth_required"
        if headers.get("cf-mitigated") == "challenge" or re.search(r"just a moment|verify you are human", title, re.I):
            return "challenge_or_block"
        if status == 429:
            return "rate_limited"
        if status in (404, 410):
            return "not_found" if status == 404 else "gone"
        if status >= 500:
            return "server_error"
        if status >= 400:
            return "http_error"
        if status >= 300:
            return "other_3xx_review"
        return "redirect_ok" if len(chain) > 1 else "ok"

    def run(self, seeds=(), sitemap=True):
        self.out.mkdir(parents=True, exist_ok=True)
        self.enqueue(self.start)
        for url in seeds:
            self.enqueue(url)
        interrupted = False
        try:
            with (self.out / "pages.jsonl").open("w", encoding="utf-8") as checkpoint:
                if sitemap or self.obey_robots:
                    print("Reading robots/sitemaps…" if sitemap else "Reading robots…", flush=True)
                    self.discover_sitemaps(read_maps=sitemap)
                while self.queue:
                    url = self.queue.popleft()
                    query = parse.parse_qs(parse.urlsplit(url).query)
                    unsafe = UNSAFE_PATH.search(parse.urlsplit(url).path) or any(
                        value.lower() in ("delete", "logout", "unsubscribe", "remove")
                        for key, values in query.items() if key.lower() in ("action", "do") for value in values)
                    if unsafe or (self.obey_robots and not self.robots.can_fetch(UA, url)):
                        row = {"url": url, "first_status": None, "final_status": None, "final_url": url,
                               "category": "skipped_action_link" if unsafe else "skipped_robots",
                               "redirect_count": 0, "title": "", "chain": [], "redirect_target": "", "error": ""}
                    else:
                        chain, headers, body, problem = self.follow(url)
                        parser = Links()
                        html = "html" in headers.get("content-type", "")
                        if html:
                            parser.feed(body.decode("utf-8", "replace"))
                            parser.close()
                        kind = self.category(chain, problem, headers, parser.title)
                        row = {"url": url, "first_status": chain[0]["status"], "final_status": chain[-1]["status"],
                               "final_url": chain[-1]["url"], "category": kind, "title": parser.title.strip(),
                               "redirect_count": len(chain) - 1, "chain": chain,
                               "redirect_target": parse.urljoin(chain[-1]["url"], chain[-1]["location"]) if chain[-1]["location"] else "",
                               "error": chain[-1]["error"]}
                        if html and len(body) > 2_000_000:
                            self.diagnostics.append({"url": url, "problem": "HTML exceeds 2 MB read limit; link discovery partial"})
                        if html and kind in ("ok", "redirect_ok") and row["final_status"] == 200 and self.follow_links:
                            base = parse.urljoin(row["final_url"], parser.base) if parser.base else row["final_url"]
                            for href, text, region in parser.links:
                                if href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
                                    continue
                                try:
                                    target = url_key(parse.urljoin(base, href))
                                    scheme = parse.urlsplit(target).scheme
                                except ValueError:
                                    self.diagnostics.append({"url": row["final_url"], "problem": "Malformed href skipped", "href": href})
                                    continue
                                if scheme not in ("http", "https"):
                                    continue
                                self.edges.add((row["final_url"], target, text, region, "internal" if self.in_scope(target) else "external_not_checked"))
                                self.inlinks.setdefault(target, set()).add(row["final_url"])
                                self.enqueue(target)
                    self.records.append(row)
                    checkpoint.write(json.dumps(row, ensure_ascii=False) + "\n")
                    checkpoint.flush()
                    if len(self.records) % 10 == 0 or row["category"] not in ("ok", "redirect_ok"):
                        print(f"Processed {len(self.records)} | queued {len(self.queue)} | {row['category']} | {url}", flush=True)
        except KeyboardInterrupt:
            interrupted = True
            print("\nInterrupted: saving results checked so far.", flush=True)
        self.write_results(interrupted)
        return interrupted

    def write_results(self, interrupted):
        def safe(value):
            value = "" if value is None else str(value)
            return "'" + value if value.startswith(("=", "+", "-", "@")) else value

        def write_csv(name, fields, rows):
            with (self.out / name).open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                for row in rows:
                    writer.writerow({key: safe(row.get(key)) for key in fields})

        fields = ["url", "first_status", "final_status", "category", "final_url", "redirect_target",
                  "redirect_count", "source_count", "source_urls", "title", "error", "chain"]
        rows = []
        for row in self.records:
            sources = sorted(self.inlinks.get(row["url"], set()))
            rows.append(dict(row, source_count=len(sources), source_urls="\n".join(sources), chain=json.dumps(row["chain"])))
        write_csv("all_urls.csv", fields, rows)
        write_csv("issues.csv", fields, [r for r in rows if r["category"] not in
                  ("ok", "redirect_ok", "external_redirect_not_checked", "skipped_robots", "skipped_action_link")])
        write_csv("redirects.csv", fields, [r for r in rows if r["first_status"] in REDIRECTS])
        write_csv("source_links.csv", ["source_url", "target_url", "anchor_text", "region", "scope"],
                  [dict(zip(["source_url", "target_url", "anchor_text", "region", "scope"], edge)) for edge in sorted(self.edges)])
        fetched = sum(bool(r["chain"]) for r in rows)
        summary = {"start": self.start, "url_records": len(rows), "checked": fetched,
                   "skipped": len(rows) - fetched, "queued_remaining": len(self.queue),
                   "categories": dict(Counter(r["category"] for r in rows)), "url_limit_reached": self.limit_hit,
                   "interrupted": interrupted, "discovery_complete": not (interrupted or self.limit_hit or self.diagnostics),
                   "sitemap_diagnostics": self.diagnostics,
                   "scope": "HTML anchor links and sitemap URLs; www/apex pair only. External redirects are not followed.",
                   "limitations": ["No JavaScript rendering, Google indexing decisions or soft-404 detection.",
                                   "External anchor destinations and image/CSS/JS assets are not checked.",
                                   "Blocked, rate-limited and network-error responses are not labelled 404."]}
        (self.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"Saved {len(rows)} URL records to {self.out}", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("site", help="Website root, e.g. https://example.com/")
    p.add_argument("--out", required=True, help="Output folder")
    p.add_argument("--urls", type=Path, help="Text/CSV URL list; first column, optional URL header")
    p.add_argument("--list-only", action="store_true", help="Check the root and supplied URLs without link/sitemap discovery")
    p.add_argument("--max", type=int, default=2000, dest="max_urls")
    p.add_argument("--delay", type=float, default=1, help="Seconds between GET requests (default 1)")
    p.add_argument("--timeout", type=float, default=20)
    p.add_argument("--obey-robots", action="store_true", help="Skip pages disallowed for this scanner")
    p.add_argument("--overwrite", action="store_true", help="Allow replacing this scanner's output files")
    a = p.parse_args()
    site = a.site if "://" in a.site else "https://" + a.site
    if parse.urlsplit(site).scheme not in ("http", "https") or not parse.urlsplit(site).hostname:
        p.error("site must be an HTTP(S) URL")
    if a.max_urls < 1 or a.delay < 0 or a.timeout <= 0:
        p.error("max and timeout must be positive; delay cannot be negative")
    if (Path(a.out) / "pages.jsonl").exists() and not a.overwrite:
        p.error("output already contains a scan; use a new folder or --overwrite")
    seeds = []
    if a.urls:
        with a.urls.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.reader(stream):
                if row and row[0].strip().startswith(("https://", "http://")):
                    seeds.append(row[0].strip())
    scanner = Scanner(site, a.out, a.max_urls, a.delay, a.timeout, obey_robots=a.obey_robots,
                      follow_links=not a.list_only)
    interrupted = scanner.run(seeds, sitemap=not a.list_only)
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())

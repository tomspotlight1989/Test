#!/usr/bin/env python3
"""Whole-site crawler for the seo-audit skill. Python 3.9+, standard library only.

Crawls every HTML page it can reach on one site (from the homepage, every sitemap
and any start URLs), records what an auditor needs per page, and writes:

  <out>/pages.jsonl   one JSON object per URL fetched
  <out>/summary.json  site-wide counts and the problem lists the skill turns into findings

Usage:
  python3 crawl.py https://example.com --out audit-example.com [--max 5000] [--workers 6] [--delay 0.1]

It is read-only: GET and HEAD requests only, no forms, no logins. It fetches as a
normal browser by default (so firewalls answer like they do for people) and reads
robots.txt to report which URLs are blocked for Googlebot, without obeying it for
itself, because an audit has to see blocked pages to report them. Use --obey-robots
to skip disallowed URLs instead.
"""
import argparse, gzip, hashlib, json, os, re, sys, time, threading, queue
from collections import Counter, defaultdict
from html.parser import HTMLParser
from urllib import request, parse, robotparser, error

UA_BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36 seo-audit-skill"
SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|avif|svg|ico|css|js|mjs|map|woff2?|ttf|otf|eot|mp4|webm|mp3|wav|zip|gz|rar|7z|dmg|exe|json|xml|txt|csv|xlsx?|docx?|pptx?)$", re.I)
TRACKING = re.compile(r"^(utm_|gclid|fbclid|mc_|ref$|ref_)", re.I)


class Page(HTMLParser):
    """Pulls the SEO-relevant parts out of one HTML document."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = None; self._in_title = False
        self.meta = {}; self.links = []; self.canonical = []; self.hreflang = []
        self.h1 = []; self._h1 = None; self.h2 = 0
        self.imgs = 0; self.imgs_no_alt = []
        self.jsonld = []; self._in_ld = False; self._ld = []
        self.lang = None; self._skip = 0; self.text = []; self.base = None
        self.amphtml = None

    def handle_starttag(self, tag, a):
        a = {k.lower(): (v or "") for k, v in a}
        if tag == "html": self.lang = a.get("lang")
        elif tag == "base" and a.get("href"): self.base = a["href"]
        elif tag == "title" and self.title is None: self._in_title = True; self.title = ""
        elif tag == "meta":
            k = (a.get("name") or a.get("property") or a.get("http-equiv") or "").lower()
            if k: self.meta.setdefault(k, []).append(a.get("content", ""))
        elif tag == "link":
            rel = a.get("rel", "").lower().split()
            if "canonical" in rel: self.canonical.append(a.get("href", ""))
            if "alternate" in rel and a.get("hreflang"): self.hreflang.append((a["hreflang"], a.get("href", "")))
            if "amphtml" in rel: self.amphtml = a.get("href")
        elif tag == "a" and a.get("href"):
            self.links.append((a["href"], a.get("rel", "").lower()))
        elif tag == "img":
            self.imgs += 1
            if "alt" not in a: self.imgs_no_alt.append(a.get("src") or a.get("data-src") or "")
        elif tag == "h1": self._h1 = []
        elif tag == "h2": self.h2 += 1
        elif tag == "script":
            if "ld+json" in a.get("type", "").lower(): self._in_ld = True; self._ld = []
            else: self._skip += 1
        elif tag in ("style", "noscript", "template", "svg"): self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title": self._in_title = False
        elif tag == "h1" and self._h1 is not None:
            self.h1.append(" ".join("".join(self._h1).split())); self._h1 = None
        elif tag == "script":
            if self._in_ld: self._in_ld = False; self.jsonld.append("".join(self._ld))
            elif self._skip: self._skip -= 1
        elif tag in ("style", "noscript", "template", "svg") and self._skip: self._skip -= 1

    def handle_data(self, d):
        if self._in_title: self.title += d
        if self._in_ld: self._ld.append(d); return
        if self._h1 is not None: self._h1.append(d)
        if not self._skip: self.text.append(d)


def norm(url, keep_query=True):
    p = parse.urlsplit(url)
    q = parse.urlencode([(k, v) for k, v in parse.parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)]) if keep_query else ""
    path = p.path or "/"
    return parse.urlunsplit((p.scheme.lower(), p.netloc.lower(), path, q, ""))


def fetch(url, method="GET", ua=UA_BROWSER, timeout=20, max_bytes=8_000_000):
    """One request, no automatic redirects. Returns (status, headers, body, ms, error)."""
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k): return None
    opener = request.build_opener(NoRedirect)
    req = request.Request(url, method=method, headers={"User-Agent": ua, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Encoding": "gzip", "Accept-Language": "en"})
    t = time.time()
    try:
        r = opener.open(req, timeout=timeout)
        status, headers = r.status, r.headers
        body = r.read(max_bytes + 1) if method == "GET" else b""
    except error.HTTPError as e:
        status, headers = e.code, e.headers
        try: body = e.read(max_bytes + 1) if method == "GET" else b""
        except Exception: body = b""
    except Exception as e:
        return None, {}, b"", int((time.time() - t) * 1000), str(e)[:200]
    if headers.get("Content-Encoding", "").lower() == "gzip" and body:
        try: body = gzip.decompress(body)
        except Exception: pass
    return status, headers, body, int((time.time() - t) * 1000), None


def follow(url, ua=UA_BROWSER, hops=10):
    """Follow redirects by hand so the whole path is recorded."""
    chain = []
    cur = url
    for _ in range(hops):
        st, hd, body, ms, err = fetch(cur, ua=ua)
        chain.append({"url": cur, "status": st, "ms": ms, "error": err})
        if st in (301, 302, 303, 307, 308) and hd.get("Location"):
            nxt = parse.urljoin(cur, hd["Location"])
            if nxt in [c["url"] for c in chain]:
                chain.append({"url": nxt, "status": "loop"}); return chain, None, b""
            cur = nxt; continue
        return chain, hd, body
    return chain, None, b""


def read_sitemaps(start, robots_txt, limit=50000):
    """All URLs from robots.txt Sitemap lines and /sitemap.xml, following sitemap indexes."""
    seen, urls, problems = set(), [], []
    todo = [l.split(":", 1)[1].strip() for l in robots_txt.splitlines() if l.lower().startswith("sitemap:")]
    todo = todo or [parse.urljoin(start, "/sitemap.xml"), parse.urljoin(start, "/sitemap_index.xml")]
    while todo and len(urls) < limit:
        sm = todo.pop(0)
        if sm in seen: continue
        seen.add(sm)
        st, hd, body, _, err = fetch(sm)
        if st != 200 or not body:
            problems.append({"sitemap": sm, "status": st, "error": err}); continue
        if sm.endswith(".gz"):
            try: body = gzip.decompress(body)
            except Exception: pass
        xml = body.decode("utf-8", "replace")
        locs = re.findall(r"<loc>\s*(.*?)\s*</loc>", xml, re.S)
        if "<sitemapindex" in xml: todo += locs
        else: urls += [parse.unquote(l) if "%" not in l else l for l in locs]
    return seen, urls, problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("start"); ap.add_argument("--out", required=True)
    ap.add_argument("--max", type=int, default=5000); ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--delay", type=float, default=0.1); ap.add_argument("--obey-robots", action="store_true")
    ap.add_argument("--include-subdomains", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    start = a.start if a.start.startswith("http") else "https://" + a.start
    chain, hd, _ = follow(start)
    home = chain[-1]["url"]
    host = parse.urlsplit(home).netloc.lower()
    root = host[4:] if host.startswith("www.") else host
    same = (lambda h: h == host or h.endswith("." + root) or h == root) if a.include_subdomains else (lambda h: h == host)

    st, _, rb, _, _ = fetch(parse.urljoin(home, "/robots.txt"))
    robots_txt = rb.decode("utf-8", "replace") if st == 200 else ""
    rp = robotparser.RobotFileParser(); rp.parse(robots_txt.splitlines())
    sm_files, sm_urls, sm_problems = read_sitemaps(home, robots_txt)
    in_sitemap = {norm(u) for u in sm_urls}

    q = queue.Queue(); seen = set(); lock = threading.Lock()
    depth = {}; inlinks = defaultdict(set); records = {}; ext_links = Counter()

    def add(u, d, src=None):
        u = norm(u)
        p = parse.urlsplit(u)
        if p.scheme not in ("http", "https") or not same(p.netloc.lower()) or SKIP_EXT.search(p.path): return
        with lock:
            if src: inlinks[u].add(src)
            if u in seen:
                if d is not None and (depth.get(u) is None or d < depth[u]): depth[u] = d
                return
            if len(seen) >= a.max: return
            seen.add(u); depth[u] = d
        q.put(u)

    add(home, 0)
    for u in sm_urls: add(u, None)

    def work():
        while True:
            try: u = q.get(timeout=3)
            except queue.Empty: return
            try:
                if a.obey_robots and not rp.can_fetch("Googlebot", u):
                    records[u] = {"url": u, "skipped": "robots"}; continue
                ch, hdr, body = follow(u)
                final = ch[-1]
                rec = {"url": u, "status": final["status"], "final_url": final["url"] if len(ch) > 1 else None,
                       "redirects": [c["status"] for c in ch[:-1]], "ms": sum(c.get("ms") or 0 for c in ch),
                       "error": final.get("error"), "depth": depth.get(u), "in_sitemap": u in in_sitemap,
                       "robots_blocked_googlebot": not rp.can_fetch("Googlebot", u)}
                if hdr is not None:
                    ctype = hdr.get("Content-Type", "")
                    rec["content_type"] = ctype.split(";")[0]
                    rec["x_robots_tag"] = hdr.get("X-Robots-Tag")
                    rec["bytes"] = len(body)
                    rec["server"] = hdr.get("Server"); rec["cf_ray"] = bool(hdr.get("CF-Ray"))
                    if "html" in ctype and final["status"] == 200:
                        pg = Page()
                        try: pg.feed(body.decode("utf-8", "replace"))
                        except Exception: pass
                        text = " ".join(" ".join(pg.text).split())
                        words = len(re.findall(r"\w+", text))
                        robots = ",".join(pg.meta.get("robots", []) + pg.meta.get("googlebot", [])).lower()
                        types = []
                        for blob in pg.jsonld:
                            try:
                                d = json.loads(blob)
                                stack = d if isinstance(d, list) else [d]
                                while stack:
                                    x = stack.pop()
                                    if isinstance(x, dict):
                                        t = x.get("@type"); types += t if isinstance(t, list) else ([t] if t else [])
                                        stack += [v for v in x.values() if isinstance(v, (dict, list))]
                                    elif isinstance(x, list): stack += x
                            except Exception: types.append("INVALID_JSON")
                        base = pg.base or (final["url"])
                        internal, external, nofollow_int = [], 0, 0
                        for href, rel in pg.links:
                            if href.startswith(("mailto:", "tel:", "javascript:", "#")): continue
                            full = parse.urljoin(base, href.split("#")[0])
                            ph = parse.urlsplit(full).netloc.lower()
                            if same(ph):
                                internal.append(norm(full))
                                if "nofollow" in rel: nofollow_int += 1
                            elif ph: external += 1; ext_links[ph] += 1
                        canon = [parse.urljoin(base, c) for c in pg.canonical]
                        rec.update({
                            "title": (pg.title or "").strip() or None, "title_count": 1 if pg.title is not None else 0,
                            "description": (pg.meta.get("description") or [None])[0], "description_count": len(pg.meta.get("description", [])),
                            "meta_robots": robots or None, "noindex": "noindex" in robots or "noindex" in (rec["x_robots_tag"] or "").lower(),
                            "canonical": canon[0] if canon else None, "canonical_count": len(canon),
                            "h1": pg.h1[:5], "h1_count": len(pg.h1), "h2_count": pg.h2, "words": words,
                            "text_hash": hashlib.md5(text.lower().encode()).hexdigest() if words > 30 else None,
                            "lang": pg.lang, "hreflang": pg.hreflang[:50], "jsonld_types": sorted(set(map(str, types))),
                            "og_title": (pg.meta.get("og:title") or [None])[0], "og_image": (pg.meta.get("og:image") or [None])[0],
                            "twitter_card": (pg.meta.get("twitter:card") or [None])[0], "viewport": bool(pg.meta.get("viewport")),
                            "imgs": pg.imgs, "imgs_no_alt": len(pg.imgs_no_alt), "internal_links": len(internal),
                            "unique_internal_links": len(set(internal)), "external_links": external, "nofollow_internal": nofollow_int,
                            "amphtml": pg.amphtml,
                            "mixed_content": len(re.findall(rb'src=["\']http://', body)) if final["url"].startswith("https") else 0,
                        })
                        for l in set(internal):
                            add(l, depth[u] + 1 if depth.get(u) is not None else None, u)
                records[u] = rec
            finally:
                q.task_done(); time.sleep(a.delay)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(a.workers)]
    for t in threads: t.start()
    q.join()

    # fill depth for sitemap-only URLs that were never linked
    pages = list(records.values())
    for p in pages:
        p["inlinks"] = len(inlinks.get(p["url"], ()))
        p["depth"] = depth.get(p["url"])
    with open(os.path.join(a.out, "pages.jsonl"), "w") as f:
        for p in sorted(pages, key=lambda x: x["url"]): f.write(json.dumps(p) + "\n")

    html = [p for p in pages if p.get("status") == 200 and p.get("title_count") is not None and "words" in p]
    idx = [p for p in html if not p.get("noindex") and not p.get("robots_blocked_googlebot") and (not p.get("canonical") or norm(p["canonical"]) == p["url"])]
    def dupes(key):
        g = defaultdict(list)
        for p in idx:
            v = p.get(key)
            if v: g[v.strip().lower() if isinstance(v, str) else v].append(p["url"])
        return [{"value": k, "urls": v} for k, v in sorted(g.items(), key=lambda x: -len(x[1])) if len(v) > 1]
    tmpl = defaultdict(list)
    for p in idx:
        seg = parse.urlsplit(p["url"]).path.strip("/").split("/")
        tmpl["/" + seg[0] + "/*" if len(seg) > 1 else "/" + seg[0]].append(p)
    thin = []
    for t, ps in tmpl.items():
        if len(ps) < 4: continue
        med = sorted(x["words"] for x in ps)[len(ps) // 2]
        thin += [{"url": x["url"], "words": x["words"], "template": t, "template_median": med} for x in ps if x["words"] < 0.25 * med or x["words"] < 50]
    linked = {u for u, s in inlinks.items() if s}
    broken_links = defaultdict(list)
    for p in pages:
        if isinstance(p.get("status"), int) and p["status"] >= 400:
            for src in inlinks.get(p["url"], ()): broken_links[p["url"]].append(src)
    redirect_targets = [p for p in pages if p.get("redirects") and p.get("inlinks")]

    summary = {
        "start": start, "home": home, "host": host, "crawled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "limit_reached": len(seen) >= a.max, "max": a.max,
        "robots_txt": robots_txt[:5000], "sitemaps": sorted(sm_files), "sitemap_problems": sm_problems, "sitemap_urls": len(in_sitemap),
        "fetched": len(pages), "html_200": len(html), "indexable": len(idx),
        "status_counts": dict(Counter(str(p.get("status")) for p in pages)),
        "templates": {t: len(ps) for t, ps in sorted(tmpl.items(), key=lambda x: -len(x[1]))},
        "depth_counts": dict(Counter(str(p.get("depth")) for p in pages)),
        "problems": {
            "non_200_in_sitemap": [{"url": p["url"], "status": p.get("status")} for p in pages if p.get("in_sitemap") and p.get("status") != 200],
            "noindex_in_sitemap": [p["url"] for p in html if p.get("in_sitemap") and p.get("noindex")],
            "canonicalised_in_sitemap": [{"url": p["url"], "canonical": p["canonical"]} for p in html if p.get("in_sitemap") and p.get("canonical") and norm(p["canonical"]) != p["url"]],
            "indexable_not_in_sitemap": [p["url"] for p in idx if not p.get("in_sitemap")],
            "orphans_in_sitemap": [p["url"] for p in pages if p.get("in_sitemap") and p["url"] not in linked and p["url"] != norm(home)],
            "broken_internal_links": [{"url": u, "status": next((p.get("status") for p in pages if p["url"] == u), None), "linked_from": sorted(s)[:20], "sources": len(s)} for u, s in broken_links.items()],
            "redirected_internal_links": [{"url": p["url"], "hops": p["redirects"], "to": p.get("final_url"), "sources": p["inlinks"]} for p in redirect_targets],
            "missing_title": [p["url"] for p in idx if not p.get("title")],
            "multiple_titles_or_descriptions": [p["url"] for p in idx if (p.get("title_count") or 0) > 1 or (p.get("description_count") or 0) > 1],
            "missing_description": [p["url"] for p in idx if not p.get("description")],
            "duplicate_titles": dupes("title"), "duplicate_descriptions": dupes("description"), "duplicate_content": dupes("text_hash"),
            "missing_h1": [p["url"] for p in idx if not p.get("h1_count")],
            "multiple_canonicals": [p["url"] for p in html if (p.get("canonical_count") or 0) > 1],
            "canonical_other_host": [{"url": p["url"], "canonical": p["canonical"]} for p in html if p.get("canonical") and parse.urlsplit(p["canonical"]).netloc.lower() != host],
            "thin_vs_template": thin,
            "deep_pages": [{"url": p["url"], "depth": p["depth"]} for p in idx if isinstance(p.get("depth"), int) and p["depth"] > 3],
            "blocked_for_googlebot": [p["url"] for p in pages if p.get("robots_blocked_googlebot")],
            "images_without_alt": sorted([{"url": p["url"], "count": p["imgs_no_alt"], "of": p["imgs"]} for p in idx if p.get("imgs_no_alt")], key=lambda x: -x["count"])[:100],
            "no_og_image": [p["url"] for p in idx if not p.get("og_image")],
            "no_viewport": [p["url"] for p in idx if not p.get("viewport")],
            "mixed_content": [p["url"] for p in html if p.get("mixed_content")],
            "slow_html": sorted([{"url": p["url"], "ms": p["ms"]} for p in html if p.get("ms", 0) > 1500], key=lambda x: -x["ms"])[:50],
            "large_html": [{"url": p["url"], "bytes": p["bytes"]} for p in html if p.get("bytes", 0) > 2_000_000],
            "errors": [{"url": p["url"], "error": p.get("error")} for p in pages if p.get("error")],
        },
        "jsonld_types": dict(Counter(t for p in idx for t in p.get("jsonld_types", []))),
        "top_external_hosts": ext_links.most_common(20),
    }
    summary["counts"] = {k: len(v) for k, v in summary["problems"].items()}
    with open(os.path.join(a.out, "summary.json"), "w") as f: json.dump(summary, f, indent=1)
    print(json.dumps({"fetched": summary["fetched"], "indexable": summary["indexable"], "sitemap_urls": summary["sitemap_urls"],
                      "status_counts": summary["status_counts"], "limit_reached": summary["limit_reached"], "counts": summary["counts"]}, indent=1))


if __name__ == "__main__":
    main()

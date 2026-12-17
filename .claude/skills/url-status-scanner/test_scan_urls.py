"""Local fixture tests; no public website is crawled."""
import csv
import json
import tempfile
import threading
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

from scan_urls import Scanner


class Fixture(BaseHTTPRequestHandler):
    hits = Counter()

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.hits[self.path] += 1
        path = urlsplit(self.path).path
        if path == "/robots.txt":
            body = f"User-agent: *\nDisallow: /blocked-by-robots\nSitemap: {self.server.base}/sitemap.xml\n"
            return self.send(200, body, "text/plain")
        if path == "/sitemap.xml":
            return self.send(200, f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{self.server.base}/orphan</loc></url></urlset>', "application/xml")
        if path == "/":
            return self.send(200, '<title>Fixture</title><nav><a href="/missing">Missing</a></nav><a href="/redirect">Redirect</a><a href="/later">Later source</a><a href="/loop-a">Loop</a><a href="/no-location">No Location</a><a href="/external">Account</a><a href="/auth">Auth</a><a href="/rate">Rate</a><a href="/query?x=1%2F2&amp;x=2&amp;a=">Query</a><a href="/logout">Logout</a><a href="/blocked-by-robots">Robots</a><a href="/missing">=SUM(1,2)</a>')
        if path in ("/missing", "/orphan"):
            return self.send(404, "<title>Missing</title>")
        if path == "/redirect":
            return self.send(301, "", location="/ok")
        if path == "/loop-a":
            return self.send(302, "", location="/loop-b")
        if path == "/loop-b":
            return self.send(302, "", location="/loop-a")
        if path == "/no-location":
            return self.send(302, "<title>Unusual response</title>")
        if path == "/external":
            return self.send(302, "", location=f"http://localhost:{self.server.server_port}/private")
        if path == "/auth":
            return self.send(403, "<title>Forbidden</title>")
        if path == "/rate":
            return self.send(429, "<title>Rate limited</title>", retry="0")
        if path == "/later":
            return self.send(200, '<a href="/missing">Also missing</a>')
        return self.send(200, "<title>OK</title>")

    def send(self, code, body, content_type="text/html", location=None, retry=None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if location:
            self.send_header("Location", location)
        if retry is not None:
            self.send_header("Retry-After", retry)
        self.end_headers()
        self.wfile.write(data)


class ScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.server.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        Fixture.hits.clear()

    def test_statuses_redirects_sources_and_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            s = Scanner(self.server.base + "/", directory, delay=0, timeout=2, obey_robots=True)
            self.assertFalse(s.run())
            rows = {urlsplit(r["url"]).path: r for r in s.records}
            self.assertEqual(rows["/missing"]["category"], "not_found")
            self.assertEqual(rows["/orphan"]["category"], "not_found")
            self.assertEqual(rows["/redirect"]["first_status"], 301)
            self.assertEqual(rows["/redirect"]["final_status"], 200)
            self.assertEqual(rows["/redirect"]["category"], "redirect_ok")
            self.assertEqual(rows["/loop-a"]["category"], "redirect_loop")
            self.assertEqual(rows["/no-location"]["category"], "redirect_without_location")
            self.assertEqual(rows["/external"]["category"], "external_redirect_not_checked")
            self.assertEqual(rows["/auth"]["category"], "blocked_or_auth_required")
            self.assertEqual(rows["/rate"]["category"], "rate_limited")
            self.assertEqual(rows["/rate"]["chain"][0]["attempts"], 2)
            self.assertEqual(rows["/logout"]["category"], "skipped_action_link")
            self.assertEqual(rows["/blocked-by-robots"]["category"], "skipped_robots")
            self.assertNotIn("/private", Fixture.hits)
            self.assertNotIn("/logout", Fixture.hits)
            self.assertNotIn("/blocked-by-robots", Fixture.hits)
            self.assertIn("/query?x=1%2F2&x=2&a=", Fixture.hits)
            with (Path(directory) / "issues.csv").open(encoding="utf-8-sig", newline="") as stream:
                issues = list(csv.DictReader(stream))
            missing = next(r for r in issues if r["url"].endswith("/missing"))
            self.assertEqual(missing["source_count"], "2")
            self.assertIn(self.server.base + "/later", missing["source_urls"])
            with (Path(directory) / "source_links.csv").open(encoding="utf-8-sig", newline="") as stream:
                edges = list(csv.DictReader(stream))
            self.assertTrue(any(e["anchor_text"].startswith("'=SUM") for e in edges))
            self.assertTrue(any(e["region"] == "nav" for e in edges))
            self.assertEqual(len((Path(directory) / "pages.jsonl").read_text().splitlines()), len(s.records))

    def test_limit_is_reported_as_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            s = Scanner(self.server.base + "/", directory, max_urls=3, delay=0, timeout=2)
            s.run(sitemap=False)
            summary = json.loads((Path(directory) / "summary.json").read_text())
            self.assertEqual(summary["checked"], 3)
            self.assertTrue(summary["url_limit_reached"])
            self.assertFalse(summary["discovery_complete"])

    def test_network_error_is_not_404(self):
        chain = [{"url": "https://example.com/", "status": None, "error": "timeout"}]
        self.assertEqual(Scanner.category(chain, "", {}, ""), "network_error")

    def test_interruption_keeps_checkpoint_and_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            s = Scanner(self.server.base + "/", directory, delay=0, timeout=2)
            original = s.follow

            def interrupt_second(url):
                if url.endswith("/missing"):
                    raise KeyboardInterrupt
                return original(url)

            with patch.object(s, "follow", side_effect=interrupt_second):
                self.assertTrue(s.run(sitemap=False))
            summary = json.loads((Path(directory) / "summary.json").read_text())
            self.assertTrue(summary["interrupted"])
            self.assertFalse(summary["discovery_complete"])
            self.assertEqual(summary["checked"], 1)
            self.assertEqual(len((Path(directory) / "pages.jsonl").read_text().splitlines()), 1)
            self.assertTrue((Path(directory) / "issues.csv").exists())

    def test_list_mode_can_still_obey_robots(self):
        with tempfile.TemporaryDirectory() as directory:
            s = Scanner(self.server.base + "/", directory, delay=0, timeout=2,
                        obey_robots=True, follow_links=False)
            s.run([self.server.base + "/blocked-by-robots"], sitemap=False)
            self.assertEqual(len(s.records), 2)
            self.assertEqual(s.records[1]["category"], "skipped_robots")
            self.assertNotIn("/sitemap.xml", Fixture.hits)
            self.assertNotIn("/blocked-by-robots", Fixture.hits)

    def test_challenge_is_not_a_content_failure(self):
        chain = [{"status": 503, "error": ""}]
        self.assertEqual(Scanner.category(chain, "", {"cf-mitigated": "challenge"}, "Just a moment"), "challenge_or_block")


if __name__ == "__main__":
    unittest.main()

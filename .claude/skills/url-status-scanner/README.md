# URL status scanner for Claude Code

A reusable version of the page-status checking used in your SEO audits. Runs with Python 3.9+ and **no pip packages**. A working Python installation is required; some macOS installations have only a developer-tools stub at `python3`.

## Scan a site

Unzip this folder, open it in Claude Code, and use the included `CLAUDE_CODE_PROMPT.md`. Or run:

```bash
python3 scan_urls.py https://consultivutilities.com/ --out results/consultiv
```

The scanner reads robots.txt and XML sitemaps, then follows internal HTML links. It includes the website's `www` and non-`www` variants. It checks links to documents such as PDFs, but skips image, CSS, JavaScript and common media/download assets.

It prints progress, saves a JSONL checkpoint after each URL, and produces:

| File | Contents |
|---|---|
| `issues.csv` | 404s, 410s, server errors, redirect problems and responses requiring review. Filter `category` to distinguish them. |
| `all_urls.csv` | Every processed URL, first and final status, redirect chain and source pages. |
| `source_links.csv` | Each discovered link, its source page, anchor text and region such as navigation or footer. External links are labelled but not checked. |
| `redirects.csv` | Redirecting URLs, their paths and outcomes. Working redirects are included for reference. |
| `pages.jsonl` | One record per processed URL, written immediately. |
| `summary.json` | Counts, URL-limit/interruption flags, sitemap diagnostics and scope limitations. |

**A redirect to a working page is not a 404.** Likewise, 403, rate limits, network failures, external account redirects and 302 responses without a Location header have their own categories. `source_count` counts distinct referring pages, not repeated links on the same page.

URLs retain query parameters, encoding and slash variants. Fragments are removed for fetching. CSV cells beginning with spreadsheet-formula characters are escaped; exact fetched URLs remain available in `pages.jsonl`.

## Check a supplied URL list

Put one URL per line in `urls.txt`, or use a CSV with URLs in its first column:

```bash
python3 scan_urls.py https://consultivutilities.com/ \
  --urls urls.txt --list-only --out results/url-list
```

List-only mode checks the root and supplied in-scope URLs. It does not crawl sitemaps or outgoing links, so it cannot discover referring pages. Outside-host entries are ignored. Without `--list-only`, supplied URLs are added to the full crawl.

## Useful options

```bash
# Bound the crawl and respect robots.txt exclusions:
python3 scan_urls.py https://example.com/ --max 500 --obey-robots --out results/example

# Adjust request spacing and timeout:
python3 scan_urls.py https://example.com/ --delay 2 --timeout 15 --out results/slower
```

The default is at most 2,000 discovered URLs, one second between GET requests, and a 20-second timeout. Redirect hops and sitemap requests use the same pacing. A 429/503 is retried once, respecting a numeric Retry-After up to 30 seconds.

Press **Ctrl+C** to stop and export the results already checked. The summary marks the scan as interrupted. Checkpoints are evidence files, not an automatic resume feature. Existing scanner output is protected: choose a new output folder, or explicitly pass `--overwrite`.

The default audit mode reads robots.txt for sitemap discovery but does not skip disallowed pages. Use `--obey-robots` for a crawl that honours its disallow rules. The scanner uses GET requests only; it skips common logout/delete/unsubscribe action links and never fills forms or signs into accounts.

## What this does not establish

- It does not render JavaScript, identify soft 404s returning HTTP 200, or determine Google's indexing decisions.
- A firewall response or timeout is a result requiring review, not proof of an outage for ordinary visitors or verified Googlebot.
- External redirects stop at the boundary, so a separate login portal is not accidentally treated as broken website content.
- HTML/sitemap bodies are limited to 2 MB per read; sitemap discovery is limited to 100 files. Limits and parse failures are disclosed in the summary.
- Confirm important failures with a second request/browser check before changing live links or redirects.

## Original source and tests

- `upstream_crawl.py` is the original, unchanged crawler from the installed SEO skill snapshot. It writes the fuller SEO `pages.jsonl` and `summary.json` dataset.
- `scan_urls.py` is the focused adaptation with CSVs, exact URL preservation, full referring-link records, original/final statuses, progress and interruption handling.
- `test_scan_urls.py` checks redirect classification, 404s, source tracking, query preservation, scope, rate limits and crawl limits using a local fixture website.

Run tests with:

```bash
python3 -m unittest discover -s . -p 'test_*.py' -v
```

The example CSV in `examples/` is taken from the completed Consultiv audit, not a new scan performed by this standalone tool.

Source, credits, changes and licensing are documented in `ATTRIBUTION.md` and `LICENSE`.

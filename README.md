# UK Energy /last30days

A Claude Code skill for researching the UK energy industry using real
signals from the last 30 days, adapted from
[mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill).

Instead of relying on editorial curation, it aggregates what Reddit, Hacker
News, GOV.UK/Ofgem, UK trade press, prediction markets, and (optionally)
social platforms have actually said about a topic recently, ranks it by
engagement and freshness, and turns it into a saved markdown guide under
[`guides/`](guides/).

## Quick start

```bash
cd .claude/skills/uk-energy-last30days
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/uk_energy_search.py "offshore wind CfD auction" --emit summary
```

No API keys are required for Reddit, Hacker News, GitHub, arXiv, Polymarket,
Bluesky, GOV.UK, UK trade press, Techmeme, or StockTwits. X, YouTube,
TikTok, Instagram, Threads, LinkedIn, Pinterest, Perplexity, and Brave
Search are supported too, but need credentials — see
[`docs/SOURCES.md`](.claude/skills/uk-energy-last30days/docs/SOURCES.md) and
[`docs/SETUP.md`](.claude/skills/uk-energy-last30days/docs/SETUP.md).

## Using it inside Claude Code

Open this repo in Claude Code and invoke the skill directly:

```
/uk-energy-last30days offshore wind CfD auction
```

Claude runs the pipeline, reads its ranked/structured output, writes the
narrative guide, and saves it to `guides/<topic-slug>.md`. The full
step-by-step contract is in
[`.claude/skills/uk-energy-last30days/SKILL.md`](.claude/skills/uk-energy-last30days/SKILL.md).

## URL status scanner

A second skill checks any website for broken URLs, server errors and
redirect problems, and reports which pages link to them. Python 3.9+,
no dependencies:

```
/url-status-scanner https://example.com/
```

Or run it directly; CSV and JSON results land in the git-ignored `results/`
folder:

```bash
python3 .claude/skills/url-status-scanner/scan_urls.py https://example.com/ --out results/example.com
```

See [`.claude/skills/url-status-scanner/README.md`](.claude/skills/url-status-scanner/README.md)
for options and output files. It is an adaptation of
[jakezward/seo-audit-skill](https://github.com/jakezward/seo-audit-skill),
licensed CC BY-NC-SA 4.0 (see its `ATTRIBUTION.md` and `LICENSE`).

## Repo layout

```
.claude/skills/url-status-scanner/
  SKILL.md              Instructions Claude follows for a scan
  scan_urls.py          The scanner (standard library only)
  test_scan_urls.py     Local fixture tests
.claude/skills/uk-energy-last30days/
  SKILL.md              Instructions Claude follows when the skill runs
  scripts/               The research pipeline (fetch → dedupe → score)
  docs/                  Source list and credential setup
  tests/                 pytest suite (mocked HTTP, no live network needed)
guides/                  Generated research guides land here
results/                 Scanner output (git-ignored)
```

## Running the tests

URL scanner (no setup needed):

```bash
python3 -m unittest discover -s .claude/skills/url-status-scanner -p 'test_*.py' -v
```

UK energy skill:

```bash
cd .claude/skills/uk-energy-last30days
source .venv/bin/activate  # after the quick-start setup above
python -m pytest tests/ -v
```

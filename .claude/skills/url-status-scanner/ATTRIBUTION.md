# Source and changes

Original project: [Onsite SEO skills / jakezward/seo-audit-skill](https://github.com/jakezward/seo-audit-skill).

Original crawler: [skills/seo-audit/scripts/crawl.py](https://github.com/jakezward/seo-audit-skill/blob/main/skills/seo-audit/scripts/crawl.py).

Copyright (c) 2026 Onsite, https://onsite.so.

The included `upstream_crawl.py` is an unchanged copy from the repository snapshot downloaded for this chat on 15 December 2026. This standalone package was prepared on 17 December 2026.

Changes in `scan_urls.py`: narrowed to URL-response checking; preserves query strings and slash variants; records first/final statuses and complete redirect paths; classifies blocked and network responses separately; stops at external redirect destinations; exports source/anchor records and CSV reports; adds progress, per-URL checkpoints and graceful interruption. The focused scanner uses an independent implementation of the same Python-standard-library crawling approach. README, Claude Code prompt and local fixture tests were added.

The upstream licence, including its additional permission for company work and paid client deliverables, is reproduced unchanged in `LICENSE`. This adaptation is distributed under those same terms: [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/), with the upstream additional permission. Retain this credit, changes notice and licence when sharing the package.

Added in this repository (17 December 2026): `SKILL.md`, which turns `CLAUDE_CODE_PROMPT.md` into a Claude Code skill that takes any website as its argument (`/url-status-scanner <website>`) and writes results under the repository's git-ignored `results/` folder. The other package files are unchanged.

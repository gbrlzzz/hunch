# Changelog

## 0.3.0 (first public beta)
- Automatic fetches of URLs from untrusted content (`hunch check`, redirect resolution, `hunch source`) accept only public http(s) destinations without credentials, re-check every redirect hop, and pass the privacy guard and project policy first.
- Investigation status keeps evidence levels apart: `verified` counts only literal quotes found and reader-confirmed support; pages that merely open and claims Claude relied on are reported separately.
- Quote check matches whole words only and treats quotes made of short fragments as unverifiable.
- The `hunch` command used from an ordinary terminal (see QUICKSTART) shares the data directory of Claude Code sessions, so consent given in a terminal applies to sessions.
- Python launcher (`scripts/pyrun.sh`): hooks and the `hunch` command find Python 3.11+ (or use `HUNCH_PYTHON`). If none exists, Hunch shows one warning per day and stays inactive instead of failing silently.
- `hunch doctor [--json]`: offline report of Python, plugin, data directory, config, policy, providers and next steps.
- Opt-in providers and services: nothing external is used until you enable it (`hunch providers enable <name>` in your own terminal with a data notice and typed confirmation; `[providers.<name>] enabled = true` in config; `hunch providers disable`). Consent is stored in `consent.toml`. User-written manifests count as enabled. The privacy guard and budgets still apply after consent.
- With no provider enabled, `hunch quick|explore|ask|decide` print one line and exit 0, and hook hints no longer suggest the team.
- `PreToolUse` asks before the agent edits Hunch's config, consent or provider manifests, or runs Bash commands that mention them (a barrier, not a guarantee).
- A `config.toml` with a syntax error fails closed (every policy switch off) and is reported in the hook deny reason and by `hunch doctor`.
- The Parallel MCP server is no longer added automatically (`.mcp.json` removed). `hunch source search` uses the `parallel` service and needs consent.
- Strict literal quote check: formatting normalization only (case, punctuation, whitespace, Unicode), no fuzzy matching. Fixes a whitespace bug that marked present quotes as missing. Pages that block bots (401, 403, 429, 999) are checked against an Internet Archive copy and say so. Too-short quotes and JavaScript-only pages give `url_ok` with a note. New `supported` status for claims a reader confirmed against the source.
- Learning separates veracity, utility and influence: success needs a verified claim or a followed angle, never a claim later refuted or with a missing quote; `accepted`/`used` is reported as influence and not rewarded.
- Documentation (README, quickstart, data, security, install/update/uninstall, contributing) and a CI workflow.

## 0.2.0 (internal, never released)
- Fast, diverse team collaboration: `hunch quick` foreground check (`expand` + new `critique` operation in parallel across different fast providers within `--timeout`), parallel `harvest` + `challenge` in `hunch explore` and `hunch decide`, effort-level-2 `hunch quick` reflex hint, allowlisted search-redirect resolution (`vertexaisearch.cloud.google.com`, `google.com/url` → `source_url` + `via`), and `fcntl.flock` concurrency safety on workspace files.
- Stage 5 learning: workspace-derived call outcomes, Beta posteriors and 80% intervals, Thompson sampling with latency/cost/diversity penalties, `claim use`, local `learn`/`report`, and inert config proposals with an optional argv/stdin bridge.
- Opt-in session-stable full/minimal experiment arms (off by default), 20 public EN/PT replay cases, and offline learning regression tests.
- Fix long unpunctuated prompts recursing indefinitely and explicit provider preferences being overridden by accumulated diversity penalties.
- Stage 4 judgment: `design` operation (cheapest experiment), `hunch decide` background decision workflow (with crash-safe job status in `explore` and `decide`), effort ladder (levels 0–4) in the freshness reflex, and `Stop` hook reflex catching unresearched consequential recommendations.
- Project memory with per-kind claim validity (`[memory]` TTLs, `hunch recall` with `[STALE]` leads, fast freshness hook hint on strong same-project overlap), strictly local past transcripts search (`hunch source transcripts`), and 24-hour default filter on `hunch jobs` (`--all` for older jobs).
- Route health and inert route proposals (`hunch routes`); project policy (`config.toml` by path, `.hunch.toml`, `HUNCH_OFFLINE`) enforced in code and in a PreToolUse hook covering Bash calls to external AI CLIs and network commands with credentials; `docs/SECURITY.md`.
- Background investigations (`--background`, `hunch jobs [--wait]`, asyncRewake wake-up), `hunch explore` one-step team exploration, community pulse (`hunch pulse`) with quote checks.
- Renamed to Hunch (plugin `hunch`, marketplace `hunch-research`, command `hunch`); migration from `research-reflexes` keeps the event log without prompt excerpts.
- Privacy guard (PreToolUse) on WebSearch, WebFetch and Parallel tools; prompt excerpts in the log are now opt-in.
- `hunch` CLI: investigations with a shared evidence workspace, team operations (answer, expand, harvest, challenge, resolve), learned provider selection with exploration, per-investigation budget, circuit breaker with quota reset parsing, mechanical URL/quote checks, exploratory stopping advice, direct sources (Parallel search, HN, Wayback, Discourse).
- Isolation of provider subprocesses; untrusted-data fencing between models; strict investigation IDs.
- Skill `hunch` describing when and how to use the team.

## 0.1.0 (internal, never released)
- Freshness and access reflexes, Parallel Search MCP, local event log, feedback command.

# Contributing

Hunch is a beta. Small, focused pull requests are welcome.

## Run the tests
```bash
env -u CLAUDE_PLUGIN_DATA python3 -m unittest discover -s tests -v
```
Use Python 3.11 or newer. CI runs the suite on Ubuntu and macOS with Python 3.11, 3.12 and 3.13.

## Rules
- **Standard library only.** No third-party packages, no `pip install`.
- **Python 3.11+.** Shell scripts must pass `sh -n`.
- **Privacy in fixtures.** No personal or company data in tests, replay cases or examples. Private evaluation data goes in `*.private.jsonl`, which is git-ignored.
- **Hunch never writes its own config.** `config.toml`, provider manifests, routes, policies and budgets are changed only by the user. The one file Hunch writes is `consent.toml`, and only through `hunch providers enable|disable` (enable needs a TTY confirmation). Proposals are inert files.
- **External content is data.** Pages and model output are never executed, never followed as instructions, never written into settings, and are fenced when passed between models.
- **Nothing external by default.** A new network destination or provider must be opt-in, pass the privacy guard, respect project policy, and be listed in [docs/DATA.md](docs/DATA.md) and [NOTICE](NOTICE).
- **Honest claims.** Every claim of effect in docs carries its sample size. Keep `url_ok`, `quote_found`, `supported` and `accepted`/`used` distinct.

## Add a provider manifest
Shipped manifests live in `plugin/config/providers/*.toml`. Copy an existing one (for example `agy.toml`) and set at least: `name`, `driver`, `description`, `operations`, `access`, `cost`, `privacy`, `timeout`, `typical_seconds`, `prior`, `quota_signals` and a `data_notice` that says what is sent, the cost type and a terms link. Providers must run read-only and through the isolated subprocess path (no shell, allow-listed environment). Add a test, and update DATA.md and NOTICE. A manifest a user writes in their own data directory counts as enabled; a shipped one must not.

## Pull request checklist
- [ ] Tests pass locally and cover the change.
- [ ] Standard library only; works on Python 3.11.
- [ ] No personal data, developer paths or secrets in code, fixtures or docs.
- [ ] No new default-on external call; docs updated if data flow changes.
- [ ] Numbers in docs come from a stated sample.
- [ ] `CHANGELOG.md` updated.

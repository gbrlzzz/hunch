# Install, update and uninstall

## Install
```bash
claude plugin marketplace add gbrlzzz/hunch
claude plugin install hunch@hunch-research
claude plugin list | grep hunch
# then, inside a Claude Code session: ! hunch doctor
```
Restart Claude Code afterwards. Hunch needs Python 3.11+ (see [QUICKSTART.md](QUICKSTART.md)).

## Update
```bash
claude plugin marketplace update hunch-research && claude plugin update hunch@hunch-research
```
Restart Claude Code. Check the version with `claude plugin list`. Your data directory and consent records are kept.

## Roll back to a version
Pin the marketplace to a release tag (or any commit) and reinstall:
```bash
claude plugin uninstall hunch@hunch-research --keep-data
claude plugin marketplace remove hunch-research
claude plugin marketplace add "gbrlzzz/hunch#v0.3.0"
claude plugin install hunch@hunch-research
```
`--keep-data` keeps your config, consent, logs and investigations. To follow the latest release again, add the marketplace without `#...`.

## Temporary off switches
These keep everything installed.
```bash
claude plugin disable hunch@hunch-research
claude plugin enable hunch@hunch-research
```
Inside a session: `/hunch:feedback quiet 120` (quiet for 120 minutes). To stop all external calls from Hunch, set `HUNCH_OFFLINE=1` or switch off providers with `hunch providers disable <name>`.

## Uninstall
```bash
claude plugin uninstall hunch@hunch-research --keep-data   # keeps the data directory
claude plugin uninstall hunch@hunch-research               # deletes the data directory
claude plugin marketplace remove hunch-research
```
The data directory is `~/.claude/plugins/data/hunch-hunch-research/`. Without `--keep-data`, uninstall deletes it, including investigations and `consent.toml`. Hunch writes nothing outside the plugin cache and that directory.

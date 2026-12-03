# Quickstart

Five minutes, no accounts or keys needed.

## 1. Install

You need Claude Code and Python 3.11 or newer somewhere on the machine (it does not have to be your default `python3`).

```bash
claude plugin marketplace add gbrlzzz/hunch
claude plugin install hunch@hunch-research
```

Restart Claude Code.

## 2. Check it

Inside a Claude Code session, type:

```text
! hunch doctor
```

It runs offline and shows the Python it found, your data directory, the policy for the current folder, which optional providers are installed or enabled (none are enabled at first) and what works right away.

The `hunch` command is on the PATH only inside Claude Code sessions. To use it in an ordinary terminal (needed for `hunch providers enable`), add an alias:

```bash
alias hunch='sh ~/.claude/plugins/marketplaces/hunch-research/plugin/bin/hunch'
```

If Hunch cannot find Python 3.11+, it shows one warning per day and stays inactive. Install one (for example `brew install python@3.12`, or your distribution's `python3.12`) or set `HUNCH_PYTHON=/path/to/python3.12`.

## 3. Try it

Ask Claude something that depends on current information:

> What are people using right now for background jobs in Python web apps?

Claude should check sources before answering and end with what it checked. Say "just answer" when you do not want that.

You can also query public sources directly:

```text
! hunch source hn "sqlite in production"
```

## 4. Optional: let other models help

Only if you already use one of them. In your own terminal (with the alias above):

```bash
hunch providers enable gemini-api   # or agy, claude, codex; parallel for the Parallel search service
```

Hunch shows what will be sent, where, the cost type and the terms, and asks you to type the name to confirm. From then on Claude can use `hunch quick`, `explore` and `decide` when a question calls for it. `hunch providers disable <name>` turns it off. What each one receives: [DATA.md](DATA.md).

## 5. Tell it when it is wrong

```text
/hunch:feedback hit      # the note helped
/hunch:feedback wrong    # it fired and should not have
/hunch:feedback miss     # it should have fired and did not
/hunch:feedback quiet 120   # pause the reflexes for 120 minutes
```

## Turn it off or remove it

```bash
claude plugin disable hunch@hunch-research      # keep it installed, inactive
claude plugin uninstall hunch@hunch-research    # also deletes local data; add --keep-data to keep it
claude plugin marketplace remove hunch-research
```

Updates and rollback: [ROLLBACK.md](ROLLBACK.md).

## Advanced (optional)

Settings live in `~/.claude/plugins/data/hunch-hunch-research/config.toml`, which only you edit:

```toml
# The guard covers WebSearch, WebFetch, Parallel tools, curl-like Bash commands and Hunch's own calls.
# It cannot see other tools, MCP servers or what you paste elsewhere.
[privacy]
block_terms = ["Project X"]      # blocked in the searches, fetches and prompts Hunch's guard checks
redact_terms = ["MyCompany"]     # removed from Hunch's own queries; guarded searches containing it are blocked

[[policy.project]]               # for example, work repositories
path = "~/work"
external_providers = false
anthropic_providers = false
sources = false

[providers.gemini-api]
enabled = true                   # same effect as `hunch providers enable gemini-api`
key_file = "~/.config/gemini.env"   # a file containing GEMINI_API_KEY=...

[team]
prefer = []
never = []
```

Budgets, memory and logging options are documented in [the defaults](../plugin/config/defaults.toml). A repository can also commit a `.hunch.toml` that only restricts.

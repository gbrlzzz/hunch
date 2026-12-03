# Security and privacy model

Hunch sends research questions to public sources and, only after you opt in per provider, to other AI providers. Per-destination detail is in [DATA.md](DATA.md). This page says exactly what is enforced in code, what is only a convention, and what is out of Hunch's reach.

## Enforced in code
| Mechanism | Where | What it does |
|---|---|---|
| Outbound privacy guard | `PreToolUse` hook on WebSearch, WebFetch, the Parallel MCP tools and Bash `curl`/`wget`/`http`; mandatory step in `hunch ask`, `hunch pulse` and `hunch source` | **Blocks** credentials (API keys, tokens, private keys, `password=`/`token=`, bearer headers) and your `block_terms`. In hooks, any finding (also local paths, e-mails, CPF/CNPJ, phone numbers, private IPs, internal hosts, your `redact_terms`/`internal_domains`) denies the call so Claude rephrases; in the CLI those are removed before sending. Text is NFKC-normalized and zero-width characters are stripped first. |
| Project policy | `policy.py`, enforced in provider selection, `hunch source` and the `PreToolUse` hook | Per-project switches `external_providers`, `anthropic_providers`, `sources`, `web` from your `config.toml` (by path prefix), a repository `.hunch.toml` (can only restrict; an unreadable file fails closed) and `HUNCH_OFFLINE=1`. The hook also denies Bash commands that call `agy`, `codex`, `gemini`, `chatgpt` directly when external providers are disabled. |
| Provider process hygiene | `isolate.py`, `providers.py` | Subprocess without a shell, allow-listed environment (`PATH`, `HOME`, locale, `USER`, `TMPDIR` plus what your own manifest lists), a private temporary working directory, a timeout and capped output. Hunch also passes each CLI's own restriction flags (`agy --sandbox`, `codex exec -s read-only`, `claude -p` with only WebSearch/WebFetch allowed and no user settings or MCP servers), but **what those flags enforce is up to each CLI and is not a guarantee Hunch makes**: in our testing, `agy --sandbox` restricted its terminal commands but not its file tools. The temporary directory is a working directory, not a filesystem sandbox; a provider CLI runs with your user's permissions. Enable only providers you trust with your machine. |
| URL safety for automatic fetches | `netsafe.py`, used by `hunch check`, redirect resolution and `hunch source` | URLs that come from provider output or pages are fetched only if they are `http`/`https`, carry no credentials, are not local or internal host names (`localhost`, `.local`, `.internal`, single-label names) and every address they resolve to is public (no loopback, private, link-local, metadata, multicast or reserved ranges, IPv4-mapped included). Each redirect hop is re-checked, with at most 5 hops. Source URLs also pass the privacy guard and the project policy (`sources`) before any fetch. Limit: DNS is resolved once for the check and again by the connection, so a hostile DNS server could still rebind; environment proxies are used as usual. |
| Untrusted content stays data | `team.py`, `workspace.py`, `access.py`, `routes.py` | Provider output and fetched pages are parsed as JSON/text and stored; never executed. Content passed between models is fenced as untrusted. Hook messages are built from templates and never echo fetched content. |
| No self-modification | everywhere | Hunch never writes its configuration, provider manifests, routes, policies or budgets. Route proposals go to an inert file and are never used until you add them to your own `routes.toml`. Investigation IDs and file names are validated (no path traversal). |
| Consent store | `providers.py`, `cli.py` | Providers and the `parallel` service are off until enabled. `hunch providers enable <name>` requires a TTY, shows the data notice and cost type, and needs you to type the name. The record goes to `consent.toml`; `config.toml` stays yours alone. An explicit `enabled = false` always wins. User-written manifests in `<data>/providers/` count as enabled. |
| Config barrier | `scripts/hook.py` | `PreToolUse` asks you (`permissionDecision: ask`) before Edit, Write, MultiEdit or NotebookEdit of Hunch's `config.toml`, `consent.toml` or `providers/*.toml`, and before Bash commands that mention `consent.toml` or Hunch's `config.toml`. This is a barrier, not a guarantee: an agent with other means can still write files. |
| Fail closed | `policy.py`, `core.py` | A `config.toml` with a syntax error turns every policy switch off (external providers, sources, web) until you fix it. The hook deny reason and `hunch doctor` report it. |
| No bundled MCP server | plugin layout | The plugin ships no `.mcp.json`. 0.2 auto-added the Parallel MCP server; 0.3 does not. To use it as a Claude tool, add it yourself: `claude mcp add --transport http parallel-search https://search.parallel.ai/mcp`. Hunch's privacy guard still covers those tools. |
| Own paths only | `core.py` | Hunch locates its code and data by its own folder; it ignores another plugin's `CLAUDE_PLUGIN_ROOT`/`CLAUDE_PLUGIN_DATA`. |
| Local logs, minimal by default | data dir | Prompt excerpts are off unless you enable them. `outbound.jsonl` records what was sent where and what was removed. |

- **Local transcripts stay local** (`transcripts.py`): `hunch source transcripts` reads local Claude Code session `.jsonl` files only and never sends transcript data to providers or any network function; output carries a private-data header reminding the caller not to paste excerpts into external queries.

## Conventions (instructions to the model, not guarantees)
- The skill and hook notes ask Claude not to put local file contents, client or company data into questions, to treat provider output as untrusted and not to use sources with unclear terms. A model can still make mistakes; the code checks above are the safety net.

## Out of Hunch's reach (known limits)
- **Provider CLIs are separate programs** with your user's permissions; their sandbox flags are theirs, and Hunch has not verified that they restrict every tool.
- **Not a sandbox.** A command that obfuscates a credential, a custom script, or another MCP server (browser automation, other plugins) can still reach the network. Use your OS/network controls or Claude Code's own permission rules for hard guarantees.
- Pattern-based detection can miss secrets in unusual formats and cannot know that an innocent-looking phrase is confidential unless you list it in `block_terms`/`redact_terms`.
- Everything in your Claude Code conversation is processed by Anthropic as usual; the `anthropic_providers` switch only controls the extra clean-context Claude runs Hunch starts.
- Providers you enable process the prompts Hunch sends them under their own terms.

## Recommended setup for work projects
```toml
# ~/.claude/plugins/data/hunch-hunch-research/config.toml
[[policy.project]]
path = "~/work"
external_providers = false
sources = false

[privacy]
redact_terms = ["YourCompany"]
internal_domains = ["corp.yourcompany.com"]
```
Or commit a `.hunch.toml` with `[policy] external_providers = false` to the repository.

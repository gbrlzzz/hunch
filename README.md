# Hunch

**Research instincts for Claude Code.**

Make Claude a better researcher, not just a better searcher. Hunch helps Claude notice when an answer should be checked instead of recalled, find where to look when a source is blocked, challenge its own conclusions before it recommends something consequential, and, if you allow it, think a question through with other AI models on a shared evidence workspace. It learns locally which of those strategies actually pay off.

You keep using Claude Code as usual. Nothing to invoke.

> **Public beta (0.3.0).** Useful today, measured only on small samples so far. Read [what we have observed](#observed-so-far-small-samples) and the [limitations](#limitations) before relying on it.

## Install

Requires [Claude Code](https://docs.claude.com/en/docs/claude-code) and Python 3.11+ anywhere on the machine (standard library only, no `pip install`).

```bash
claude plugin marketplace add gbrlzzz/hunch
claude plugin install hunch@hunch-research
```

Restart Claude Code. Then, inside a session, type `! hunch doctor` to see what works and what is optional. Step by step: [docs/QUICKSTART.md](docs/QUICKSTART.md).

## What it looks like

Three moments from real sessions during development (one run each, not benchmarks):

**It notices that a question needs research.** Asked *"how are people reverse-engineering games with AI these days?"*, plain Claude answered from memory in one turn with zero searches: generic tool names. With Hunch's freshness note, the same model searched, opened pages and came back with recent, linked practitioner cases and caveats such as "only seen on a secondary site". In a follow-up check on that kind of question, Claude searched in 18 of 19 runs with Hunch and 0 of 3 without.

**It questions a recommendation before it lands.** Asked whether a small paid add-on for a software marketplace was worth building, Claude gave a confident answer from memory. Hunch paused it once and asked for the before-a-decision check. Claude searched, found a decisive fact it had not mentioned (no revenue share on early earnings, which lowers the cost of trying), kept the main risk, proposed the cheapest test, and said plainly what it could not verify.

**Other models catch a wrong correction.** In an investigation of a small agricultural market, one model's challenge round "corrected" an earlier finding about a transport-permit rule. Two other models, asked to resolve the dispute, both refuted the correction with primary sources. The workspace kept the disagreement visible until it was settled instead of letting the last word win.

## How it works

### Automatic and proportional
Small hooks run inside Claude Code. They make no model calls and add milliseconds.

- **Freshness reflex.** When a prompt depends on current or external information (what people do now, best options, prices, policies, versions, known bugs), Claude gets a short note to check sources and say what it checked. An effort ladder (0–4) scales the note to the question; "just answer" switches it off for that prompt.
- **Recommendation reflex.** When Claude ends a turn with consequential advice (money, contracts, hiring, migrations, production, legal, health) and did no research, Hunch pauses it once to look for the fact that would kill the recommendation and the cheapest test. At most twice per session.
- **Access reflex.** When a fetch is blocked, Claude is pointed to legitimate alternative routes whose terms were checked.

### Thinking with other models
This is the part Hunch is built around. Different models find different things: angles one searcher misses, practitioner evidence, objections. Hunch gives them distinct jobs on the same question instead of asking all of them the same thing:

| Operation | What the other model does |
|---|---|
| `expand` | Proposes angles and directions blind, without anchoring on Claude's draft |
| `harvest` | Collects sourced evidence on a gap |
| `challenge` / `critique` | Looks for the kill shot, falsifies the weakest claim, lists objections |
| `resolve` | Settles a specific disagreement between claims |
| `design` | Proposes the cheapest experiment or conversation that would settle the question |

Claude uses them when the question warrants it: `hunch quick` for a second mind in seconds, `hunch explore` and `hunch decide` for a small team in the background while Claude keeps working. Everything lands in a shared **evidence workspace**: each claim keeps its source, quote, status, who found it and any dissent, so disagreements are resolved rather than overwritten. A per-investigation budget caps calls, time and estimated cost.

Supported today: Google Antigravity CLI (`agy`), Gemini API, a separate clean Claude run, and OpenAI Codex CLI. **Each is off until you enable it** (see [Providers and privacy](#providers-and-privacy)).

### Evidence, kept honest
Hunch checks sources mechanically and keeps the levels apart:

| Status | What it means | What it does not mean |
|---|---|---|
| `url_ok` | The page opens | That it says anything about the claim |
| `quote_found` | The quoted text is literally on the page | That the claim is true or that the quote supports it in context |
| `supported` | Someone (Claude or you) read the source and it states the claim | Independent proof |
| `accepted` / `used` | Claude relied on the claim | Anything about truth |

Pages that block automated readers are checked against an Internet Archive copy, and the result says so. Many claims stay unverified, and Hunch says that too.

### Learning what works
Hunch keeps local statistics per model and operation. A call counts as a success when it produced a verified claim or an angle that was actually followed, and counts **against** the model when Claude relied on something that was later refuted. Claude accepting or using a claim is recorded as influence, never as success, so Hunch does not learn to prefer the models that are most convincing. Small samples are reported as "insufficient data", and suggested changes are printed for you to apply; Hunch never edits its own configuration. Details: [docs/LEARNING.md](docs/LEARNING.md).

## Providers and privacy

There are three kinds of outbound traffic, and they are treated differently:

| Kind | Examples | Default |
|---|---|---|
| Claude Code's own tools | WebSearch, WebFetch | As in Claude Code; Hunch only adds a guard in front |
| Public sources Hunch can query | Hacker News search, Internet Archive, public Discourse forums, pages checked by `hunch check` | Used when Claude or you run those commands; can be switched off per project |
| Other AI models and the Parallel search service | `agy`, `gemini-api`, `claude`, `codex`, `parallel` | **Off** until you enable each one |

Enable a provider in your own terminal with `hunch providers enable <name>` (it shows what is sent, the cost type and the terms, and asks you to type the name), or set `[providers.<name>] enabled = true` in your `config.toml`. Either way, an explicit `enabled = false` wins, and `hunch providers disable <name>` turns it off. After consent there are no per-call prompts; budgets and project policy still apply.

A **privacy guard** checks outbound searches, fetches, provider prompts and `curl`-like commands, blocking credentials and terms you mark as sensitive. It is pattern-based and is not a sandbox: it can miss things and does not cover other tools or MCP servers. **Project policy** switches off providers, sources or web tools for paths you choose (for example, work repositories), and a broken config fails closed.

Exactly what goes where: [docs/DATA.md](docs/DATA.md). What is enforced in code versus asked of the model: [docs/SECURITY.md](docs/SECURITY.md).

## Observed so far (small samples)

From the author's own use during development. Treat these as early signals, not validation.

- Freshness detector on 170 real prompts labeled in advance: precision 0.83, recall 0.42 on the held-out half.
- On a "what are people doing now" question: Claude searched in 18/19 runs with Hunch vs 0/3 without.
- Team exploration after running rounds in parallel: 12 minutes down to 105 seconds, with 3 providers contributing (n=1).
- Quote checking on saved investigations: of 15 quotes marked missing, 7 were actually on the page (a normalization bug fixed in 0.3.0); 7 are genuinely absent; 1 page needs JavaScript.
- Learned provider statistics: still "insufficient data".

## Limitations

- The freshness detector misses more than half of the prompts that need research (recall 0.42) and understands English and Portuguese only.
- The recommendation reflex appears after the visible answer, because that is when Claude Code's Stop hook runs.
- Other models are slow and uneven (Antigravity took 16–290 s per call) and rarely return quotes, so many claims stay unverified.
- `hunch pulse` (community sentiment) collects shallowly.
- Platforms: developed and tested on macOS (Python 3.11–3.13). Linux is intended and runs the test suite in CI, but has not been used day to day. Windows is not supported.
- No MCP server of its own yet.

## Contributing

Bug reports, false positives and false negatives of the reflexes, and new provider manifests are especially welcome. Inside Claude Code, `/hunch:feedback hit|wrong|miss` records local feedback that `hunch report` summarizes. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

MIT. See [LICENSE](LICENSE). Ideas credited in [NOTICE](NOTICE), including [hyperresearch](https://github.com/jordan-gibbs/hyperresearch) and [Feynman](https://github.com/Companion-Inc/feynman), which take a complementary approach: you invoke them to produce a research report, while Hunch works inside ordinary sessions.

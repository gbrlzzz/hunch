# How Hunch learns

Everything here is local. `hunch learn` rebuilds statistics from your investigation workspaces; `hunch report --days 7` summarizes them; `hunch proposals` prints suggested config changes for you to review.

## Outcome of one call to another model
Each call (one provider, one operation, one round) is scored on three separate axes:

| Axis | Counts when | Used for selection |
|---|---|---|
| Veracity | A claim from the call has its quote literally found on the page (`quote_found`) or was marked `supported` after reading the source, and was not refuted | Yes |
| Utility | An angle from the call (direction, objection, hypothesis, experiment) was followed in a later round or used by Claude, or a verified fact was used | Yes |
| Influence | Claude accepted, used or marked decisive one of its claims, whatever its truth | No: reported only |

A call **succeeds** when it has veracity or utility, and **fails** if Claude relied on one of its claims that was later refuted or whose quote is missing ("persuasive but wrong"). Claim counts and agreement between models never count as success; corroboration only counts from independent source domains. These are proxies, not proof that an answer was correct.

## Selection
Per provider × operation, a Beta posterior with the manifest's `prior` as a four-observation prior. Thompson sampling explores; penalties apply for latency, cost type and repeating the same provider in one investigation. Your `[team] prefer` / `never` rules always win. Equal-tailed 80% credible intervals are computed with the standard library.

## Reports and proposals
- `hunch report` labels any provider × operation with fewer than 8 calls **insufficient data**. Columns: success mean and interval, median seconds, estimated cost, source reliability, calibration, and calls with verified / useful / influential / misleading claims.
- Proposals need at least 12 calls and a clear 80% interval (freshness proposals need 10 feedbacks). They are printed `config.toml` snippets; Hunch never edits its configuration.
- Stats, proposals and reports contain no prompt or answer text. Investigation workspaces keep their questions, claims and raw provider outputs locally.

## Optional
- `[bridges.knowledge_base]` (off): `hunch proposals --export` passes each new proposal as JSON on stdin to a command you configure (argv list, no shell).
- `[experiment] alternate` (off): assigns sessions stably to full behavior or a minimal nudge, so `hunch report` can compare them. Small samples cannot settle which is better.
- `hunch replay` runs public EN/PT reflex cases offline, without model calls.

"""Empirical learning for Hunch: outcome derivation from workspaces, Beta posteriors with 80% credible
intervals, weekly local reports, inert rule proposals with optional bridge export, deterministic replay,
and session-stable experiment arm assignment.

Method note (80% intervals): equal-tailed [q10, q90] credible intervals of Beta(alpha, beta) computed
via stdlib regularized incomplete beta continued fraction (Lentz's method, DLMF 8.17.22) + bisection.
Everything stays local; no prompt, claim, answer, or feedback note text is stored in stats, proposals,
or reports. Hunch never modifies its own configuration files.
"""
import hashlib, json, math, pathlib, re, statistics, subprocess, time

from . import core, detector, judgment, workspace

PRIOR_STRENGTH = 4.0
# Three separate axes (never merged into one "the model was right"):
#   veracity  - an independent check confirms it: quote literally found on the page, or marked `supported`
#               after reading the source. Claude accepting or using a claim is NOT veracity.
#   utility   - it moved the work: a direction/objection followed, or a verified fact that was used.
#   influence - Claude accepted/used it, whatever its truth. Reported, never rewarded on its own; influence
#               on a claim later refuted or whose quote is missing counts AGAINST the call ("persuasive but wrong").
TRUE_STATUSES = ("quote_found", "supported")
FALSE_STATUSES = ("refuted", "quote_missing")
SUPPORTED_STATUSES = TRUE_STATUSES  # backwards-compatible name
VERIFIED_STATUSES = ("url_ok", "quote_found", "supported")  # source reliability: the source exists
ANGLE_OPS = {"expand", "critique", "design"}
ANGLE_KINDS = {"direction", "objection", "hypothesis", "experiment", "lead"}
CONFIDENCE_PROB = {"high": 0.8, "medium": 0.6, "low": 0.4}
MIN_TEAM_REPORT_N = 8
MIN_ARM_REPORT_N = 8
MIN_PROPOSAL_N = 12
MIN_FEEDBACK_PROPOSAL_N = 10


def beta_cdf(x: float, a: float, b: float) -> float:
    """Regularized incomplete beta function I_x(a, b) via Lentz's continued fraction (stdlib only)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if x > (a + 1.0) / (a + b + 2.0):
        return 1.0 - beta_cdf(1.0 - x, b, a)
    lbeta = math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)
    front = math.exp(a * math.log(x) + b * math.log(1.0 - x) - lbeta) / a
    tiny = 1e-30
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 200):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delt = d * c
        h *= delt
        if abs(delt - 1.0) < 1e-10:
            break
    return min(max(front * h, 0.0), 1.0)


def beta_quantile(p: float, a: float, b: float) -> float:
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(45):
        mid = 0.5 * (lo + hi)
        if beta_cdf(mid, a, b) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def beta_summary(successes: int, n: int, prior: float = 0.5, strength: float = PRIOR_STRENGTH) -> dict:
    p0 = min(max(float(prior), 0.01), 0.99)
    alpha = strength * p0 + max(int(successes), 0)
    beta = strength * (1.0 - p0) + max(int(n) - int(successes), 0)
    mean = alpha / (alpha + beta)
    lo = beta_quantile(0.10, alpha, beta)
    hi = beta_quantile(0.90, alpha, beta)
    return {
        "alpha": round(alpha, 4),
        "beta": round(beta, 4),
        "mean": round(mean, 4),
        "interval_80": [round(lo, 4), round(hi, 4)],
    }


def assign_arm(session_id: str) -> str:
    """Deterministic session-level arm ('full' or 'minimal') from SHA-256 of session_id."""
    digest = hashlib.sha256((session_id or "").encode("utf-8")).digest()
    return "full" if (digest[0] & 1) == 0 else "minimal"


def active_arm(session_id: str, cfg: dict | None = None) -> str | None:
    c = cfg if cfg is not None else core.config()
    if bool((c.get("experiment") or {}).get("alternate", False)):
        return assign_arm(session_id)
    return None


def _norm_ws(s: str) -> str:
    return " ".join(str(s or "").lower().split())


def _is_claim_dup(c: dict, prior_claims: list) -> bool:
    if c.get("duplicate") or c.get("dup_of") or c.get("is_duplicate") or c.get("status") == "duplicate":
        return True
    return workspace.is_duplicate(c, prior_claims) is not None


def _angle_followed(rd: dict, non_refuted_claims: list, all_rounds: list) -> bool:
    rnum = rd.get("round") or 0
    focuses = [_norm_ws(l.get("focus")) for l in all_rounds
               if (l.get("round") or 0) > rnum and _norm_ws(l.get("focus"))]
    if not focuses:
        return False
    candidates = [_norm_ws(d) for d in (rd.get("directions") or []) + (rd.get("objections") or [])]
    for c in non_refuted_claims:
        candidates.append(_norm_ws(c.get("text")))
        cid = str(c.get("id") or "").strip().lower()
        if cid and any(re.search(rf"\b{re.escape(cid)}\b", f) for f in focuses):
            return True
    for cand in candidates:
        if len(cand) >= 4 and any(cand in f or (len(cand) > 80 and cand[:80] in f) for f in focuses):
            return True
    return False


def call_outcomes(iid: str) -> list[dict]:
    """Derive per-call outcomes idempotently from one workspace's rounds.jsonl + claims.jsonl."""
    inv_dir = workspace.root() / iid
    if not inv_dir.is_dir():
        return []
    try:
        meta = workspace.meta(iid)
    except (OSError, ValueError):
        meta = {}
    rds = workspace.rounds(iid)
    rows = workspace.claims(iid)
    dup_flags = [_is_claim_dup(c, rows[:i]) for i, c in enumerate(rows)]
    out = []
    for rd in rds:
        if not isinstance(rd, dict):
            continue
        prov = rd.get("provider")
        op = rd.get("operation")
        rnd = rd.get("round")
        if not prov or not op or prov == "claude-session":
            continue
        call_claims = [
            (c, dup_flags[i]) for i, c in enumerate(rows)
            if c.get("provider") == prov and c.get("round") == rnd
            and (not c.get("operation") or c.get("operation") == op)
        ]
        non_refuted = [(c, is_dup) for c, is_dup in call_claims if c.get("status") != "refuted"]
        influenced = any((c.get("used") or c.get("status") == "accepted" or c.get("decisive")) for c, d in call_claims if not d)
        misled = any((c.get("used") or c.get("decisive")) and c.get("status") in FALSE_STATUSES for c, _ in call_claims)
        verified = any(c.get("status") in TRUE_STATUSES for c, d in non_refuted if not d)
        useful = False
        for c, is_dup in non_refuted:
            if is_dup or not (c.get("used") or c.get("status") == "accepted" or c.get("decisive")):
                continue
            # A used fact is useful only once something other than Claude's own acceptance backs it.
            if c.get("status") in TRUE_STATUSES or str(c.get("kind") or "").lower() in ANGLE_KINDS:
                useful = True
                break
        if not useful and op in ANGLE_OPS:
            useful = _angle_followed(rd, [c for c, _ in non_refuted], rds)
        success = (verified or useful) and not misled
        sourced = [c for c, _ in call_claims if str(c.get("source_url") or "").strip()]
        verified_sourced = sum(1 for c in sourced if c.get("status") in VERIFIED_STATUSES)
        src_rel = round(verified_sourced / len(sourced), 4) if sourced else None

        cal_pairs = []
        for c in sourced:
            p_conf = CONFIDENCE_PROB.get(str(c.get("confidence") or "").strip().lower())
            if p_conf is not None:
                y = 1.0 if c.get("status") in VERIFIED_STATUSES else 0.0
                cal_pairs.append((p_conf, y))

        sec_raw = rd.get("seconds")
        seconds = float(sec_raw) if sec_raw is not None else None
        usd = float(rd.get("usd") or 0.0)
        ts = rd.get("ts") if rd.get("ts") is not None else meta.get("created")
        out.append({
            "inv": iid,
            "round": rnd,
            "provider": prov,
            "operation": op,
            "mode": rd.get("mode") or meta.get("mode") or "",
            "success": success,
            "verified": verified,
            "useful": useful,
            "influenced": influenced,
            "misled": misled,
            "seconds": seconds,
            "usd": usd,
            "sourced": len(sourced),
            "verified_sourced": verified_sourced,
            "source_reliability": src_rel,
            "calibration_pairs": cal_pairs,
            "ts": float(ts) if ts is not None else None,
        })
    return out


def all_outcomes(since_ts: float | None = None) -> tuple[list[dict], int]:
    inv_root = core.data_dir() / "investigations"
    if not inv_root.is_dir():
        return [], 0
    outcomes = []
    inv_count = 0
    for d in sorted(inv_root.iterdir()):
        if not d.is_dir():
            continue
        calls = call_outcomes(d.name)
        if since_ts is not None:
            calls = [c for c in calls if c["ts"] is None or c["ts"] >= since_ts]
        if calls or (d / "meta.json").is_file():
            inv_count += 1
        outcomes.extend(calls)
    return outcomes, inv_count


def aggregate_outcomes(outcomes: list[dict], manifests: dict | None = None) -> dict:
    ms = manifests if manifests is not None else core.providers()
    grouped: dict[tuple[str, str], list[dict]] = {}
    for o in outcomes:
        grouped.setdefault((o["provider"], o["operation"]), []).append(o)
    by_pair = {}
    for (prov, op), rows in sorted(grouped.items()):
        n = len(rows)
        succ = sum(1 for r in rows if r["success"])
        axes = {k: sum(1 for r in rows if r.get(k)) for k in ("verified", "useful", "influenced", "misled")}
        prior = float((ms.get(prov) or {}).get("prior", 0.5))
        bs = beta_summary(succ, n, prior=prior, strength=PRIOR_STRENGTH)
        secs = [r["seconds"] for r in rows if r["seconds"] is not None]
        usds = [r["usd"] for r in rows]
        sourced = sum(r["sourced"] for r in rows)
        ver_sourced = sum(r["verified_sourced"] for r in rows)
        src_bs = beta_summary(ver_sourced, sourced, prior=0.5, strength=PRIOR_STRENGTH)
        brier_errs = [(p - y) ** 2 for r in rows for (p, y) in r["calibration_pairs"]]
        by_pair[f"{prov}:{op}"] = {
            "provider": prov,
            "operation": op,
            "n": n,
            "successes": succ,
            **axes,
            **bs,
            "median_seconds": round(statistics.median(secs), 2) if secs else None,
            "mean_usd": round(sum(usds) / n, 4) if n else 0.0,
            "total_usd": round(sum(usds), 4),
            "source_reliability": {
                "verified": ver_sourced,
                "sourced": sourced,
                **src_bs,
            },
            "calibration_brier": round(sum(brier_errs) / len(brier_errs), 4) if brier_errs else None,
            "calibrated_claims": len(brier_errs),
        }
    return by_pair


def stats_path() -> pathlib.Path:
    return core.data_dir() / "stats.json"


def load_stats() -> dict | None:
    p = stats_path()
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def proposals_path() -> pathlib.Path:
    return core.data_dir() / "proposals.jsonl"


def load_proposals() -> list[dict]:
    return core.jsonl_read(proposals_path())


def compute_proposals(by_pair: dict, feedbacks: list[dict] | None = None, cfg: dict | None = None) -> list[dict]:
    """Compute rule proposals when sample sizes and 80% intervals clearly support them."""
    c = cfg if cfg is not None else core.config()
    fb = feedbacks if feedbacks is not None else core.jsonl_read(core.data_dir() / "feedback.jsonl")
    team_cfg = c.get("team") or {}
    never_global = set(team_cfg.get("never") or [])
    never_by_op = team_cfg.get("never_by_operation") or {}
    prefer_global = set(team_cfg.get("prefer") or [])
    prefer_by_op = team_cfg.get("prefer_by_operation") or {}

    existing = {p["id"]: p for p in load_proposals() if isinstance(p, dict) and p.get("id")}
    exported_ids = set(core.state("exported_proposals", []) or []) | {
        pid for pid, p in existing.items() if p.get("exported")
    }
    now = round(time.time(), 3)
    out = []

    def _add(pid: str, kind: str, summary: str, snippet: str, evidence: dict):
        prev = existing.get(pid) or {}
        rec = {
            "id": pid,
            "kind": kind,
            "summary": summary,
            "snippet": snippet,
            "evidence": evidence,
            "created_at": prev.get("created_at", now),
            "exported": pid in exported_ids,
        }
        if prev.get("exported_at"):
            rec["exported_at"] = prev["exported_at"]
        out.append(rec)

    # 1. Provider X on operation Y has n >= 12 and 80% upper bound < 0.25 -> never-style rule.
    for pair in sorted(by_pair.values(), key=lambda x: (x["provider"], x["operation"])):
        prov, op, n = pair["provider"], pair["operation"], pair["n"]
        lo, hi = pair["interval_80"]
        if prov in never_global or prov in set(never_by_op.get(op) or []):
            continue
        if n >= MIN_PROPOSAL_N and hi < 0.25:
            pid = f"never:{prov}:{op}"
            snippet = f'[team]\nnever_by_operation = {{ {op} = ["{prov}"] }}  # or never = ["{prov}"]'
            summary = f"{prov} on {op}: {pair['successes']}/{n} successes, 80% CI [{lo:.2f}, {hi:.2f}] (upper < 0.25)"
            _add(pid, "team_never", summary, snippet, {
                "provider": prov, "operation": op, "n": n,
                "successes": pair["successes"], "mean": pair["mean"], "interval_80": [lo, hi],
            })

    # 2. Freshness wrong feedback >= 50% with >= 10 feedbacks -> threshold + 1.
    valid_fb = [r for r in fb if isinstance(r, dict) and r.get("kind") in ("hit", "wrong", "miss")]
    n_fb = len(valid_fb)
    if n_fb >= MIN_FEEDBACK_PROPOSAL_N:
        n_wrong = sum(1 for r in valid_fb if r.get("kind") == "wrong")
        wrong_rate = n_wrong / n_fb
        fb_bs = beta_summary(n_wrong, n_fb, prior=0.5, strength=PRIOR_STRENGTH)
        if wrong_rate >= 0.5 and fb_bs["interval_80"][0] >= 0.30:
            cur_th = int((c.get("freshness") or {}).get("threshold", 3))
            new_th = cur_th + 1
            pid = f"freshness:threshold:{new_th}"
            snippet = f"[freshness]\nthreshold = {new_th}"
            lo, hi = fb_bs["interval_80"]
            summary = f"freshness wrong feedback {n_wrong}/{n_fb} ({wrong_rate:.0%}), 80% CI [{lo:.2f}, {hi:.2f}]"
            _add(pid, "freshness_threshold", summary, snippet, {
                "n": n_fb, "wrong": n_wrong, "wrong_rate": round(wrong_rate, 4),
                "interval_80": [lo, hi], "current_threshold": cur_th, "proposed_threshold": new_th,
            })

    # 3. Provider median latency > 200s while another on the same op with overlapping/higher success is < 80s -> prefer.
    ops = sorted({p["operation"] for p in by_pair.values()})
    for op in ops:
        op_rows = [p for p in by_pair.values() if p["operation"] == op and p["n"] >= MIN_PROPOSAL_N and p["median_seconds"] is not None]
        slows = [p for p in op_rows if p["median_seconds"] > 200.0]
        fasts = [p for p in op_rows if p["median_seconds"] < 80.0]
        for slow in slows:
            candidates = [
                f for f in fasts
                if f["provider"] != slow["provider"]
                and f["interval_80"][1] >= slow["interval_80"][0]
                and f["mean"] >= slow["mean"] - 0.15
            ]
            if not candidates:
                continue
            best = max(candidates, key=lambda f: (f["mean"], -f["median_seconds"]))
            fp = best["provider"]
            if fp in prefer_global or fp in set(prefer_by_op.get(op) or []):
                continue
            pid = f"prefer:{fp}:over:{slow['provider']}:{op}"
            snippet = f'[team]\nprefer = ["{fp}"]'
            summary = (f"{fp} ({best['median_seconds']:.0f}s, CI [{best['interval_80'][0]:.2f}, {best['interval_80'][1]:.2f}]) "
                       f"matches/beats slow {slow['provider']} ({slow['median_seconds']:.0f}s, CI [{slow['interval_80'][0]:.2f}, {slow['interval_80'][1]:.2f}]) on {op}")
            _add(pid, "team_prefer", summary, snippet, {
                "operation": op,
                "prefer": fp, "prefer_n": best["n"], "prefer_median_seconds": best["median_seconds"], "prefer_interval_80": best["interval_80"],
                "slow": slow["provider"], "slow_n": slow["n"], "slow_median_seconds": slow["median_seconds"], "slow_interval_80": slow["interval_80"],
            })

    return out


def save_proposals(proposals: list[dict]) -> None:
    p = proposals_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in proposals))


def learn() -> dict:
    """Recompute ${data}/stats.json and ${data}/proposals.jsonl idempotently from workspaces + signals."""
    outcomes, inv_count = all_outcomes()
    by_pair = aggregate_outcomes(outcomes)
    ratings = {"useful": 0, "meh": 0, "useless": 0}
    inv_root = core.data_dir() / "investigations"
    if inv_root.is_dir():
        for d in sorted(inv_root.iterdir()):
            if (d / "meta.json").is_file():
                try:
                    rv = ((workspace.meta(d.name).get("rating") or {}).get("value") or "")
                    if rv in ratings:
                        ratings[rv] += 1
                except (OSError, ValueError):
                    pass
    stats = {
        "updated_at": round(time.time(), 3),
        "interval_method": "exact_beta_incomplete_cf_80pct",
        "prior_strength": PRIOR_STRENGTH,
        "investigations": inv_count,
        "calls": len(outcomes),
        "ratings": ratings,
        "by_pair": by_pair,
    }
    sp = stats_path()
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(json.dumps(stats, ensure_ascii=False, indent=1))
    props = compute_proposals(by_pair)
    save_proposals(props)
    return {"stats": stats, "proposals": props}


def export_proposals(proposals: list[dict] | None = None) -> dict:
    """Export new proposals via [bridges.knowledge_base] command (list argv, shell=False, JSON on stdin)."""
    cfg = core.config()
    kb = (cfg.get("bridges") or {}).get("knowledge_base") or {}
    props = list(proposals) if proposals is not None else learn()["proposals"]
    cmd = kb.get("command")
    if not kb.get("enabled") or not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        return {"enabled": False, "exported": [], "skipped": len(props), "errors": []}

    exported_ids = set(core.state("exported_proposals", []) or []) | {p["id"] for p in props if p.get("exported")}
    newly_exported = []
    errors = []
    for p in props:
        pid = p.get("id")
        if not pid or pid in exported_ids:
            continue
        payload = json.dumps(p, ensure_ascii=False) + "\n"
        try:
            proc = subprocess.run(list(cmd), input=payload, capture_output=True, text=True, shell=False, timeout=30)
            if proc.returncode == 0:
                p["exported"] = True
                p["exported_at"] = round(time.time(), 3)
                exported_ids.add(pid)
                newly_exported.append(pid)
            else:
                errors.append(f"{pid}: exit {proc.returncode}")
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(f"{pid}: {type(exc).__name__}")
    save_proposals(props)
    core.set_state("exported_proposals", sorted(exported_ids))
    return {"enabled": True, "exported": newly_exported, "skipped": len(props) - len(newly_exported) - len(errors), "errors": errors}


def _judgment_followed(events: list[dict]) -> tuple[int, int]:
    """Return (judgment_fires, followed_by_research) from ordered events."""
    fires = 0
    followed = 0
    for i, e in enumerate(events):
        if e.get("reflex") != "judgment" or not e.get("fired"):
            continue
        fires += 1
        if e.get("research_followed") or e.get("researched"):
            followed += 1
            continue
        sess = e.get("session")
        for nxt in events[i + 1:]:
            if nxt.get("session") != sess:
                continue
            if nxt.get("event") == "UserPromptSubmit":
                break
            if nxt.get("reflex") == "judgment" and (nxt.get("researched") or nxt.get("research_followed")):
                followed += 1
                break
    return fires, followed


def _arm_metrics(events: list[dict], feedbacks: list[dict]) -> dict[str, dict]:
    """Compute per-arm feedback hit/wrong rates and research-followed rates."""
    arms = {a: {"hits": 0, "wrongs": 0, "misses": 0, "turns": 0, "researched": 0} for a in ("full", "minimal")}
    # Attribute feedbacks to arms: explicit arm -> session arm -> latest prior armed event.
    armed_events = sorted(
        [e for e in events if e.get("arm") in arms and e.get("ts") is not None],
        key=lambda x: float(x["ts"]),
    )
    sess_arm = {e.get("session"): e.get("arm") for e in events if e.get("session") and e.get("arm") in arms}
    for fb in feedbacks:
        kind = fb.get("kind")
        if kind not in ("hit", "wrong", "miss"):
            continue
        arm = fb.get("arm")
        if arm not in arms and fb.get("session"):
            arm = sess_arm.get(fb.get("session")) or assign_arm(str(fb["session"]))
        if arm not in arms and armed_events and fb.get("ts") is not None:
            prior = [e["arm"] for e in armed_events if float(e["ts"]) <= float(fb["ts"])]
            arm = prior[-1] if prior else None
        if arm in arms:
            arms[arm][kind + "s" if kind != "miss" else "misses"] += 1

    # Group session events into turns to measure research-followed rate per arm.
    by_session: dict[str, list[dict]] = {}
    for idx, e in enumerate(events):
        if e.get("arm") in arms:
            by_session.setdefault(str(e.get("session") or f"_anon_{idx}"), []).append(e)
    for _sess, sev in by_session.items():
        turns: list[list[dict]] = []
        cur: list[dict] = []
        for e in sev:
            if e.get("event") == "UserPromptSubmit":
                if cur:
                    turns.append(cur)
                cur = [e]
            elif not cur:
                cur = [e]
            elif cur[0].get("event") != "UserPromptSubmit" and e.get("event") == "Stop" and not e.get("stop_hook_active"):
                turns.append(cur)
                cur = [e]
            else:
                cur.append(e)
        if cur:
            turns.append(cur)
        for t in turns:
            arm = t[0].get("arm")
            if arm not in arms:
                continue
            has_prompt = t[0].get("event") == "UserPromptSubmit"
            fr_fired = any(x.get("reflex") == "freshness" and x.get("fired") for x in t)
            j_candidate = any(x.get("reflex") == "judgment" and (x.get("fired") or len(x.get("signals") or []) >= 2) for x in t)
            if fr_fired or j_candidate or not has_prompt:
                stops = [x for x in t if x.get("reflex") == "judgment" or x.get("event") == "Stop"]
                explicit = [x for x in t if "research_followed" in x]
                if stops or explicit:
                    arms[arm]["turns"] += 1
                    if any(x.get("researched") or x.get("research_followed") for x in stops + explicit):
                        arms[arm]["researched"] += 1
    return arms


def report(days: int = 7) -> str:
    """Build a privacy-preserving weekly summary (strictly <= 15 lines, zero text excerpts)."""
    learned = learn()
    cutoff = time.time() - max(int(days), 1) * 86400
    events = [e for e in core.jsonl_read(core.data_dir() / "events.jsonl")
              if isinstance(e, dict) and (e.get("ts") is None or float(e["ts"]) >= cutoff)]
    feedbacks = [f for f in core.jsonl_read(core.data_dir() / "feedback.jsonl")
                 if isinstance(f, dict) and (f.get("ts") is None or float(f["ts"]) >= cutoff)]
    outcomes, _ = all_outcomes(since_ts=cutoff)
    window_pairs = aggregate_outcomes(outcomes)

    fr = [e for e in events if e.get("reflex") == "freshness"]
    ac = [e for e in events if e.get("reflex") == "access"]
    j_fires, j_followed = _judgment_followed(events)
    hits = sum(1 for f in feedbacks if f.get("kind") == "hit")
    wrongs = sum(1 for f in feedbacks if f.get("kind") == "wrong")
    misses = sum(1 for f in feedbacks if f.get("kind") == "miss")

    lines = [
        f"Hunch report (last {days}d)",
        (f"Reflexes: freshness {sum(bool(e.get('fired')) for e in fr)}/{len(fr)}, "
         f"access {sum(bool(e.get('fired')) for e in ac)}/{len(ac)}, "
         f"judgment {j_fires} fires (research followed: {j_followed}/{j_fires}); "
         f"feedback hit={hits} wrong={wrongs} miss={misses}"),
    ]

    cfg = core.config()
    has_arms = bool((cfg.get("experiment") or {}).get("alternate", False)) or any(e.get("arm") in ("full", "minimal") for e in events)
    if has_arms:
        am = _arm_metrics(events, feedbacks)
        parts = []
        for arm in ("full", "minimal"):
            d = am[arm]
            hw = d["hits"] + d["wrongs"]
            fbs = beta_summary(d["wrongs"], hw, prior=0.5)
            rbs = beta_summary(d["researched"], d["turns"], prior=0.5)
            fb_str = (f"wrong={d['wrongs']}/{hw} [{fbs['interval_80'][0]:.2f},{fbs['interval_80'][1]:.2f}]"
                      + (" (insufficient data)" if hw < MIN_ARM_REPORT_N else ""))
            rs_str = (f"res={d['researched']}/{d['turns']} [{rbs['interval_80'][0]:.2f},{rbs['interval_80'][1]:.2f}]"
                      + (" (insufficient data)" if d["turns"] < MIN_ARM_REPORT_N else ""))
            parts.append(f"{arm}: hit={d['hits']}/{hw} {fb_str} {rs_str}")
        lines.append("Arms: " + " | ".join(parts))

    props = learned["proposals"]
    prop_budget = 1 if not props else min(len(props) + 1, 3)
    # Total budget is <= 15 lines; reserve lines for header, reflexes, optional arms, team header, and proposals.
    max_team_rows = max(1, 15 - len(lines) - 1 - prop_budget)

    if not window_pairs:
        lines.append("Team: 0 calls in window (insufficient data)")
    else:
        lines.append("Team (ok = verified or useful and never misleading; 80% Beta CI; n<8 = insufficient data; "
                     "ver/use/inf/mis = calls with verified claims / useful / that influenced Claude / that misled; "
                     "$ = estimated equivalent):")
        sorted_pairs = sorted(window_pairs.values(), key=lambda p: (-p["n"], p["provider"], p["operation"]))
        show_rows = sorted_pairs[:max_team_rows]
        if len(sorted_pairs) > max_team_rows:
            show_rows = sorted_pairs[:max(1, max_team_rows - 1)]
        for p in show_rows:
            lo, hi = p["interval_80"]
            med = f"{p['median_seconds']:.0f}s" if p["median_seconds"] is not None else "-"
            sr = p["source_reliability"]
            sr_str = f"{sr['mean']:.2f}" if sr["sourced"] else "-"
            cal_str = f"{p['calibration_brier']:.2f}" if p["calibration_brier"] is not None else "-"
            insuf = " (insufficient data)" if p["n"] < MIN_TEAM_REPORT_N else ""
            pair_lbl = f"{p['provider']}×{p['operation']}"
            lines.append(
                f"  {pair_lbl:18} n={p['n']:<3} ok={p['mean']:.2f} [{lo:.2f},{hi:.2f}] "
                f"med={med:<4} ${p['total_usd']:.2f} src={sr_str} cal={cal_str} "
                f"ver/use/inf/mis={p.get('verified', 0)}/{p.get('useful', 0)}/{p.get('influenced', 0)}/{p.get('misled', 0)}{insuf}"
            )
        if len(sorted_pairs) > len(show_rows):
            lines.append(f"  ... +{len(sorted_pairs) - len(show_rows)} more provider×op pairs (see stats.json)")

    if not props:
        lines.append("Proposals: none (requires n>=12 and clear 80% CI; run `hunch proposals`)")
    else:
        lines.append(f"Proposals ({len(props)}; run `hunch proposals` for exact config.toml snippets):")
        avail = 15 - len(lines)
        shown = props[:max(0, avail - (1 if len(props) > avail else 0))]
        for pr in shown:
            lines.append(f"  - [{pr['id']}] {pr['summary']}")
        if len(props) > len(shown) and len(lines) < 15:
            lines.append(f"  ... +{len(props) - len(shown)} more (run `hunch proposals`)")

    return "\n".join(lines[:15])


def replay(file_path: str | pathlib.Path | None = None, threshold: int | None = None) -> dict:
    """Run deterministic replay of freshness detector/effort and judgment.recommendation on a JSONL suite."""
    path = pathlib.Path(file_path) if file_path else (core.ROOT.parent / "eval" / "replay.public.jsonl")
    if not path.is_file():
        raise SystemExit(f"replay file not found: {path}")
    th = int(threshold if threshold is not None else (core.config().get("freshness") or {}).get("threshold", 3))
    rows = core.jsonl_read(path)

    f_tp = f_fp = f_fn = f_tn = 0
    f_mm = []
    j_tp = j_fp = j_fn = j_tn = 0
    j_mm = []

    for idx, r in enumerate(rows, 1):
        if not isinstance(r, dict):
            continue
        if "expect_fire" in r:
            prompt = str(r.get("prompt") or "")
            raw_fire, sc, sigs = detector.should_fire(prompt, th)
            exp = detector.exploratory(prompt)
            eff = detector.effort_level(prompt, sc, exp)
            pred_fire = bool(raw_fire and eff > 0)
            want_fire = bool(r["expect_fire"])
            if pred_fire and want_fire:
                f_tp += 1
            elif pred_fire and not want_fire:
                f_fp += 1
                f_mm.append({"case": idx, "kind": "FP", "score": sc, "effort": eff, "signals": sigs, "prompt": prompt[:100]})
            elif not pred_fire and want_fire:
                f_fn += 1
                f_mm.append({"case": idx, "kind": "FN", "score": sc, "effort": eff, "signals": sigs, "prompt": prompt[:100]})
            else:
                f_tn += 1

        if "expect_judgment" in r:
            ans = str(r.get("answer") or "")
            uq = str(r["user_question"]) if r.get("user_question") is not None else str(r.get("prompt") or "")
            pred_j, jsigs = judgment.recommendation(ans, uq)
            want_j = bool(r["expect_judgment"])
            if pred_j and want_j:
                j_tp += 1
            elif pred_j and not want_j:
                j_fp += 1
                j_mm.append({"case": idx, "kind": "FP", "signals": jsigs, "answer": ans[:100]})
            elif not pred_j and want_j:
                j_fn += 1
                j_mm.append({"case": idx, "kind": "FN", "signals": jsigs, "answer": ans[:100]})
            else:
                j_tn += 1

    def _metrics(tp, fp, fn, tn, mm):
        prec = tp / (tp + fp) if (tp + fp) else 1.0
        rec = tp / (tp + fn) if (tp + fn) else 1.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        return {
            "n": tp + fp + fn + tn,
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": round(prec, 4), "recall": round(rec, 4), "f1": round(f1, 4),
            "mismatches": mm,
        }

    return {
        "file": str(path),
        "cases": len(rows),
        "threshold": th,
        "freshness": _metrics(f_tp, f_fp, f_fn, f_tn, f_mm),
        "judgment": _metrics(j_tp, j_fp, j_fn, j_tn, j_mm),
    }

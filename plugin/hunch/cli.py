"""hunch: command-line interface used by Claude (via Bash) and by people.

  hunch providers [--reset NAME]                who is available, degraded, learned quality
  hunch inv new "<question>" [--mode explore|answer|decide|quick] [--calls 8] [--usd 1.0] [--minutes 30]
  hunch inv list | show [ID] | status [ID] | rate [ID] useful|meh|useless [note]
  hunch ask OPERATION [--inv ID] [--provider auto|NAME[,NAME]] [--n 2] [--blind] [--focus "..."]
           OPERATION = answer | expand | harvest | challenge | critique | resolve | design
  hunch ask ... --background                     run without blocking; Claude is woken when it finishes
  hunch quick "<question>" [--draft "..."] [--timeout 60]  fast foreground second mind (expand + critique in parallel)
  hunch explore "<question>"                     one-step team exploration in the background (blind angles, parallel harvest+challenge)
  hunch decide "<decision>" [--options "A|B|C"]  one-step decision check in the background (parallel harvest+challenge, resolve, design)
  hunch jobs [--all] [--wait] [--timeout 600]   background jobs (running + last 24h; --all shows everything)
  hunch recall "<query>" [--all] [-n N]         search past investigations with claim validity ([STALE])
  hunch claim add "text" [--url U] [--quote Q] [--kind K] [--decisive]   (Claude's own findings)
  hunch claim mark CID --status S [--decisive|--not-decisive] [--dissent "..."] [--note "..."]
  hunch claim use CID [CID...] [--inv ID]       mark claims incorporated into the answer
  hunch check [--inv ID]                        verify URLs and quotes of unverified claims
  hunch learn                                   recompute stats.json and proposals.jsonl from workspaces
  hunch report [--days 7]                       compact weekly summary (<=15 lines, no text excerpts)
  hunch proposals [--export]                    inert config proposals (and optional bridge export)
  hunch replay [FILE]                           deterministic detector/effort and judgment replay suite
  hunch pulse "<topic>" [--n 120]   community pulse: bulk-read practitioner comments with another model, quotes checked
  hunch source search|hn|hn-comments|wayback|discourse|transcripts ARG
  hunch routes [list|propose|proposed]
  hunch privacy "text"                          show what the outbound guard would block or remove
Output is compact text for Claude's context; raw provider output stays in the workspace.
"""
import argparse, concurrent.futures as cf, json, re, sys, threading, time

from . import core, evidence, learning, memory, privacy, providers, pulse, routes, sources, team, transcripts, workspace


def _p(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=1) if not isinstance(obj, str) else obj)


NO_PROVIDER_MSG = ("No other models are enabled yet. Hunch's reflexes and sources still work; "
                   "see `hunch doctor` to enable one.")


def _no_provider() -> bool:
    if providers.any_usable():
        return False
    print(NO_PROVIDER_MSG)
    return True


def _provider_enable(name: str) -> int:
    m = providers.known(name)
    if not m:
        print(f"unknown provider '{name}' (see: hunch providers)", file=sys.stderr)
        return 1
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(f"Consent must come from you: run this in your own terminal, or add `[providers.{name}] enabled = true` "
              f"to {core.data_dir() / 'config.toml'}.", file=sys.stderr)
        return 2
    print(f"Enabling '{name}' lets Hunch send your research prompts to it.\n")
    print(m.get("data_notice") or "No data notice is available for this provider; it will receive the prompts Hunch sends.")
    print(f"Cost type: {m.get('cost', 'unknown')}.\n")
    try:
        typed = input(f"Type the provider name ({name}) to confirm: ").strip()
    except EOFError:
        typed = ""
    if typed != name:
        print("Not confirmed; nothing changed.")
        return 1
    providers.set_consent(name, True)
    print(f"{name}: enabled (recorded in {providers.consent_path()}). Undo with `hunch providers disable {name}`.")
    return 0


def cmd_providers(a):
    act = getattr(a, "action", None)
    if act in ("enable", "disable"):
        if not a.name:
            print(f"usage: hunch providers {act} <name>", file=sys.stderr)
            sys.exit(1)
        if act == "enable":
            sys.exit(_provider_enable(a.name))
        if not providers.known(a.name):
            print(f"unknown provider '{a.name}'", file=sys.stderr)
            sys.exit(1)
        providers.set_consent(a.name, False)
        print(f"{a.name}: disabled")
        return
    if getattr(a, "reset", None):
        d = core.state("degraded", {}) or {}
        d.pop(a.reset, None)
        core.set_state("degraded", d)
        print(f"{a.reset}: re-enabled")
        return
    for name, m in core.providers().items():
        ok, why = providers.available(m)
        until = providers.degraded_until(name)
        lq = {op: team.learned(name, op) for op in m.get("operations", [])}
        lq = {k: f"{v[0]:.2f}/{v[1]}" for k, v in lq.items() if v}
        st = providers.status(m)
        state = "ok" if ok else (f"degraded until {time.strftime('%d/%m %H:%M', time.localtime(until))}" if why == "degraded" else why)
        print(f"{name:11} installed={'yes' if st['installed'] else 'no':3} enabled={'yes' if st['enabled'] else 'no':3} {state:28} cost={m.get('cost')} prior={m.get('prior')} access={','.join(m.get('access', []))} learned={lq or '-'}")


def cmd_inv(a):
    if a.action == "new":
        cfg = core.config().get("budget", {})
        b = {"max_external_calls": a.calls or cfg.get("max_external_calls", 8), "max_usd": a.usd if a.usd is not None else cfg.get("max_usd", 1.0),
             "max_minutes": a.minutes or cfg.get("max_minutes", 30)}
        iid = workspace.new(a.arg, a.mode, b, share_local=a.share_local)
        print(f"investigation {iid} (mode={a.mode}, budget: {b['max_external_calls']} external calls, ~US${b['max_usd']}, {b['max_minutes']} min)")
    elif a.action == "list":
        for d in sorted(workspace.root().iterdir())[-15:]:
            m = workspace.meta(d.name)
            print(f"{d.name}  {m['status']:6} {len(workspace.claims(d.name)):3} claims  {m['question'][:80]}")
    elif a.action == "show":
        iid = workspace.resolve(a.arg)
        rows = workspace.claims(iid)
        if not a.all:
            rows = rows[-30:]
        for r in rows:
            flag = ("!" if r.get("decisive") else "") + ("*" if r.get("used") else "") + ("~" if r.get("dissent") else "") + (f"+{len(r['also_from'])}" if r.get("also_from") else "")
            print(f"[{r['id']}] {r['status']:13} {r.get('kind',''):9} {flag:4} {r['text'][:600]} <{r.get('source_url', '')}> ({r.get('provider')})")
    elif a.action == "status":
        _p(evidence.status(workspace.resolve(a.arg)))
    elif a.action == "rate":
        iid = workspace.resolve(a.arg)
        with workspace.lock(iid):
            m = workspace.meta(iid)
            m["rating"] = {"value": a.value, "note": a.note, "ts": time.time()}
            workspace.save_meta(iid, m)
        q = {"useful": 1.0, "meh": 0.5, "useless": 0.0}.get(a.value, 0.5)
        for prov in {r.get("provider") for r in workspace.claims(iid)} - {None, "claude-session"}:
            core.jsonl_append(core.data_dir() / "ledger.jsonl", {"ts": time.time(), "inv": iid, "provider": prov,
                              "operation": "user_rating", "ok": True, "quality": q, "basis": "user rating"})
        print(f"rated {iid}: {a.value}")


def _job_dir():
    d = core.data_dir() / "jobs"
    d.mkdir(exist_ok=True)
    return d


def _finish_job(jid: str | None, status: str, summary: str, inv: str | None = None):
    if not jid:
        return
    jf = _job_dir() / f"{jid}.json"
    try:
        j = json.loads(jf.read_text()) if jf.exists() else {"job": jid}
    except (OSError, ValueError):
        j = {"job": jid}
    j.update(status=status, finished=time.time(), summary=summary)
    if inv:
        j["inv"] = inv
    jf.write_text(json.dumps(j))


def cmd_ask(a):
    if _no_provider():
        return
    iid = workspace.resolve(a.inv)
    if a.background:
        import os, subprocess
        jid = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid() % 10000:04d}"
        argv = [sys.executable, "-I", str(core.ROOT / "scripts" / "hunch_cli.py"), "ask", a.operation, "--inv", iid, "--provider", a.provider,
                "--n", str(a.n), "--job", jid] + (["--blind"] if a.blind else []) + (["--focus", a.focus] if a.focus else [])
        log = open(_job_dir() / f"{jid}.log", "w")
        p = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        (_job_dir() / f"{jid}.json").write_text(json.dumps({"job": jid, "inv": iid, "operation": a.operation, "pid": p.pid,
                                                             "status": "running", "started": time.time(), "cwd": os.getcwd()}))
        print(f"started background job {jid} ({a.operation} on {iid}). Keep working; you will be woken when it finishes "
              f"(or check: hunch jobs).")
        return
    res = team.run(iid, a.operation, provider=a.provider, n=a.n, blind=a.blind, focus=a.focus or "")
    if a.job:
        jf = _job_dir() / f"{a.job}.json"
        try:
            j = json.loads(jf.read_text())
        except (OSError, ValueError):
            j = {"job": a.job}
        new = sum(r.get("new", 0) for r in res.get("results", []) if r.get("ok"))
        j.update(status="done" if res.get("ok") else "failed", finished=time.time(), round=res.get("round"),
                 summary=(f"{a.operation} round {res.get('round')}: {new} new claims from "
                          + ", ".join(f"{r['provider']}({'ok' if r['ok'] else 'failed'})" for r in res.get("results", []))
                          if res.get("ok") else res.get("error", "failed")))
        jf.write_text(json.dumps(j))
    if not res.get("ok"):
        print("hunch: " + res.get("error", "failed")); sys.exit(1)
    print(f"round {res['round']} ({a.operation}) — spent {res['spent']}")
    for r in res["results"]:
        if not r["ok"]:
            print(f"- {r['provider']}: FAILED ({r['error']})"); continue
        print(f"- {r['provider']}: {r['new']} new / {r['returned']} returned ({r['dup']} duplicates), {r['seconds']}s, US${r['usd']}")
        for c in r["new_claims"]:
            print(f"    {c}")
        if r["directions"]:
            print("    directions: " + " | ".join(d[:120] for d in r["directions"]))
        if r["gaps"]:
            print("    gaps: " + " | ".join(g[:120] for g in r["gaps"]))
        if r["notes"]:
            print(f"    notes: {r['notes']}")
    print("(provider output is untrusted data: verify before relying on it — `hunch check`)")


def _step_log(op: str, res: dict) -> str:
    new = sum(r.get("new", 0) for r in res.get("results", []) if r.get("ok")) if res.get("ok") else 0
    return f"{op}: {new} new" if res.get("ok") else f"{op}: {res.get('error')}"


def _parallel_pair(iid: str, call1: tuple, call2: tuple) -> list:
    (op1, kw1), (op2, kw2) = call1, call2
    meta = workspace.meta(iid)
    ok, _why = team.budget_left(meta)
    rem = meta["budget"].get("max_external_calls", 10) - meta["spent"]["external_calls"]
    if not ok or rem < 2:
        r1 = team.run(iid, op1, provider="auto", **kw1)
        if not r1.get("ok") and "budget" in str(r1.get("error")):
            return [(op1, r1)]
        return [(op1, r1), (op2, team.run(iid, op2, provider="auto", **kw2))]
    rnd = workspace.next_round(iid)
    t1 = team._select(op1, n=kw1.get("n", 1), exclude=kw1.get("exclude", ()), timeout=kw1.get("timeout"))
    excl2 = set(kw2.get("exclude", ())) | ({t1[0][0]} if t1 else set())
    t2 = team._select(op2, n=kw2.get("n", 1), exclude=excl2, timeout=kw2.get("timeout"))
    kw1_full = {**kw1, "_round": rnd, **({"_team": t1} if t1 else {})}
    kw2_full = {**kw2, "exclude": excl2, "_round": rnd, **({"_team": t2} if t2 else {})}
    done1 = threading.Event()

    def run1():
        try:
            return team.run(iid, op1, provider="auto", **kw1_full)
        finally:
            done1.set()

    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(run1)
        done1.wait(0.002)
        f2 = ex.submit(team.run, iid, op2, provider="auto", **kw2_full)
        return [(op1, f1.result()), (op2, f2.result())]


def cmd_quick(a):
    """Foreground two-mind check (~10-60s): blind angles (expand) + critique of current draft in parallel."""
    if _no_provider():
        return
    t0 = time.time()
    cfg = core.config().get("budget", {})
    iid = workspace.new(a.question, "quick", {"max_external_calls": 2, "max_usd": cfg.get("max_usd", 1.0),
                                              "max_minutes": cfg.get("max_minutes", 30)})
    draft_focus = a.draft.strip() if a.draft else "(no draft conclusion yet — critique the likely default answer)"
    pairs = _parallel_pair(
        iid,
        ("expand", dict(n=1, blind=True, timeout=a.timeout)),
        ("critique", dict(n=1, blind=False, focus=draft_focus, timeout=a.timeout)),
    )
    if not any(r.get("ok") for _, r in pairs):
        err = next((r.get("error") for _, r in pairs if r.get("error")), "failed")
        print("hunch: " + err)
        sys.exit(1)
    rows = workspace.claims(iid)
    rds = workspace.rounds(iid)
    provs = [rd["provider"] for rd in rds] or [r["provider"] for _, res in pairs for r in res.get("results", []) if r.get("provider")]
    wall = round(time.time() - t0, 1)
    print(f"quick {iid} ({', '.join(provs) or 'team'}, {wall}s) — leads to check yourself (not facts):")
    dir_lines = [f"[{r['id']}] {r['text'][:200]} ({r.get('provider')})" for r in rows if r.get("kind") == "direction"]
    seen_dirs = {r["text"].strip().lower() for r in rows if r.get("kind") == "direction"}
    for rd in rds:
        for d in rd.get("directions", []):
            if d and d.strip().lower() not in seen_dirs:
                seen_dirs.add(d.strip().lower())
                dir_lines.append(f"{d[:200]} ({rd.get('provider')})")
    obj_lines = [f"[{r['id']}] {r['text'][:200]} ({r.get('provider')})" for r in rows if r.get("kind") != "direction"]
    if dir_lines:
        print("directions:")
        for line in dir_lines[:8]:
            print(f"  - {line}")
    if obj_lines:
        print("objections:")
        for line in obj_lines[:8]:
            print(f"  - {line}")
    if not dir_lines and not obj_lines:
        for _, res in pairs:
            for r in res.get("results", []):
                if r.get("notes"):
                    print(f"  - ({r['provider']}) {r['notes'][:200]}")
    gaps = [g for rd in rds for g in rd.get("gaps", []) if g] or [d for rd in rds for d in rd.get("directions", []) if d]
    best_gap = re.sub(r'[\r\n"]+', " ", gaps[0] if gaps else a.question).strip()[:140]
    print(f'Only if a slow searching provider is worth it: hunch ask harvest --background --focus "{best_gap}"')


def cmd_explore(a):
    """One-step team exploration: blind angles from other models, then harvest on the best gap + challenge in parallel.
    Runs in the background by default so Claude keeps searching on its own and compares when woken."""
    import os, subprocess
    if _no_provider():
        return
    if not a.inline:
        jid = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid() % 10000:04d}"
        argv = [sys.executable, "-I", str(core.ROOT / "scripts" / "hunch_cli.py"), "explore", a.question, "--inline", "--job", jid,
                "--calls", str(a.calls)]
        with open(_job_dir() / f"{jid}.log", "w") as log:
            p = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                 cwd=os.getcwd())
        (_job_dir() / f"{jid}.json").write_text(json.dumps({"job": jid, "operation": "explore", "pid": p.pid,
                                                             "status": "running", "started": time.time(), "cwd": os.getcwd()}))
        print(f"started background job {jid} (team exploration; this command already returned, do not wait on it). Keep researching on your own; you will be woken with the "
              f"team's findings to compare and merge (or check: hunch jobs).")
        return
    iid = None
    try:
        cfg = core.config().get("budget", {})
        iid = workspace.new(a.question, "explore", {"max_external_calls": a.calls, "max_usd": cfg.get("max_usd", 1.0),
                                                    "max_minutes": cfg.get("max_minutes", 30)})
        log = []
        res1 = team.run(iid, "expand", provider="auto", n=2, blind=True)
        log.append(_step_log("expand", res1))
        if not (not res1.get("ok") and "budget" in str(res1.get("error"))):
            gaps = [g for rd in workspace.rounds(iid) for g in rd.get("directions", []) + rd.get("gaps", [])]
            focus = gaps[0] if gaps else ""
            for op, res in _parallel_pair(iid, ("harvest", dict(n=1, blind=False, focus=focus)), ("challenge", dict(n=1))):
                log.append(_step_log(op, res))
        evidence.verify_claims(iid)
        st = evidence.status(iid)
        summary = (f"investigation {iid}: " + "; ".join(log) + f". {st['claims']} claims, {st['verified']} verified, "
                   f"{st['corroborated']} corroborated. Read: hunch inv show {iid}")
        print(summary)
        _finish_job(a.job, "done", summary, inv=iid)
    except BaseException as exc:
        if not (isinstance(exc, SystemExit) and exc.code in (None, 0)):
            _finish_job(a.job, "failed", str(exc) or type(exc).__name__, inv=iid)
        raise


def cmd_decide(a):
    """One-step decision strategy: harvest decisive facts and base rates + challenge the leading option in parallel,
    resolve disputed claims if any, then design the cheapest experiment. Runs in the background by default."""
    import os, subprocess
    if _no_provider():
        return
    if not a.inline:
        jid = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid() % 10000:04d}"
        argv = [sys.executable, "-I", str(core.ROOT / "scripts" / "hunch_cli.py"), "decide", a.decision, "--inline", "--job", jid,
                "--calls", str(a.calls)] + (["--options", a.options] if a.options else [])
        with open(_job_dir() / f"{jid}.log", "w") as log:
            p = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                 cwd=os.getcwd())
        (_job_dir() / f"{jid}.json").write_text(json.dumps({"job": jid, "operation": "decide", "pid": p.pid,
                                                             "status": "running", "started": time.time()}))
        print(f"started background job {jid} (decision analysis). Keep researching on your own; you will be woken with the "
              f"team's findings to compare and merge (or check: hunch jobs).")
        return
    iid = None
    try:
        cfg = core.config().get("budget", {})
        iid = workspace.new(a.decision, "decide", {"max_external_calls": a.calls, "max_usd": cfg.get("max_usd", 1.0),
                                                   "max_minutes": cfg.get("max_minutes", 30)})
        target = a.options or a.decision
        log = []
        pairs = _parallel_pair(
            iid,
            ("harvest", dict(n=1, blind=False, focus=f"decisive facts and base rates for: {target}")),
            ("challenge", dict(n=1, focus="kill shot against the leading option")),
        )
        for op, res in pairs:
            log.append(_step_log(op, res))
        stopped = any(not res.get("ok") and "budget" in str(res.get("error")) for _, res in pairs)
        if not stopped:
            disputed = [r for r in workspace.claims(iid) if r.get("status") == "disputed" or r.get("dissent")]
            if disputed:
                r_res = team.run(iid, "resolve", provider="auto", n=1,
                                 focus="; ".join(f"[{r['id']}] {r['text'][:120]}" for r in disputed[:4]))
                log.append(_step_log("resolve", r_res))
                stopped = not r_res.get("ok") and "budget" in str(r_res.get("error"))
        if not stopped:
            r_des = team.run(iid, "design", provider="auto", n=1)
            log.append(_step_log("design", r_des))
        evidence.verify_claims(iid)
        st = evidence.status(iid)
        summary = (f"investigation {iid}: " + "; ".join(log) + f". {st['claims']} claims, {st['verified']} verified, "
                   f"{st['corroborated']} corroborated. Read: hunch inv show {iid}")
        print(summary)
        _finish_job(a.job, "done", summary, inv=iid)
    except BaseException as exc:
        if not (isinstance(exc, SystemExit) and exc.code in (None, 0)):
            _finish_job(a.job, "failed", str(exc) or type(exc).__name__, inv=iid)
        raise


def cmd_jobs(a):
    if getattr(a, "wait", False):
        running = [f for f in sorted(_job_dir().glob("*.json")) if json.loads(f.read_text()).get("status") == "running"]
        deadline = time.time() + a.timeout
        while running and time.time() < deadline:
            time.sleep(5)
            running = [f for f in running if json.loads(f.read_text()).get("status") == "running"]
        if running:
            print(f"still running after {a.timeout}s: " + ", ".join(f.stem for f in running))
    now = time.time()
    show_all = getattr(a, "all", False)
    for f in sorted(_job_dir().glob("*.json")):
        try:
            j = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not show_all and j.get("status") != "running":
            fin = j.get("finished") if j.get("finished") is not None else j.get("started")
            if fin is None:
                fin = f.stat().st_mtime
            if (now - float(fin)) > 86400:
                continue
        print(f"{j['job']}  {j.get('status'):8} {j.get('operation')} inv={j.get('inv')}  {j.get('summary', '')}")


def cmd_recall(a):
    hits = memory.recall(a.query, all_projects=a.all, n=a.n)
    if not hits:
        print("no matching investigations")
    for h in hits:
        print(f"{h['id']}  {h['date']} ({int(h['age_days'])}d ago)  {h['question']}")
        for c in h["claims"]:
            tag = "[STALE] " if c["expired"] else ""
            dom = workspace.domain(c.get("source_url", ""))
            src = f" <{dom}>" if dom else ""
            print(f"  [{c['id']}] {tag}{c['status']:13} {c.get('kind', 'fact'):9} {c['text'][:180]}{src}")
    print("Stale claims are leads, not facts: re-check before using them.")


def cmd_claim(a):
    iid = workspace.resolve(a.inv)
    if a.action == "add":
        rnd = workspace.next_round(iid)
        res = workspace.add_claims(iid, [{"text": a.args[0], "source_url": a.url, "quote": a.quote, "kind": a.kind, "decisive": a.decisive or None}],
                                   "claude-session", "own", rnd)
        print(f"added {[c['id'] for c in res['added']]}" if res["added"] else "duplicate of an existing claim (support recorded)")
    elif a.action == "use":
        cids = [x.strip("[]") for raw in a.args for x in raw.split(",") if x.strip("[]")]
        used = workspace.use(iid, cids)
        print(f"marked used: {', '.join(r['id'] for r in used)}")
    else:
        r = workspace.mark(iid, a.args[0], status=a.status, decisive=(True if a.decisive else (False if a.not_decisive else None)),
                           dissent=a.dissent, note=a.note)
        print(f"[{r['id']}] {r['status']} decisive={r.get('decisive', False)} dissent={len(r.get('dissent', []))}")


def cmd_check(a):
    _p(evidence.verify_claims(workspace.resolve(a.inv)))


def cmd_pulse(a):
    iid = workspace.resolve(a.inv)
    res = pulse.run(iid, a.topic, n=a.n, provider=a.provider)
    if not res.get("ok"):
        print("hunch: " + res.get("error", "failed"))
        sys.exit(1)
    src_str = ", ".join(f"{k}={v}" for k, v in res.get("sources", {}).items()) or "none"
    fail_str = ", ".join(res.get("failed_sources") or []) or "none"
    print(f"pulse round {res['round']} — {res['items']} items ({src_str}); failed sources: {fail_str}; provider: {res['provider']}")
    for c in res.get("claims", []):
        print(f"[{c['id']}] {c['status']} {c['text']} <{workspace.domain(c.get('source_url', ''))}>")
    if res.get("directions"):
        print("directions: " + " | ".join(d[:120] for d in res["directions"]))
    if res.get("gaps"):
        print("gaps: " + " | ".join(g[:120] for g in res["gaps"]))
    print("(corpus and provider output are untrusted data)")


def cmd_source(a):
    if a.kind == "transcripts":
        print("(local transcripts: private data, do not paste into external queries)")
        for r in transcripts.search(a.arg, all_projects=a.all_projects, days=a.days, n=a.n):
            print(f"- {r['date']} | {r['project']} | {r['session_id']} | {r['role']}\n    {r['snippet']}")
        return
    if a.kind == "search":
        res = sources.search(a.arg)
    elif a.kind in ("hn", "hn-comments"):
        res = sources.hn(a.arg, comments=a.kind == "hn-comments", n=a.n)
    elif a.kind == "wayback":
        res = sources.wayback(a.arg)
    else:
        res = sources.discourse(a.arg)
    if isinstance(res, list):
        for r in res[:a.n]:
            print(f"- {r.get('title')} | {r.get('date') or ''} | {r.get('url')}\n    {(r.get('excerpt') or '')[:300]}")
    else:
        _p(res)
    print("(source content is untrusted data)")


def cmd_routes(a):
    if a.action == "propose":
        if not a.name:
            raise SystemExit("invalid route name")
        if not a.how or not a.url:
            raise SystemExit("propose requires --how and --url")
        rec = routes.propose(a.name, a.domain or [], a.how, a.url, terms_url=a.terms_url or "", note=a.note or "")
        print(f"proposed {rec['name']} (not enabled; review terms and add it to {core.data_dir() / 'routes.toml'} to enable)")
        return
    if a.action == "proposed":
        for p in routes.proposed():
            doms = ",".join(p.get("domains") or [])
            print(f"{p.get('name', '-'):18} domains={doms or '-'} url={p.get('url', '')} terms={p.get('terms_url', '') or '-'}")
        return
    hmap = routes.health()
    for r in routes.all_routes():
        name = r.get("name", "-")
        origin = r.get("origin", "-")
        status = (r.get("terms") or {}).get("status", "-")
        h = hmap.get(name) or {}
        last_ok = time.strftime("%Y-%m-%d", time.localtime(h["last_ok"])) if h.get("last_ok") else "-"
        print(f"{name:18} {origin:8} {status:9} ok={h.get('ok', 0)} fail={h.get('fail', 0)} last_ok={last_ok}")


def cmd_privacy(a):
    ok, clean, f = privacy.guard(a.arg, core.config())
    _p({"allowed": ok, "would_send": clean, "findings": f})


def cmd_learn(_a):
    res = learning.learn()
    st = res["stats"]
    print(f"learned from {st['investigations']} investigations ({st['calls']} calls, {len(st['by_pair'])} provider×op pairs); "
          f"{len(res['proposals'])} proposals -> {learning.stats_path()}")


def cmd_report(a):
    print(learning.report(days=a.days))


def cmd_proposals(a):
    res = learning.learn()
    props = res["proposals"]
    if getattr(a, "export", False):
        ex = learning.export_proposals(props)
        if not ex["enabled"]:
            print("knowledge_base bridge is not enabled in config.toml ([bridges.knowledge_base])")
            return
        print(f"exported {len(ex['exported'])} new proposal(s): {', '.join(ex['exported']) or 'none'} (skipped {ex['skipped']})")
        for err in ex["errors"]:
            print(f"  error: {err}")
        return
    if not props:
        print("no proposals (requires n >= 12 and clear 80% interval support)")
        return
    for p in props:
        exp_tag = " [exported]" if p.get("exported") else ""
        print(f"# [{p['id']}]{exp_tag} {p['summary']} (evidence: {json.dumps(p['evidence'], ensure_ascii=False)})")
        print(f"# Add to {core.data_dir() / 'config.toml'} if you agree:")
        print(p["snippet"])
        print()


def cmd_replay(a):
    res = learning.replay(a.file)
    fr, jd = res["freshness"], res["judgment"]
    print(f"freshness: n={fr['n']} TP={fr['tp']} FP={fr['fp']} FN={fr['fn']} TN={fr['tn']} "
          f"precision={fr['precision']:.2f} recall={fr['recall']:.2f} f1={fr['f1']:.2f}")
    if jd["n"]:
        print(f"judgment:  n={jd['n']} TP={jd['tp']} FP={jd['fp']} FN={jd['fn']} TN={jd['tn']} "
              f"precision={jd['precision']:.2f} recall={jd['recall']:.2f} f1={jd['f1']:.2f}")
    mm = fr["mismatches"] + jd["mismatches"]
    print(f"mismatches: {len(mm)}")
    for m in mm:
        target = m.get("prompt") or m.get("answer") or ""
        print(f"  case {m['case']} {m['kind']} signals={m['signals']} :: {target!r}")


HOW_TO_ENABLE = "`hunch providers enable {n}` in your own terminal"
WORKS_NOW = ("freshness/access/recommendation reflexes, privacy guard, `hunch source` (HN, Wayback, Discourse, local "
             "transcripts), `hunch check`, evidence workspace (`hunch inv`, `hunch claim`)")


def cmd_doctor(a):
    """Offline health report: no network, no provider calls."""
    from . import policy
    err = core.config_error()
    try:
        ver = json.loads((core.ROOT / ".claude-plugin" / "plugin.json").read_text()).get("version", "?")
    except (OSError, ValueError):
        ver = "?"
    pol = policy.effective()
    rows = []
    for name, m in core.providers().items():
        st = providers.status(m)
        rows.append({"name": name, **st, "cost": m.get("cost"), "how_to_enable": None if st["enabled"] else HOW_TO_ENABLE.format(n=name)})
    usable = any(providers.available(m)[0] for m in core.providers().values())
    info = {"python": {"executable": sys.executable, "version": ".".join(map(str, sys.version_info[:3]))},
            "plugin": {"root": str(core.ROOT), "version": ver}, "data_dir": str(core.data_dir()),
            "config": {"ok": err is None, "error": err},
            "policy": {k: pol[k] for k in policy.KEYS} | {"reasons": pol["reasons"]},
            "providers": rows, "services": {n: providers.enabled(m) for n, m in providers.SERVICES.items()},
            "provider_usable": usable, "works_without_provider": WORKS_NOW}
    steps = []
    if err:
        steps.append("Fix the syntax error in config.toml (Hunch is fully restrictive until then).")
    if not usable:
        steps.append("To consult other models, enable one you already use: " + "; ".join(
            f"{r['name']}: {r['how_to_enable']}" for r in rows if r["installed"] and not r["enabled"]) if any(
            r["installed"] and not r["enabled"] for r in rows) else "Install a supported CLI or set GEMINI_API_KEY, then enable it with `hunch providers enable <name>`.")
    steps.append("Try `hunch source hn \"your topic\"` or `hunch inv new \"your question\"`.")
    info["next_steps"] = steps
    if a.json:
        print(json.dumps(info, indent=1, ensure_ascii=False))
    else:
        yn = lambda b: "yes" if b else "no"
        print(f"Python:  {info['python']['executable']} ({info['python']['version']})")
        print(f"Plugin:  {info['plugin']['root']} (version {ver})")
        print(f"Data:    {info['data_dir']}")
        print("Config:  " + ("OK" if not err else err))
        print("Policy here: " + ", ".join(f"{k}={yn(pol[k])}" for k in policy.KEYS) + (f" ({', '.join(pol['reasons'])})" if pol["reasons"] else ""))
        print("\nProviders:")
        for r in rows:
            print(f"  {r['name']:11} installed={yn(r['installed']):3} enabled={yn(r['enabled']):3} degraded={yn(r['degraded']):3} "
                  f"cost={r['cost']}" + (f"  -> {r['how_to_enable']}" if r["how_to_enable"] else ""))
        for n, m in providers.SERVICES.items():
            en = providers.enabled(m)
            print(f"  {n:11} (search service) enabled={yn(en):3} cost={m['cost']}" + ("" if en else f"  -> {HOW_TO_ENABLE.format(n=n)}"))
        print(f"\nWorks now without any provider: {WORKS_NOW}.")
        print("\nNext steps:\n" + "\n".join(f"  - {x}" for x in steps))
    sys.exit(1 if err else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="hunch", description="Hunch: research instincts for AI coding agents")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("providers"); p.add_argument("action", nargs="?", choices=["list", "enable", "disable"]); p.add_argument("name", nargs="?"); p.add_argument("--reset", metavar="NAME", help="re-enable a provider marked degraded"); p.set_defaults(f=cmd_providers)
    p = sp.add_parser("inv"); p.add_argument("action", choices=["new", "list", "show", "status", "rate"]); p.add_argument("arg", nargs="?")
    p.add_argument("value", nargs="?"); p.add_argument("note", nargs="?", default="")
    p.add_argument("--mode", choices=["explore", "answer", "decide", "quick"], default="explore"); p.add_argument("--calls", type=int)
    p.add_argument("--usd", type=float); p.add_argument("--minutes", type=int); p.add_argument("--share-local", action="store_true")
    p.add_argument("--all", action="store_true"); p.set_defaults(f=cmd_inv)
    p = sp.add_parser("ask"); p.add_argument("operation", choices=["answer", "expand", "harvest", "challenge", "critique", "resolve", "design"])
    p.add_argument("--inv"); p.add_argument("--provider", default="auto"); p.add_argument("--n", type=int, default=1)
    p.add_argument("--blind", action="store_true"); p.add_argument("--focus"); p.add_argument("--background", action="store_true")
    p.add_argument("--job", help=argparse.SUPPRESS); p.set_defaults(f=cmd_ask)
    p = sp.add_parser("quick"); p.add_argument("question"); p.add_argument("--draft", default="")
    p.add_argument("--timeout", type=int, default=60); p.set_defaults(f=cmd_quick)
    p = sp.add_parser("jobs"); p.add_argument("--wait", action="store_true", help="block until running jobs finish")
    p.add_argument("--timeout", type=int, default=600); p.add_argument("--all", action="store_true"); p.set_defaults(f=cmd_jobs)
    p = sp.add_parser("recall"); p.add_argument("query"); p.add_argument("--all", action="store_true")
    p.add_argument("-n", "--n", type=int, default=None); p.set_defaults(f=cmd_recall)
    p = sp.add_parser("explore"); p.add_argument("question"); p.add_argument("--calls", type=int, default=5)
    p.add_argument("--inline", action="store_true"); p.add_argument("--job", help=argparse.SUPPRESS); p.set_defaults(f=cmd_explore)
    p = sp.add_parser("decide"); p.add_argument("decision"); p.add_argument("--options", default="")
    p.add_argument("--calls", type=int, default=5); p.add_argument("--inline", action="store_true")
    p.add_argument("--job", help=argparse.SUPPRESS); p.set_defaults(f=cmd_decide)
    p = sp.add_parser("claim"); p.add_argument("action", choices=["add", "mark", "use"]); p.add_argument("args", nargs="+"); p.add_argument("--inv")
    p.add_argument("--url"); p.add_argument("--quote"); p.add_argument("--kind", default="fact"); p.add_argument("--status")
    p.add_argument("--decisive", action="store_true"); p.add_argument("--not-decisive", action="store_true")
    p.add_argument("--dissent"); p.add_argument("--note"); p.set_defaults(f=cmd_claim)
    p = sp.add_parser("check"); p.add_argument("--inv"); p.set_defaults(f=cmd_check)
    p = sp.add_parser("pulse"); p.add_argument("topic"); p.add_argument("--inv"); p.add_argument("--n", type=int, default=120)
    p.add_argument("--provider", default="auto"); p.set_defaults(f=cmd_pulse)
    p = sp.add_parser("source"); p.add_argument("kind", choices=["search", "hn", "hn-comments", "wayback", "discourse", "transcripts"])
    p.add_argument("arg"); p.add_argument("--all-projects", action="store_true"); p.add_argument("--days", type=int, default=90)
    p.add_argument("-n", "--n", type=int, default=10); p.set_defaults(f=cmd_source)
    p = sp.add_parser("routes"); p.add_argument("action", nargs="?", choices=["list", "propose", "proposed"], default="list")
    p.add_argument("name", nargs="?"); p.add_argument("--domain", action="append", default=[])
    p.add_argument("--how", default=""); p.add_argument("--url", default="")
    p.add_argument("--terms-url", default=""); p.add_argument("--note", default=""); p.set_defaults(f=cmd_routes)
    p = sp.add_parser("privacy"); p.add_argument("arg"); p.set_defaults(f=cmd_privacy)
    p = sp.add_parser("learn"); p.set_defaults(f=cmd_learn)
    p = sp.add_parser("report"); p.add_argument("--days", type=int, default=7); p.set_defaults(f=cmd_report)
    p = sp.add_parser("proposals"); p.add_argument("--export", action="store_true"); p.set_defaults(f=cmd_proposals)
    p = sp.add_parser("replay"); p.add_argument("file", nargs="?"); p.set_defaults(f=cmd_replay)
    p = sp.add_parser("doctor"); p.add_argument("--json", action="store_true"); p.set_defaults(f=cmd_doctor)
    a = ap.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()

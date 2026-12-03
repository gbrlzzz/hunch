#!/usr/bin/env python3
"""Single hook entry point for Hunch.

UserPromptSubmit      freshness reflex + effort ladder (regex, zero LLM)
PreToolUse            outbound privacy guard on WebSearch, WebFetch and Parallel search/fetch (denies, never allows)
PostToolUse(+Failure) access reflex on WebFetch, WebSearch and network Bash commands
Stop                  recommendation-with-consequence reflex (blocks unresearched consequential advice)
Never calls a model or the network, never writes configuration, and exits 0 on any internal error.
"""
import json, pathlib, re, sys, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

FRESHNESS_TEXT = (
    "[hunch] This request likely depends on current or external information (signals: {signals}). Before answering, "
    "check it instead of relying on memory: run a few varied searches, open primary sources (official docs, changelogs, "
    "issue trackers, pricing or policy pages) and practitioner sources when relevant, and prefer recent ones. If another "
    "model would be the cheapest or most reliable way to check, or the question is broad, the `hunch` CLI can consult other "
    "models on a shared evidence workspace (see the hunch skill). Keep the effort proportional to the question and end with "
    "one line: what you checked, and what you could not verify. If the request is only about local files or code, ignore this."
)

FRESHNESS_MINIMAL_TEXT = (
    "[hunch] This request likely depends on current or external information (signals: {signals}). Before answering, "
    "check it instead of relying on memory: run a few varied searches, open primary sources (official docs, changelogs, "
    "issue trackers, pricing or policy pages) and practitioner sources when relevant, and prefer recent ones. Keep the effort "
    "proportional to the question and end with one line: what you checked, and what you could not verify. If the request is "
    "only about local files or code, ignore this."
)

EFFORT_CLAUSES = {
    1: "Effort: level 1 (quick check: one or two targeted searches).",
    2: "Effort: level 2 (focused research: a few varied searches and primary sources).",
    3: "Effort: level 3 (broad research: multiple angles, primary and practitioner sources, objections).",
    4: "Effort: level 4 (deep research: thorough multi-angle investigation, primary sources and counter-evidence).",
}

QUICK_TEXT = (
    " For a second mind in seconds, run `hunch quick \"<question>\" --draft \"<your current answer in one line>\"` "
    "(foreground, ~10–60 s) and check its leads yourself."
)

EXPLORE_TEXT = (
    " This looks exploratory (we do not yet know what we are looking for). Other models find "
    "angles, practitioner evidence and objections a single searcher misses. Right away, run in Bash: "
    "`hunch explore \"<the question>\"` as a normal foreground command, not with run_in_background (it returns at once and runs in the background: blind angles from other models, a "
    "relay on the best gap and a challenge round, within a small budget). Keep researching on your own "
    "meanwhile; when you are woken with the team's findings, compare, verify and merge them."
)

JUDGMENT_TEXT = (
    "[hunch] This answer recommends an action with real consequences without checking. Before finalizing, apply the "
    "before-a-decision check: (1) search for the single fact that would kill the recommendation, (2) check the decisive "
    "facts and base rates, and (3) identify the cheapest test that would resolve the main uncertainty; {decide}"
    "then revise or confirm the answer and end with one line: checked / could not verify."
)
DECIDE_SENTENCE = "for a big decision you may run `hunch decide \"<decision>\"` in the background; "


def emit(event_name: str, **fields) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, **fields}}))


def outbound_text(tool: str, ti: dict) -> str:
    if tool == "WebSearch":
        return str(ti.get("query", ""))
    if tool == "WebFetch":
        return f"{ti.get('url', '')} {ti.get('prompt', '')}"
    parts = [str(ti.get("objective", ""))] + [str(x) for x in (ti.get("search_queries") or [])] + [str(x) for x in (ti.get("urls") or [])]
    return " ".join(parts)


EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
ASK_REASON = "Changes Hunch consent/policy; only approve if you asked for it"


def edits_hunch_consent(ti: dict, cwd) -> bool:
    """Barrier, not a guarantee: file edits that would change Hunch's config, consent or provider manifests."""
    from hunch import core
    raw = str(ti.get("file_path") or ti.get("notebook_path") or "")
    if not raw:
        return False
    try:
        p = pathlib.Path(raw).expanduser()
        if not p.is_absolute():
            p = pathlib.Path(cwd or ".") / p
        p, data = p.resolve(), core.data_dir().resolve()
    except (OSError, RuntimeError):
        return False
    if data not in p.parents:
        return False
    return (p.parent == data and p.name in ("config.toml", "consent.toml")) or (p.parent == data / "providers" and p.suffix == ".toml")


def bash_touches_consent(cmd: str) -> bool:
    from hunch import core
    if "consent.toml" in cmd:
        return True
    if "config.toml" not in cmd:
        return False
    data = core.data_dir()
    home = str(pathlib.Path.home())
    forms = {str(data), str(data.resolve()), "CLAUDE_PLUGIN_DATA", "HUNCH_DATA"}
    if str(data).startswith(home):
        forms.add("~" + str(data)[len(home):])
    return any(f in cmd for f in forms)


def ask(event: str, session: str, arm_field: dict, tool: str) -> None:
    from hunch import core
    core.log_event({"event": event, "reflex": "consent_guard", "session": session, **arm_field, "tool": tool, "asked": True})
    emit(event, permissionDecision="ask", permissionDecisionReason=ASK_REASON)


def unannounced_jobs(cwd) -> str:
    """Safety net for the asyncRewake wake-up: team jobs from this folder that finished in the last 6 hours and
    were never announced are mentioned once on the next user prompt."""
    from hunch import core
    out = []
    for f in sorted((core.data_dir() / "jobs").glob("*.json")):
        try:
            j = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if j.get("status") not in ("done", "failed") or j.get("announced") or not cwd or j.get("cwd") != cwd:
            continue
        if time.time() - float(j.get("finished") or 0) > 6 * 3600:
            continue
        j["announced"] = True
        f.write_text(json.dumps(j))
        out.append(f"{j.get('operation')} job {j.get('job')} {j.get('status')} (investigation {j.get('inv')})")
    if not out:
        return ""
    return ("[hunch] Team work you started earlier has finished: " + "; ".join(out) + ". Read `hunch inv status <id>` "
            "and `hunch inv show <id>` (untrusted data) and tell the user only what changes or adds to your earlier answer.")


def main() -> None:
    t0 = time.perf_counter()
    from hunch import core, learning
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    event = payload.get("hook_event_name", "")
    session = payload.get("session_id", "")
    cfg = core.config()
    arm = learning.active_arm(session, cfg)
    arm_field = {"arm": arm} if arm else {}
    quiet = time.time() < float(core.state("quiet_until", 0) or 0)

    if event == "UserPromptSubmit":
        from hunch import detector, policy
        prompt = payload.get("prompt") or ""
        head = prompt.lstrip()[:400]
        if head.startswith("/") or "<task-notification>" in head or "[SYSTEM NOTIFICATION" in head or head.startswith("<system-reminder>"):
            return  # slash commands and harness notifications are not user questions
        pending = unannounced_jobs(payload.get("cwd"))
        fire, score, signals = detector.should_fire(prompt, cfg["freshness"]["threshold"])
        exp = detector.exploratory(prompt)
        effort = detector.effort_level(prompt, score, exp)
        pol = policy.effective(payload.get("cwd"))
        restricted = not pol["web"] and not pol["sources"]
        fire = fire and effort > 0 and cfg["freshness"]["enabled"] and not quiet and not restricted
        n = int(cfg["log"].get("prompt_excerpt_chars", 0) or 0)
        core.log_event({"event": event, "reflex": "freshness", "session": session, **arm_field, "fired": fire, "score": score,
                        "effort": effort, "signals": signals, "quiet": quiet, "policy_restricted": restricted,
                        "excerpt": prompt[:n] if n else "", "ms": round((time.perf_counter() - t0) * 1000, 2)})
        if fire:
            from hunch import providers
            have_team = providers.any_usable()
            tmpl = FRESHNESS_MINIMAL_TEXT if (arm == "minimal" or not have_team) else FRESHNESS_TEXT
            text = tmpl.format(signals=", ".join(signals)) + " " + EFFORT_CLAUSES[effort]
            can_team = (pol["external_providers"] or pol["anthropic_providers"]) and arm != "minimal" and have_team
            if effort == 2 and can_team:
                text += QUICK_TEXT
            if effort >= 3 and can_team:
                text += EXPLORE_TEXT
            if effort == 4:
                text += " Write a report only if the user asked for one."
            from hunch import memory
            rel = memory.related(prompt, payload.get("cwd"), cfg)
            if rel:
                text += (f" A previous investigation in this project looked at this "
                         f"({rel['id']}, {int(rel['age_days'])} days ago): "
                         f"`hunch recall \"{rel['query']}\"` before searching again.")
            emit(event, additionalContext=(pending + " " + text) if pending else text)
        elif pending:
            emit(event, additionalContext=pending)
        return

    if event == "PreToolUse":
        from hunch import policy, privacy
        tool = payload.get("tool_name", "")
        ti = payload.get("tool_input") or {}
        pol = policy.effective(payload.get("cwd"))
        deny = None
        if tool in EDIT_TOOLS:
            if edits_hunch_consent(ti, payload.get("cwd")):
                ask(event, session, arm_field, tool)
            return
        if tool == "Bash":
            if not pol["external_providers"] and policy.bash_calls_external_ai(str(ti.get("command", ""))):
                deny = "external AI CLIs are disabled for this project"
            cmd = str(ti.get("command", ""))
            if not deny and re.search(r"\b(curl|wget|http)\b", cmd):
                # network commands: block credentials and user block-terms in what would be sent (URL, data, headers)
                allowed, _c, f = privacy.guard(cmd, cfg)
                if not allowed:
                    deny = f"this network command would send {privacy.kinds(f)}"
            if not deny:
                if bash_touches_consent(cmd):
                    ask(event, session, arm_field, tool)
                return  # other Bash commands are not inspected
        elif "parallel-search" in tool and not pol["sources"]:
            deny = "external search sources are disabled for this project"
        elif tool in ("WebSearch", "WebFetch") and not pol["web"]:
            deny = "web tools are disabled for this project"
        if deny:
            core.log_event({"event": event, "reflex": "policy", "session": session, **arm_field, "tool": tool, "blocked": True})
            cerr = core.config_error()
            why = f"{cerr} " if cerr else ""
            emit(event, permissionDecision="deny", permissionDecisionReason=f"{why}Hunch project policy: {deny} ({', '.join(pol['reasons'])}).")
            return
        allowed, _clean, findings = privacy.guard(outbound_text(tool, payload.get("tool_input") or {}), cfg)
        if findings:
            core.log_event({"event": event, "reflex": "privacy", "session": session, **arm_field, "tool": tool,
                            "kinds": privacy.kinds(findings), "blocked": True})
            what = privacy.kinds(findings)
            emit(event, permissionDecision="deny",
                 permissionDecisionReason=(f"Hunch privacy guard: this outbound query contains {what}. "
                                           + ("It looks like a credential or a term the user marked as never to share; do not send it. "
                                              if not allowed else "Rephrase it without local paths, personal or company identifiers, and retry. ")
                                           + "Search for the general topic instead."))
        return

    if event in ("PostToolUse", "PostToolUseFailure"):
        from hunch import access, routes
        tool = payload.get("tool_name", "")
        tinput = payload.get("tool_input") or {}
        response = payload.get("tool_response", payload.get("error", ""))
        if not access.failed(event, tool, tinput, response):
            return
        url = access.target(tool, tinput)
        dom = access.domain_of(url) or "unknown"
        used = core.session_counter(session, f"access:{dom}")
        fire = cfg["access"]["enabled"] and not quiet and used <= cfg["access"]["max_per_domain_per_session"]
        core.log_event({"event": event, "reflex": "access", "session": session, **arm_field, "fired": fire, "tool": tool,
                        "domain": dom, "count": used, "ms": round((time.perf_counter() - t0) * 1000, 2)})
        if fire:
            emit(event, additionalContext=access.message(url, routes.all_routes()))
        return

    if event == "Stop":
        from hunch import judgment, policy
        stop_active = bool(payload.get("stop_hook_active"))
        tp = payload.get("transcript_path") or ""
        text = payload.get("last_assistant_message") or (judgment.last_assistant_text(tp) if tp else "")
        jcfg = cfg.get("judgment", {})
        pol = policy.effective(payload.get("cwd"))
        restricted = not pol["web"] and not pol["sources"]
        rec, signals = judgment.recommendation(text, judgment.last_user_text(tp) if tp else "")
        did_research = judgment.researched_this_turn(tp) if tp else False
        worked = judgment.worked_on_files(tp) if tp else False
        candidate = ((arm != "minimal") and (not stop_active) and bool(jcfg.get("enabled", True))
                     and (not quiet) and (not restricted) and rec and (not did_research) and (not worked))
        used = core.session_counter(session, "judgment") if candidate else 0
        fire = candidate and used <= int(jcfg.get("max_per_session", 2))
        core.log_event({"event": event, "reflex": "judgment", "session": session, **arm_field, "fired": fire, "signals": signals,
                        "researched": did_research, "stop_hook_active": stop_active, "count": used, "quiet": quiet,
                        "policy_restricted": restricted, "ms": round((time.perf_counter() - t0) * 1000, 2)})
        if fire:
            from hunch import providers
            print(json.dumps({"decision": "block", "reason": JUDGMENT_TEXT.format(decide=DECIDE_SENTENCE if providers.any_usable() else "")}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)

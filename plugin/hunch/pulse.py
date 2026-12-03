"""Community pulse: collect many first-hand practitioner comments about a topic,
have one model read them in bulk, and check every quote mechanically against the corpus.
"""
import time

from . import core, evidence, policy, privacy, providers, sources, team, workspace


def _norm(s: str) -> str:
    return " ".join(evidence._norm(s).split())


def _quote_status(quote: str, target_text: str) -> str:
    words = _norm(quote).split()
    if not words:
        return "quote_missing"
    probe = " ".join(words[:8])
    return "quote_found" if probe in _norm(target_text) else "quote_missing"


def _collect(topic: str, n: int) -> tuple[list[dict], dict[str, int], list[str]]:
    raw_batches = []
    failed = []

    try:
        raw_batches.append(("hn", sources.hn(topic, comments=True, n=min(n, 100)) or []))
    except (SystemExit, Exception):
        failed.append("hn")

    try:
        raw_batches.append(("search", sources.search(
            objective=f"First-hand discussions, complaints, workarounds and experiences about: {topic}",
            queries=[f"{topic} reddit", f"{topic} forum", f"{topic} problems", f"{topic} alternatives"],
        ) or []))
    except (SystemExit, Exception):
        failed.append("search")

    items = []
    counts: dict[str, int] = {}
    seen: set[str] = set()
    for src, batch in raw_batches:
        for it in batch:
            if len(items) >= n:
                break
            if not isinstance(it, dict):
                continue
            text = " ".join(str(it.get("excerpt") or "").split())
            if len(text) < 60 or text in seen:
                continue
            seen.add(text)
            items.append({
                "id": f"P{len(items) + 1}",
                "url": it.get("url") or "",
                "date": it.get("date") or "",
                "text": text,
                "source": src,
            })
            counts[src] = counts.get(src, 0) + 1
        if len(items) >= n:
            break
    return items, counts, failed


def run(iid: str, topic: str, n: int = 120, provider: str = "auto") -> dict:
    meta = workspace.meta(iid)
    ok, why = team.budget_left(meta)
    if not ok:
        return {"ok": False, "error": why}

    items, counts, failed_sources = _collect(topic, n)
    if len(items) < 5:
        return {"ok": False, "error": "too little material", "items": len(items), "failed_sources": failed_sources}

    rnd = workspace.next_round(iid)
    corpus = "\n".join(f"[{it['id']} {it['source']} {it['date']}] {it['text'][:900]}" for it in items)
    workspace.save_raw(iid, f"pulse-r{rnd}-corpus.txt", corpus)

    if provider == "auto":
        chosen = team.choose("read", n=1)
    else:
        ms = core.providers()
        m = ms.get(provider)
        chosen = [(provider, m)] if m and policy.provider_allowed(m) else []
    if not chosen:
        return {"ok": False, "error": "no available or permitted provider for 'read'"}
    name, manifest = chosen[0]

    tmpl = (core.ROOT / "prompts" / "pulse.md").read_text()
    contract = (core.ROOT / "prompts" / "_contract.md").read_text()
    prompt = tmpl.format(topic=topic, corpus=corpus) + contract

    allowed, clean, findings = privacy.guard(prompt, core.config())
    core.jsonl_append(core.data_dir() / "outbound.jsonl", {
        "ts": time.time(), "inv": iid, "operation": "pulse",
        "to": [name], "chars": len(clean), "removed": privacy.kinds(findings), "blocked": not allowed,
    })
    if not allowed:
        return {"ok": False, "error": f"privacy guard blocked the request ({privacy.kinds(findings)})"}

    res = providers.call(manifest, clean)
    workspace.spend(iid, 1, float(res.get("usd") or 0), float(res.get("seconds") or 0))
    workspace.save_raw(iid, f"pulse-r{rnd}-{name}.txt", res.get("text") or res.get("error", ""))

    if not res.get("ok"):
        core.jsonl_append(core.data_dir() / "ledger.jsonl", {
            "ts": time.time(), "inv": iid, "provider": name, "operation": "pulse", "ok": False,
        })
        return {"ok": False, "error": (res.get("error") or "provider call failed")[:200], "provider": name}

    p = team.parse(res.get("text"))
    by_id = {it["id"]: it for it in items}
    full_text = " ".join(it["text"] for it in items)

    prepared = []
    for raw_c in p["claims"]:
        if not isinstance(raw_c, dict) or not str(raw_c.get("text", "")).strip():
            continue
        c = dict(raw_c)
        sid = str(c.get("source_id") or "").strip().strip("[]").upper()
        if sid:
            item = by_id.get(sid)
            if item:
                if item.get("url"):
                    c["source_url"] = item["url"]
                qstatus = _quote_status(c.get("quote", ""), item["text"])
            else:
                qstatus = "quote_missing"
        else:
            qstatus = _quote_status(c.get("quote", ""), full_text)
        prepared.append((c, qstatus))

    added_res = workspace.add_claims(iid, [c for c, _ in prepared], name, "pulse", rnd)
    status_by_cid = {}
    idx = 0
    for a in added_res["added"]:
        while idx < len(prepared):
            pc, st = prepared[idx]
            idx += 1
            if str(pc["text"])[:1200] == a["text"] and pc.get("source_url") == a.get("source_url"):
                status_by_cid[a["id"]] = st
                break

    if status_by_cid:
        with workspace.lock(iid):
            rows = workspace.claims(iid)
            for r in rows:
                if r["id"] in status_by_cid:
                    r["status"] = status_by_cid[r["id"]]
            workspace._rewrite_claims(iid, rows)

    returned = len(prepared)
    found = sum(1 for _, st in prepared if st == "quote_found")
    quality = round(found / returned, 3) if returned else 0.0

    rec = {
        "round": rnd, "provider": name, "operation": "pulse", "blind": False,
        "returned": returned, "new": len(added_res["added"]), "dup": added_res["dups"],
        "new_domains": [], "gaps": p["gaps"][:8], "directions": p["directions"][:8],
        "parsed": p["parsed"], "items": len(items), "sources": counts,
        "usd": res.get("usd", 0), "seconds": res.get("seconds"), "ts": time.time(),
    }
    workspace.add_round(iid, rec)
    core.jsonl_append(core.data_dir() / "ledger.jsonl", {
        "ts": time.time(), "inv": iid, "provider": name, "operation": "pulse",
        "ok": True, "quality": quality, "basis": "quote_check",
        "usd": res.get("usd", 0), "seconds": res.get("seconds"),
    })

    out_claims = [
        {
            "id": a["id"],
            "text": a["text"],
            "status": status_by_cid.get(a["id"], a["status"]),
            "source_url": a.get("source_url", ""),
        }
        for a in added_res["added"]
    ]
    return {
        "ok": True, "round": rnd, "items": len(items), "sources": counts,
        "failed_sources": failed_sources, "provider": name,
        "claims": out_claims, "gaps": p["gaps"][:8], "directions": p["directions"][:8],
    }

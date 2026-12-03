"""Mechanical verification and investigation status (quality, novelty, stopping advice).

Verification is cheap and LLM-free: does the URL resolve, does the quoted text appear in the page.
Fetched pages are stored as untrusted data in raw/ and never executed or interpreted as instructions.
"""
import html, re, time, unicodedata, urllib.error, urllib.parse, urllib.request

from . import core, netsafe, privacy, workspace

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36 hunch-research"
REDIRECT_ALLOWLIST = ("vertexaisearch.cloud.google.com", "www.google.com/url", "google.com/url")


_SafeRedirectHandler = netsafe.SafeRedirectHandler  # every hop re-checked: http(s), public address, no credentials


def _is_redirect_url(url: str, allowlist=None) -> bool:
    try:
        u = urllib.parse.urlparse(url or "")
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    host, netloc, path = u.hostname.lower(), u.netloc.lower(), u.path or ""
    for entry in (REDIRECT_ALLOWLIST if allowlist is None else allowlist):
        entry = entry.lower()
        if "/" in entry:
            ehost, epath = entry.split("/", 1)
            epath = "/" + epath
            if (host == ehost or netloc == ehost) and (path == epath or path.startswith(epath + "/")):
                return True
        elif host == entry or netloc == entry:
            return True
    return False


def _follow_redirect(url: str, timeout: int = 15, max_bytes: int = 65_536) -> str | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en,pt;q=0.8"}, method="GET")
    try:
        with netsafe.open_url(req, timeout) as r:
            r.read(max_bytes)
            final = r.geturl()
            if final and final != url and not netsafe.check_url(final):
                return final
    except urllib.error.HTTPError as e:
        final = e.geturl()
        if final and final != url and not netsafe.check_url(final) and not _is_redirect_url(final):
            return final
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        pass
    return None


def resolve_redirects(iid: str) -> int:
    rows = workspace.claims(iid)
    updates = {}
    for r in rows:
        url = r.get("source_url") or ""
        if url and _is_redirect_url(url):
            final = _follow_redirect(url, timeout=15, max_bytes=65_536)
            if final and final != url:
                updates[r["id"]] = (final, url)
    if updates:
        with workspace.lock(iid):
            rows = workspace.claims(iid)
            for r in rows:
                if r["id"] in updates:
                    final, orig = updates[r["id"]]
                    r.setdefault("via", orig)
                    r["source_url"] = final
            workspace._rewrite_claims(iid, rows)
    return len(updates)


def fetch(url: str, timeout: int = 20, max_bytes: int = 2_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en,pt;q=0.8"})
    try:
        with netsafe.open_url(req, timeout) as r:
            body = r.read(max_bytes).decode("utf-8", "ignore")
            return r.status, body
    except urllib.error.HTTPError as e:
        return e.code, ""
    except urllib.error.URLError as e:
        if "blocked" in str(e.reason):
            return -1, str(e.reason)[:200]  # refused by netsafe: not evidence that the page is dead
        return 0, str(e)[:200]
    except (TimeoutError, ValueError, OSError) as e:
        return 0, str(e)[:200]


def text_of(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page))).strip()


def _norm(s: str) -> str:
    """Lowercase, Unicode-normalize, drop punctuation and collapse whitespace (so "R$ 359/mês" == "R$ 359 / mês").
    Only formatting is normalized; the words and their order must still match."""
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"[^\w]+", " ", s)
    return " ".join(s.split())


ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:\.\.\.|…)\s*\]|\.\.\.|…)\s*")
MIN_QUOTE_WORDS = 4
THIN_PAGE_CHARS = 1500


def quote_check(quote: str, page_text: str) -> str:
    """Strict literal check. Returns "found", "missing", "short" (too short to prove anything) or "unreadable".

    The whole quote must appear after formatting normalization. A quote with an ellipsis is split into its
    parts; each part with 3+ words must appear, in order. No fuzzy or partial matching: a page that only
    shares some words with the quote does not confirm it.
    """
    parts = [_norm(x) for x in ELLIPSIS.split(quote or "")]
    parts = [x for x in parts if x]
    # Every part must be long enough to mean something; a quote made of fragments proves nothing.
    if not parts or any(len(x.split()) < 3 for x in parts) or sum(len(x.split()) for x in parts) < MIN_QUOTE_WORDS:
        return "short"
    page = " " + _norm(page_text) + " "
    pos = 0
    for part in parts:
        i = page.find(" " + part + " ", pos)  # whole words only: "cat" never matches "concatenate"
        if i < 0:
            return "unreadable" if len(page) < THIN_PAGE_CHARS else "missing"
        pos = i + len(part) + 1
    return "found"


def _quote_patch(quote: str, txt: str) -> dict:
    q = (quote or "").strip()
    if not q:
        return {"status": "url_ok"}
    res = quote_check(q, txt)
    if res == "found":
        return {"status": "quote_found"}
    if res == "missing":
        return {"status": "quote_missing"}
    # The page loads but proves nothing about the quote: too short to be evidence, or the readable text is
    # too thin (pages rendered by JavaScript). Absence there is not evidence of fabrication.
    return {"status": "url_ok", "check": "quote too short to verify" if res == "short" else "page text unreadable (needs JavaScript?)"}


def _sources_allowed() -> bool:
    try:
        from . import policy
        return bool(policy.effective()["sources"])
    except Exception:
        return False


def _archived_text(url: str):
    try:
        from . import sources
        d = sources.wayback(url)
        if not d.get("available") or not d.get("url"):
            return None
        code, body = fetch(d["url"])
        if code and 200 <= code < 400 and body:
            return text_of(body), str(d.get("timestamp") or "")[:8]
    except (Exception, SystemExit):
        return None
    return None


def verify_claims(iid: str, limit: int = 25) -> dict:
    if not _sources_allowed():
        from . import policy
        return {"blocked": "project policy disables external sources here", "reasons": policy.effective()["reasons"]}
    resolve_redirects(iid)
    rows = workspace.claims(iid)
    done = {"url_ok": 0, "url_dead": 0, "quote_found": 0, "quote_missing": 0, "skipped": 0}
    checked = {}
    n = 0
    for r in rows:
        if r["status"] != "unverified" or not r.get("source_url") or n >= limit:
            done["skipped"] += 1
            continue
        n += 1
        why = netsafe.check_url(r["source_url"])
        ok, _clean, found = privacy.guard(r["source_url"], core.config())
        if why or not ok or found:
            checked[r["id"]] = {"status": "unverified", "check": "not fetched: " + (why or "privacy guard")}
            done["skipped"] += 1
            continue
        code, body = fetch(r["source_url"])
        patch = {}
        if code == -1:
            patch.update(status="unverified", check="not fetched: " + body)
        elif code and 200 <= code < 400 and body:
            txt = text_of(body)
            workspace.save_raw(iid, f"src-{r['id']}.txt", txt[:200_000])
            patch.update(_quote_patch(r.get("quote", ""), txt))
        elif code in (401, 403, 429, 999) and r.get("quote") and _sources_allowed():
            # Blocked for automated readers: try the Internet Archive copy for the quote only. The page status
            # stays honest ("via archive"), and a missing quote there is not counted against the source.
            snap = _archived_text(r["source_url"])
            if snap:
                txt, when = snap
                workspace.save_raw(iid, f"src-{r['id']}.txt", txt[:200_000])
                qp = _quote_patch(r.get("quote", ""), txt)
                if qp["status"] == "quote_found":
                    patch.update(qp, check=f"http {code}; quote found in archive copy {when}")
                else:
                    patch.update(status="unverified", check=f"http {code}; archive copy {when} did not settle it")
            else:
                patch.update(status="unverified", check=f"http {code}")
        else:
            # Many sites block automated readers (403/429); that is not evidence the page is fake.
            patch["status"] = "url_dead" if code in (404, 410) or code == 0 else "unverified"
            patch["check"] = f"http {code}"
        if patch["status"] in ("url_ok", "quote_found"):
            patch["checked_at"] = round(time.time(), 1)
        checked[r["id"]] = patch
        done[patch["status"]] = done.get(patch["status"], 0) + 1
    with workspace.lock(iid):
        rows = workspace.claims(iid)
        for r in rows:
            if r["id"] in checked:
                r.update(checked[r["id"]])
        workspace._rewrite_claims(iid, rows)
    for prov in {r.get("provider") for r in rows if r.get("provider")}:
        mine = [r for r in rows if r.get("provider") == prov and r["status"] != "unverified"]
        if mine:
            good = sum(r["status"] in ("quote_found", "supported") for r in mine)
            core.jsonl_append(core.data_dir() / "ledger.jsonl", {"ts": time.time(), "inv": iid, "provider": prov,
                              "operation": "verified_sources", "ok": True, "quality": round(good / len(mine), 3), "basis": "quote found or supported"})
    return done


def status(iid: str) -> dict:
    m = workspace.meta(iid)
    rows = workspace.claims(iid)
    rds = workspace.rounds(iid)
    total = len(rows)
    sourced = sum(1 for r in rows if r.get("source_url"))
    accessible = sum(r["status"] == "url_ok" for r in rows)  # the page opens; says nothing about the claim
    quote_found = sum(r["status"] == "quote_found" for r in rows)
    supported = sum(r["status"] == "supported" for r in rows)
    verified = quote_found + supported  # independent of Claude's own acceptance
    relied_on = sum(1 for r in rows if r.get("used") or r["status"] == "accepted")  # influence, not truth
    dead = sum(r["status"] in ("url_dead", "quote_missing", "refuted") for r in rows)
    corroborated = sum(1 for r in rows if r.get("also_from") or r.get("corroborates"))
    novel_new = {}
    for r in rows:
        if not r.get("corroborates"):
            novel_new[r.get("round")] = novel_new.get(r.get("round"), 0) + 1
    open_decisive = [r["id"] for r in rows if (r.get("decisive") or r.get("dissent")) and r["status"] not in ("accepted", "refuted")]
    suggested = [r["id"] for r in rows if r.get("suggested_decisive") and not r.get("decisive")]
    by_round = {}
    for rd in rds:
        b = by_round.setdefault(rd["round"], {"returned": 0, "new": 0, "directions": 0, "new_domains": 0, "ops": set()})
        b["returned"] += rd["returned"]; b["new"] += rd["new"]; b["directions"] += len(rd.get("directions", []))
        b["new_domains"] += len(rd.get("new_domains", [])); b["ops"].add(rd["operation"])
    # novelty = claims that neither duplicate nor corroborate earlier ones, over claims returned in that round
    novelty = [round(novel_new.get(k, 0) / b["returned"], 2) if b["returned"] else 0.0 for k, b in sorted(by_round.items())]
    directions = [b["directions"] for _k, b in sorted(by_round.items())]
    ops_done = {o for b in by_round.values() for o in b["ops"]}
    # Stopping advice. Exploration: low novelty AND no new directions for two rounds, after a blind round.
    advice, why = "continue", []
    blind_done = any(rd.get("blind") for rd in rds)
    if len(novelty) >= 2 and all(x < 0.3 for x in novelty[-2:]) and sum(directions[-2:]) == 0:
        advice, why = ("stop" if blind_done else "one blind round, then stop"), ["two rounds with little novelty and no new directions"]
    if "challenge" not in ops_done and total >= 5:
        why.append("no challenge round yet (look for the kill shot before concluding)")
    if open_decisive:
        why.append(f"decisive/disputed claims still open: {', '.join(open_decisive[:6])}")
        if advice == "stop":
            advice = "resolve open decisive claims, then stop"
    if m["mode"] == "answer" and verified >= 3 and not open_decisive and "challenge" in ops_done:
        advice, why = "stop", why + ["answer mode: enough verified evidence and a challenge round done"]
    return {"id": iid, "question": m["question"], "mode": m["mode"], "claims": total, "sourced": sourced,
            "verified": verified, "quote_found": quote_found, "supported": supported, "url_ok_only": accessible,
            "relied_on": relied_on, "dead_or_missing": dead, "corroborated": corroborated, "open_decisive": open_decisive, "suggested_decisive": suggested[:12],
            "rounds": len(by_round), "novelty_by_round": novelty, "directions_by_round": directions,
            "operations": sorted(ops_done), "spent": m["spent"], "budget": m["budget"], "advice": advice, "why": why,
            "rating": m.get("rating")}

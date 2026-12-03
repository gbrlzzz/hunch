"""Shared evidence workspace: one directory per investigation, outside the user's repositories.

${data}/investigations/<id>/
  meta.json      question, mode, cwd, budget, spent, status, privacy
  claims.jsonl   one claim per line (text, source_url, quote, kind, status, decisive, dissent, provider, operation, round)
  rounds.jsonl   one line per operation round: provider, operation, returned, new, dup, new_domains, directions, cost
  raw/           raw provider outputs (untrusted data, kept for audit and grep checks)
Claims tagged decisive or with dissent can never be silently dropped: they stay until resolved by a mark.
"""
import contextlib, fcntl, hashlib, json, os, re, threading, time, urllib.parse

from . import core

ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
# Verification ladder (what the evidence shows) is kept apart from use (what Claude did with it):
#   url_ok = page accessible · quote_found = quote literally on the page (machine check) ·
#   supported = someone read the source and it states the claim (needs a source_url) ·
#   accepted = Claude chose to rely on it (utility, NOT proof of truth) · disputed / refuted.
STATUSES = ("unverified", "url_ok", "url_dead", "quote_found", "quote_missing", "supported", "accepted", "disputed", "refuted")
_LOCK_STATE = threading.local()


@contextlib.contextmanager
def lock(iid: str):
    p = root() / iid / ".lock"
    held = getattr(_LOCK_STATE, "held", None)
    if held is None:
        held = _LOCK_STATE.held = {}
    key = str(p)
    if held.get(key, 0) > 0:
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    with open(p, "a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _atomic_write(path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(text)
    os.replace(tmp, path)


def root():
    p = core.data_dir() / "investigations"
    p.mkdir(parents=True, exist_ok=True)
    return p


def new(question: str, mode: str, budget: dict, share_local: bool = False) -> str:
    iid = time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(question.encode()).hexdigest()[:4]
    d = root() / iid
    d.mkdir()
    meta = {"id": iid, "question": question, "mode": mode, "cwd": os.getcwd(), "created": time.time(),
            "budget": budget, "spent": {"external_calls": 0, "usd": 0.0, "seconds": 0.0},
            "status": "open", "privacy": {"share_local": share_local}, "rating": None}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    cur = core.state("current", {}) or {}
    cur[os.getcwd()] = iid
    core.set_state("current", cur)
    return iid


def resolve(iid: str | None) -> str:
    if iid:
        if ID_RE.match(iid) and (root() / iid).is_dir():
            return iid
        if not re.fullmatch(r"[0-9a-f\-]{2,24}", iid):
            raise SystemExit("invalid investigation id")
        hits = sorted(p.name for p in root().iterdir() if ID_RE.match(p.name) and (p.name.startswith(iid) or p.name.endswith(iid)))
        if hits:
            return hits[-1]
        raise SystemExit(f"investigation not found: {iid}")
    cur = (core.state("current", {}) or {}).get(os.getcwd())
    if cur and (root() / cur).is_dir():
        return cur
    raise SystemExit("no current investigation here; use: hunch inv new \"<question>\"")


def meta(iid):
    return json.loads((root() / iid / "meta.json").read_text())


def save_meta(iid, m):
    with lock(iid):
        _atomic_write(root() / iid / "meta.json", json.dumps(m, ensure_ascii=False, indent=1))


def spend(iid: str, calls: int = 1, usd: float = 0.0, seconds: float = 0.0) -> dict:
    with lock(iid):
        m = meta(iid)
        m["spent"]["external_calls"] += calls
        m["spent"]["usd"] = round(m["spent"]["usd"] + float(usd or 0), 4)
        m["spent"]["seconds"] = round(m["spent"]["seconds"] + float(seconds or 0), 1)
        save_meta(iid, m)
        return m["spent"]


def claims(iid):
    return core.jsonl_read(root() / iid / "claims.jsonl")


def _rewrite_claims(iid, rows):
    with lock(iid):
        p = root() / iid / "claims.jsonl"
        _atomic_write(p, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def _tokens(s: str) -> set:
    return {w for w in re.findall(r"[a-z0-9à-ÿ]{3,}", (s or "").lower())}


def _canon(url: str) -> str:
    try:
        u = urllib.parse.urlparse(url or "")
        q = "&".join(p for p in u.query.split("&") if p and not p.startswith("utm_"))
        return f"{u.netloc.lower().removeprefix('www.')}{u.path.rstrip('/')}" + (f"?{q}" if q else "")
    except ValueError:
        return url or ""


def domain(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url or "").hostname or "").removeprefix("www.")
    except ValueError:
        return ""


ENTITY = re.compile(r"\b\d{1,6}[./]\d{2,4}(?:[./]\d{2,4})?\b|\b[A-Z][A-Za-zÀ-ÿ]+(?:[ -][A-Z][A-Za-zÀ-ÿ]+)*\b|\b[A-Z]{2,}\b")


def entities(s: str) -> set:
    return {e.lower() for e in ENTITY.findall(s or "") if len(e) > 2}


def is_duplicate(c: dict, existing: list) -> str | None:
    t = _tokens(c.get("text"))
    cu = _canon(c.get("source_url", ""))
    for e in existing:
        et = _tokens(e.get("text"))
        sim = len(t & et) / max(len(t | et), 1)
        if sim >= 0.6 or (cu and cu == _canon(e.get("source_url", "")) and sim >= 0.35):
            return e["id"]
    return None


def corroborates(c: dict, existing: list) -> list:
    """Different wording, same specific subject from an independent source (different domain):
    shares >= 2 specific entities (norm numbers, names, acronyms) and some vocabulary. Never 'two models said it'."""
    cd = domain(c.get("source_url", ""))
    ce = entities(c.get("text"))
    if not cd or len(ce) < 2:
        return []
    out = []
    for e in existing:
        ed = domain(e.get("source_url", ""))
        if not ed or ed == cd:
            continue
        shared = ce & entities(e.get("text"))
        sim = len(_tokens(c.get("text")) & _tokens(e.get("text"))) / max(len(_tokens(c.get("text")) | _tokens(e.get("text"))), 1)
        if len(shared) >= 2 and sim >= 0.12:
            out.append(e["id"])
    return out


def add_claims(iid: str, new_claims: list, provider: str, operation: str, rnd: int) -> dict:
    with lock(iid):
        rows = claims(iid)
        added, dups = [], 0
        for c in new_claims:
            if not isinstance(c, dict) or not str(c.get("text", "")).strip():
                continue
            own = provider == "claude-session"
            c = {k: c.get(k) for k in ("text", "source_url", "quote", "kind", "confidence", "decisive", "date") if c.get(k) is not None}
            if not own and c.pop("decisive", None):
                c["suggested_decisive"] = True   # only Claude or the user decide what is decisive
            c["text"] = str(c["text"])[:1200]
            dup = is_duplicate(c, rows)
            if dup:
                dups += 1
                for r in rows:  # record independent support / provenance on the existing claim
                    if r["id"] == dup:
                        r.setdefault("also_from", [])
                        if provider not in r["also_from"] and provider != r.get("provider"):
                            r["also_from"].append(provider)
                continue
            c.update(provider=provider)
            cor = corroborates(c, rows)
            c.update(id=f"c{len(rows) + 1}", status="unverified", operation=operation, round=rnd,
                     dissent=[], ts=round(time.time(), 1))
            if cor:
                c["corroborates"] = cor
                for r in rows:
                    if r["id"] in cor:
                        r.setdefault("also_from", [])
                        if provider not in r["also_from"] and provider != r.get("provider"):
                            r["also_from"].append(provider)
            rows.append(c)
            added.append(c)
        _rewrite_claims(iid, rows)
        return {"added": added, "dups": dups}


def mark(iid: str, cid: str, status: str = None, decisive: bool = None, dissent: str = None, note: str = None):
    with lock(iid):
        rows = claims(iid)
        for r in rows:
            if r["id"] == cid:
                if status:
                    if status not in STATUSES:
                        raise SystemExit(f"status must be one of {STATUSES}")
                    if status == "supported" and not str(r.get("source_url") or "").strip():
                        raise SystemExit("'supported' means a source states the claim: add the source first "
                                         "(hunch claim add ... --url URL --quote TEXT) or mark it 'accepted'")
                    r["status"] = status
                if decisive is not None:
                    r["decisive"] = decisive
                if dissent:
                    r.setdefault("dissent", []).append(dissent[:500])
                if note:
                    r["note"] = note[:500]
                _rewrite_claims(iid, rows)
                return r
    raise SystemExit(f"claim not found: {cid}")


def use(iid: str, cids: list[str]) -> list[dict]:
    rows = claims(iid)
    by_id = {r["id"]: r for r in rows}
    missing = [cid for cid in cids if cid not in by_id]
    if missing:
        raise SystemExit(f"claim not found: {', '.join(missing)}")
    used = []
    for cid in cids:
        by_id[cid]["used"] = True
        used.append(by_id[cid])
    _rewrite_claims(iid, rows)
    return used


def next_round(iid):
    return max([r.get("round", 0) for r in rounds(iid)] + [0]) + 1


def rounds(iid):
    return core.jsonl_read(root() / iid / "rounds.jsonl")


def add_round(iid, rec):
    with lock(iid):
        core.jsonl_append(root() / iid / "rounds.jsonl", rec)


def save_raw(iid, name, text):
    name = re.sub(r"[^A-Za-z0-9_.\-]", "_", name).lstrip(".")[:120] or "raw.txt"
    p = root() / iid / "raw"
    p.mkdir(exist_ok=True)
    (p / name).write_text(text or "")

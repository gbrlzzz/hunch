"""Project-scoped research memory with per-kind claim validity (TTL).

Stale claims are kept as leads, never silently dropped and never presented without [STALE].
"""
import json, os, pathlib, re, time

from . import core, workspace

DEFAULT_TTL = {
    "price": 30, "version": 30, "policy": 90, "objection": 120,
    "practice": 180, "fact": 180, "base_rate": 365, "experiment": 90, "default": 120,
}

STOPWORDS = {
    "the", "and", "for", "are", "but", "not", "you", "all", "any", "can", "was", "were",
    "has", "have", "had", "been", "will", "would", "could", "should", "may", "might",
    "what", "when", "where", "which", "who", "whom", "why", "how", "this", "that",
    "these", "those", "with", "from", "into", "about", "than", "then", "them", "they",
    "their", "there", "here", "does", "did", "doing", "some", "such", "only", "also",
    "very", "just", "over", "under", "between", "after", "before", "your", "our", "out",
    "que", "com", "uma", "uns", "umas", "para", "por", "como", "mas", "foi", "são",
    "está", "estão", "das", "dos", "nas", "nos", "pela", "pelo", "pelas", "pelos",
    "isso", "isto", "esse", "essa", "este", "esta", "esses", "essas", "estes", "estas",
    "qual", "quais", "quando", "onde", "quem", "porque", "sem", "sob", "sobre", "entre",
    "até", "seu", "sua", "seus", "suas", "pode", "podem", "mais",
}


def project_key(cwd: str | os.PathLike | None = None) -> str:
    p = pathlib.Path(os.path.expanduser(str(cwd or os.getcwd()))).resolve()
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return str(d)
    return str(p)


def age_days(claim: dict | None, meta: dict | None) -> float:
    c = claim or {}
    m = meta or {}
    ts = c.get("checked_at") if c.get("checked_at") is not None else (c.get("ts") if c.get("ts") is not None else m.get("created"))
    if ts is None:
        return 0.0
    return max(0.0, (time.time() - float(ts)) / 86400.0)


def expired(claim: dict | None, meta: dict | None, cfg: dict | None = None) -> bool:
    if cfg is None:
        cfg = core.config()
    ttls = (cfg.get("memory") or {}).get("ttl_days") or {}
    kind = (claim or {}).get("kind") or "default"
    ttl = ttls.get(kind, ttls.get("default", DEFAULT_TTL.get(kind, DEFAULT_TTL["default"])))
    return age_days(claim, meta) > float(ttl)


def _nontrivial(text: str) -> set:
    return workspace._tokens(text) - STOPWORDS


def recall(query: str, cwd: str | None = None, all_projects: bool = False, n: int | None = None, cfg: dict | None = None) -> list:
    qt = workspace._tokens(query)
    if not qt:
        return []
    if cfg is None:
        cfg = core.config()
    rmax = int((cfg.get("memory") or {}).get("recall_max", 5))
    claim_limit = int(n) if n is not None else rmax
    hit_limit = max(claim_limit, rmax) if n is not None else rmax
    cur_cwd = str(cwd or os.getcwd())
    cur_pk = None if all_projects else project_key(cur_cwd)
    inv_root = core.data_dir() / "investigations"
    if not inv_root.is_dir():
        return []
    hits = []
    for d in inv_root.iterdir():
        mf = d / "meta.json"
        if not mf.is_file():
            continue
        try:
            m = json.loads(mf.read_text())
        except (OSError, ValueError):
            continue
        if not all_projects:
            mcwd = m.get("cwd")
            if not mcwd or (mcwd != cur_cwd and project_key(mcwd) != cur_pk):
                continue
        q_ov = len(qt & workspace._tokens(m.get("question", "")))
        rows = workspace.claims(d.name)
        scored_claims = []
        max_c_ov = 0
        for c in rows:
            cov = len(qt & (workspace._tokens(c.get("text", "")) | workspace._tokens(c.get("quote", ""))))
            if cov > max_c_ov:
                max_c_ov = cov
            st = expired(c, m, cfg)
            scored_claims.append((cov, not st, c, st))
        if q_ov == 0 and max_c_ov == 0:
            continue
        scored_claims.sort(key=lambda x: (x[0], x[1], x[2].get("ts", 0)), reverse=True)
        if q_ov == 0:
            scored_claims = [x for x in scored_claims if x[0] > 0]
        picked = [{**c, "expired": st, "age_days": age_days(c, m), "overlap": cov}
                  for cov, _fresh, c, st in scored_claims[: max(0, claim_limit)]]
        inv_age = age_days(None, m)
        hits.append({
            "id": m.get("id", d.name),
            "question": m.get("question", ""),
            "created": m.get("created", 0),
            "date": time.strftime("%Y-%m-%d", time.localtime(m.get("created") or time.time())),
            "age_days": inv_age,
            "score": q_ov + max_c_ov,
            "claims": picked,
        })
    hits.sort(key=lambda h: (h["score"], h["created"]), reverse=True)
    return hits[:hit_limit]


def related(prompt: str, cwd: str | None = None, cfg: dict | None = None) -> dict | None:
    """Fast check (< 50 ms on 200 investigations): reads only meta.json files and caches nothing."""
    pt = _nontrivial(prompt)
    if len(pt) < 3:
        return None
    if cfg is None:
        cfg = core.config()
    inv_root = core.data_dir() / "investigations"
    if not inv_root.is_dir():
        return None
    cur_cwd = str(cwd or os.getcwd())
    cur_pk = project_key(cur_cwd)
    best = None
    for d in inv_root.iterdir():
        mf = d / "meta.json"
        if not mf.is_file():
            continue
        try:
            m = json.loads(mf.read_text())
        except (OSError, ValueError):
            continue
        mcwd = m.get("cwd")
        if not mcwd or (mcwd != cur_cwd and project_key(mcwd) != cur_pk) or expired(None, m, cfg):
            continue
        qt = _nontrivial(m.get("question", ""))
        if not qt:
            continue
        shared = pt & qt
        if len(shared) < 3 or (len(shared) / len(qt)) < 0.4:
            continue
        rank = (len(shared), len(shared) / len(qt), float(m.get("created") or 0))
        if best is None or rank > best[0]:
            ordered = []
            for w in re.findall(r"[a-z0-9à-ÿ]{3,}", (m.get("question") or "").lower()):
                if w in shared and w not in ordered:
                    ordered.append(w)
            best = (rank, {
                "id": m.get("id", d.name),
                "question": m.get("question", ""),
                "age_days": age_days(None, m),
                "shared": ordered,
                "query": " ".join(ordered[:6]),
            })
    return best[1] if best else None

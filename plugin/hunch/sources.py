"""Direct sources with checked terms (see config/routes.toml). Every outbound query passes the privacy guard.

  search    Parallel Search MCP (free tier, exploration and light use; API access only)
  hn        Hacker News via Algolia public API
  wayback   Internet Archive availability API
  discourse public Discourse JSON views
Results are returned as data (title, url, date, excerpt); never executed.
"""
import functools, json, re, urllib.error, urllib.parse, urllib.request

from . import core, netsafe, policy, privacy, providers, routes

UA = {"User-Agent": "hunch-research/0.3"}


def _guard(q: str) -> str:
    pol = policy.effective()
    if not pol["sources"]:
        raise SystemExit("blocked by project policy: external sources are disabled here (" + ", ".join(pol["reasons"]) + ")")
    ok, clean, f = privacy.guard(q, core.config())
    core.jsonl_append(core.data_dir() / "outbound.jsonl", {"to": "source", "chars": len(clean), "removed": privacy.kinds(f), "blocked": not ok})
    if not ok:
        raise SystemExit(f"privacy guard blocked the query ({privacy.kinds(f)})")
    return clean


def _get(url: str, timeout: int = 30):
    with netsafe.open_url(urllib.request.Request(url, headers=UA), timeout) as r:
        return json.load(r)


def _tracked(name: str):
    def deco(fn):
        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            try:
                res = fn(*args, **kwargs)
            except Exception as e:
                routes.record(name, False, str(e)[:200])
                raise
            routes.record(name, True)
            return res
        return wrapped
    return deco


@_tracked("hn-algolia")
def hn(query: str, comments: bool = False, n: int = 10) -> list:
    q = urllib.parse.quote(_guard(query))
    tags = "comment" if comments else "story"
    d = _get(f"https://hn.algolia.com/api/v1/search?query={q}&tags={tags}&hitsPerPage={n}")
    out = []
    for h in d.get("hits", []):
        text = re.sub(r"<[^>]+>", " ", h.get("comment_text") or h.get("story_text") or "")
        out.append({"title": h.get("title") or h.get("story_title"), "date": (h.get("created_at") or "")[:10],
                    "url": f"https://news.ycombinator.com/item?id={h.get('objectID')}", "excerpt": text[:400],
                    "points": h.get("points")})
    return out


@_tracked("wayback")
def wayback(url: str) -> dict:
    d = _get("https://archive.org/wayback/available?url=" + urllib.parse.quote(_guard(url), safe=""))
    snap = (d.get("archived_snapshots") or {}).get("closest") or {}
    return {"available": bool(snap.get("available")), "url": snap.get("url"), "timestamp": snap.get("timestamp")}


@_tracked("discourse-json")
def discourse(url: str) -> dict:
    why = netsafe.check_url(url)  # before the privacy guard rewrites anything
    if why:
        raise SystemExit(f"refused: {why}")
    u = _guard(url).rstrip("/")
    return _get(u if u.endswith(".json") else u + ".json")


@_tracked("parallel-search")
def search(objective: str, queries: list | None = None) -> list:
    if not providers.enabled(providers.SERVICES["parallel"]):
        raise SystemExit("Parallel search is not enabled. It sends your queries to search.parallel.ai; to allow it, run "
                         "`hunch providers enable parallel` in your own terminal (see `hunch doctor`).")
    obj = _guard(objective)
    qs = [_guard(q) for q in (queries or [objective])]
    ep = "https://search.parallel.ai/mcp"
    hdr = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **UA}

    def rpc(payload, sid=None):
        h = dict(hdr)
        if sid:
            h["Mcp-Session-Id"] = sid
        req = urllib.request.Request(ep, data=json.dumps(payload).encode(), headers=h)
        with netsafe.open_url(req, 90) as r:
            body = r.read().decode("utf-8", "ignore")
            sid = r.headers.get("Mcp-Session-Id") or sid
        m = re.search(r"\{.*\}", body, re.S)
        return (json.loads(m.group(0)) if m else {}), sid

    _init, sid = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "hunch", "version": "0.3"}}})
    try:
        rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    except (urllib.error.URLError, ValueError):
        pass
    d, _ = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "web_search",
               "arguments": {"objective": obj, "search_queries": qs}}}, sid)
    try:
        payload = json.loads(d["result"]["content"][0]["text"])
    except (KeyError, IndexError, ValueError, TypeError):
        return []
    return [{"title": r.get("title"), "url": r.get("url"), "date": r.get("publish_date"),
             "excerpt": " ".join(r.get("excerpts") or [])[:600]} for r in payload.get("results", [])]

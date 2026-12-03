"""Route health tracking, user-approved routes, and route proposals.

Security rule: Hunch never writes plugin/config/routes.toml or ${data}/routes.toml.
Proposals are appended only to ${data}/routes_proposed.jsonl as inert data until the user reviews
terms and manually adds a route to ${data}/routes.toml.
"""
import json, re, time, tomllib

from . import core

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


def health() -> dict:
    try:
        data = json.loads((core.data_dir() / "routes_health.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record(name: str, ok: bool, detail: str = "") -> None:
    try:
        p = core.data_dir() / "routes_health.json"
        st = health()
        cur = st.get(name)
        if not isinstance(cur, dict):
            cur = {"ok": 0, "fail": 0, "last_ok": None, "last_fail": None, "last_detail": ""}
        cur.setdefault("ok", 0)
        cur.setdefault("fail", 0)
        cur.setdefault("last_ok", None)
        cur.setdefault("last_fail", None)
        now = round(time.time(), 3)
        if ok:
            cur["ok"] = int(cur["ok"]) + 1
            cur["last_ok"] = now
        else:
            cur["fail"] = int(cur["fail"]) + 1
            cur["last_fail"] = now
        cur["last_detail"] = str(detail or "")[:200]
        st[name] = cur
        p.write_text(json.dumps(st))
    except (OSError, ValueError):
        pass


def propose(name: str, domains: list[str], how: str, url: str, terms_url: str = "", note: str = "") -> dict:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise SystemExit("invalid route name")
    rec = {
        "name": name,
        "domains": [str(d)[:100] for d in (domains or [])[:5]],
        "how": str(how or "")[:400],
        "url": str(url or "")[:300],
        "terms_url": str(terms_url or "")[:300],
        "note": str(note or "")[:300],
        "status": "proposed",
        "ts": round(time.time(), 3),
    }
    core.jsonl_append(core.data_dir() / "routes_proposed.jsonl", rec)
    return rec


def proposed() -> list:
    return core.jsonl_read(core.data_dir() / "routes_proposed.jsonl")


def all_routes() -> list:
    out = [{**r, "origin": "shipped"} for r in core.routes() if isinstance(r, dict)]
    p = core.data_dir() / "routes.toml"
    try:
        data = tomllib.loads(p.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        data = {}
    user_routes = data.get("route", [])
    if isinstance(user_routes, list):
        out.extend({**r, "origin": "user"} for r in user_routes if isinstance(r, dict))
    return out

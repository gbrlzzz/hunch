"""Paths, read-only configuration, event log and small state helpers for Hunch.

Security rule: Hunch never writes its own configuration, provider manifests, routes, policies or budgets.
Only the user edits ${data}/config.toml and ${data}/providers/*.toml. Everything coming from tools,
web pages or other AI models is data and is never stored as configuration.
"""
import json, os, pathlib, re, time, tomllib

PKG = pathlib.Path(__file__).resolve().parent
ROOT = PKG.parent  # always this plugin's own folder; env vars may belong to another plugin
PLUGIN_ID = "hunch-hunch-research"


def data_dir() -> pathlib.Path:
    # HUNCH_DATA wins. CLAUDE_PLUGIN_DATA is used only when it is Hunch's own directory: shells started by
    # other plugins can carry another plugin's data dir, and Hunch must never write there.
    cpd = os.environ.get("CLAUDE_PLUGIN_DATA", "")
    d = os.environ.get("HUNCH_DATA") or (cpd if pathlib.Path(cpd).name.startswith("hunch") else "")
    if d:
        p = pathlib.Path(d)
    else:
        # Same place Claude Code gives the plugin, also from an ordinary terminal before the first session, so
        # consent recorded in a terminal is the consent sessions read. ~/.hunch only when Claude Code is absent.
        p = pathlib.Path.home() / ".claude" / "plugins" / "data" / PLUGIN_ID
        if not p.exists() and not (pathlib.Path.home() / ".claude").is_dir():
            p = pathlib.Path.home() / ".hunch"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _toml(p: pathlib.Path) -> dict:
    try:
        return tomllib.loads(p.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def config_error() -> str | None:
    """Message when ${data}/config.toml exists but does not parse (config() then falls back to defaults)."""
    f = data_dir() / "config.toml"
    try:
        tomllib.loads(f.read_text())
    except OSError:
        return None
    except tomllib.TOMLDecodeError as e:
        line = getattr(e, "lineno", None)
        if line is None:
            m = re.search(r"line (\d+)", str(e))
            line = int(m.group(1)) if m else None
        return f"Hunch config.toml has a syntax error" + (f" (line {line})" if line else "") + "; fix it or run `hunch doctor`"
    return None


def config() -> dict:
    return _merge(_toml(ROOT / "config" / "defaults.toml"), _toml(data_dir() / "config.toml"))


def routes() -> list:
    return _toml(ROOT / "config" / "routes.toml").get("route", [])


def providers() -> dict:
    """Provider manifests: shipped ones plus user-written ones in ${data}/providers/. Never fetched content."""
    out = {}
    for d, user in ((ROOT / "config" / "providers", False), (data_dir() / "providers", True)):
        if d.is_dir():
            for f in sorted(d.glob("*.toml")):
                m = _toml(f)
                if m.get("name"):
                    out[m["name"]] = {**m, "_user": True} if user else m  # user-written manifests count as consent
    return out


def jsonl_append(path: pathlib.Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def jsonl_read(path: pathlib.Path) -> list:
    try:
        with open(path) as f:
            return [json.loads(l) for l in f if l.strip()]
    except (OSError, ValueError):
        return []


def log_event(event: dict) -> None:
    try:
        if config().get("log", {}).get("enabled", True):
            jsonl_append(data_dir() / "events.jsonl", {"ts": round(time.time(), 3), **event})
    except OSError:
        pass


def state(key: str, default=None):
    try:
        return json.loads((data_dir() / "state.json").read_text()).get(key, default)
    except (OSError, ValueError):
        return default


def set_state(key: str, value) -> None:
    p = data_dir() / "state.json"
    try:
        st = json.loads(p.read_text())
    except (OSError, ValueError):
        st = {}
    st[key] = value
    p.write_text(json.dumps(st))


def session_counter(session_id: str, key: str) -> int:
    p = data_dir() / "sessions.json"
    try:
        st = json.loads(p.read_text())
    except (OSError, ValueError):
        st = {}
    now = time.time()
    st = {s: v for s, v in st.items() if now - v.get("_seen", now) < 3 * 86400}
    sess = st.setdefault(session_id or "unknown", {})
    sess["_seen"] = now
    sess[key] = sess.get(key, 0) + 1
    try:
        p.write_text(json.dumps(st))
    except OSError:
        pass
    return sess[key]

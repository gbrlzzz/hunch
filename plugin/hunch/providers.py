"""Provider drivers: other intelligences Hunch can ask. Each call is isolated (see isolate.py), guarded for
privacy before sending (see privacy.py) and returns plain text that callers parse as data.

Drivers: agy (Antigravity / Gemini with Google search), gemini_api (Gemini API, text only), claude
(a clean-context Claude Code run with web tools), codex (OpenAI Codex CLI, read-only), command (any CLI
that reads the prompt on stdin; for user-added providers).
"""
import datetime, json, os, pathlib, re, shutil, time, tomllib, urllib.error, urllib.request

from . import core, isolate

QUOTA_DEFAULT = ["quota", "usage limit", "resource_exhausted", "rate limit", "429"]


def degraded_until(name: str) -> float:
    return float((core.state("degraded", {}) or {}).get(name, 0))


def _degrade(name: str, until: float, reason: str) -> None:
    d = core.state("degraded", {}) or {}
    d[name] = until
    core.set_state("degraded", d)
    core.log_event({"event": "provider_degraded", "provider": name, "until": until, "reason": reason[:200]})


def _reset_time(text: str) -> float:
    now = time.time()
    m = re.search(r"Resets in (\d+)h(?:(\d+)m)?", text)
    if m:
        return now + int(m.group(1)) * 3600 + int(m.group(2) or 0) * 60
    m = re.search(r"try again at (\w+ \d+)(?:st|nd|rd|th)?, (\d{4}) (\d+:\d+ [AP]M)", text)
    if m:
        try:
            return datetime.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y %I:%M %p").timestamp()
        except ValueError:
            pass
    return now + 6 * 3600


def _installed(manifest: dict) -> tuple:
    drv = manifest.get("driver")
    if drv in ("agy", "claude", "codex"):
        return (shutil.which(drv) is not None, "not installed")
    if drv == "gemini_api":
        return (bool(_gemini_key(manifest)), "no GEMINI_API_KEY")
    if drv == "command":
        return (bool(manifest.get("argv")) and shutil.which(manifest["argv"][0]) is not None, "command missing")
    return False, "unknown driver"


# External services that are not AI models but still receive your queries; opt-in like providers.
SERVICES = {
    "parallel": {"name": "parallel", "cost": "free tier", "data_notice":
                 "`hunch source search` sends your search objective and queries (after the privacy guard) to Parallel's "
                 "anonymous Search MCP (search.parallel.ai), free tier for light use. Terms: https://parallel.ai/customer-terms"},
}


def known(name: str) -> dict | None:
    return core.providers().get(name) or SERVICES.get(name)


def consent_path() -> pathlib.Path:
    return core.data_dir() / "consent.toml"


def consent_records() -> dict:
    try:
        return tomllib.loads(consent_path().read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def enabled(manifest: dict) -> bool:
    """Opt-in per provider. Any explicit `enabled = false` (user config or consent.toml) wins; otherwise enabled by
    user config `[providers.<name>] enabled = true`, a consent.toml record, or by being a user-written manifest."""
    name = manifest["name"]
    cfg = (core.config().get("providers", {}) or {}).get(name, {}) or {}
    rec = consent_records().get(name, {})
    rec = rec if isinstance(rec, dict) else {}
    if cfg.get("enabled") is False or rec.get("enabled") is False:
        return False
    return cfg.get("enabled") is True or rec.get("enabled") is True or bool(manifest.get("_user"))


def set_consent(name: str, value: bool) -> None:
    """Hunch's own consent store (separate from config.toml, which Hunch never writes). Atomic write."""
    recs = {k: v for k, v in consent_records().items() if isinstance(v, dict)}
    recs[name] = {"enabled": value, "at": datetime.date.today().isoformat(),
                  "by": "hunch providers enable" if value else "hunch providers disable"}
    lines = []
    for k, v in sorted(recs.items()):
        lines += [f"[{json.dumps(k)}]", f"enabled = {'true' if v.get('enabled') else 'false'}",
                  f"at = {json.dumps(str(v.get('at', '')))}", f"by = {json.dumps(str(v.get('by', '')))}", ""]
    p = consent_path()
    tmp = p.with_name(p.name + f".tmp{os.getpid()}")
    tmp.write_text("\n".join(lines))
    os.replace(tmp, p)


def available(manifest: dict) -> tuple:
    name = manifest["name"]
    if time.time() < degraded_until(name):
        return False, "degraded"
    ok, why = _installed(manifest)
    if not ok:
        return False, why
    if not enabled(manifest):
        return False, "not enabled — run `hunch providers enable " + name + "` in your own terminal"
    return True, why


def status(manifest: dict) -> dict:
    name = manifest["name"]
    inst, why = _installed(manifest)
    en = enabled(manifest)
    deg = time.time() < degraded_until(name)
    reason = "degraded (quota or failure)" if deg else (why if not inst else ("not enabled" if not en else "ok"))
    return {"installed": inst, "enabled": en, "degraded": deg, "reason": reason}


def any_usable() -> bool:
    """Cheap: consent + installed check, no subprocess."""
    try:
        return any(available(m)[0] for m in core.providers().values())
    except Exception:
        return False


def _gemini_key(manifest: dict) -> str:
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    kf = (core.config().get("providers", {}).get(manifest["name"], {}) or {}).get("key_file") or manifest.get("key_file")
    if not k and kf:
        p = pathlib.Path(os.path.expanduser(kf))
        if p.exists():
            m = re.search(r"^GEMINI_API_KEY=(.*)$", p.read_text(), re.M)
            k = (m.group(1) if m else "").strip().strip('"').strip("'")
    return k


def _gemini(manifest: dict, prompt: str, timeout: int) -> dict:
    key = _gemini_key(manifest)
    last = ""
    for model in manifest.get("models", ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-2.5-flash"]):
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                     data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            text = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
            return {"ok": True, "text": text, "model": model, "usd": 0.0, "tokens": d.get("usageMetadata", {}).get("totalTokenCount")}
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} on {model}"
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
            last = f"{type(e).__name__} on {model}"
    return {"ok": False, "error": last}


def call(manifest: dict, prompt: str, timeout: int | None = None) -> dict:
    """Send an already privacy-guarded prompt. Returns {ok, text, usd, seconds, error?}."""
    name, drv = manifest["name"], manifest.get("driver")
    m_timeout = int(manifest.get("timeout", 420))
    timeout = min(m_timeout, int(timeout)) if timeout is not None else m_timeout
    t0 = time.time()
    if drv == "gemini_api":
        res = _gemini(manifest, prompt, min(timeout, 240))
    else:
        if drv == "agy":
            argv = ["agy", "-p", "Execute now, without asking for approval. Do not run shell commands or edit files; "
                    "you may search the web. " + prompt, "--sandbox", "--print-timeout", f"{timeout}s", "--output-format", "json"]
        elif drv == "claude":
            argv = ["claude", "-p", prompt, "--model", manifest.get("model", "sonnet"), "--setting-sources", "project",
                    "--strict-mcp-config", "--allowedTools", "WebSearch", "WebFetch", "--max-turns",
                    str(manifest.get("max_turns", 10)), "--output-format", "json"]
        elif drv == "codex":
            argv = ["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "-c",
                    f"model_reasoning_effort={manifest.get('effort', 'low')}", prompt]
        elif drv == "command":
            argv = [a.replace("{prompt}", prompt) for a in manifest["argv"]]
        else:
            return {"ok": False, "error": f"unknown driver {drv}"}
        r = isolate.run(argv, "" if drv != "command" or "{prompt}" in " ".join(manifest["argv"]) else prompt,
                        timeout=timeout + 30, env_keep=tuple(manifest.get("env_keep", [])))
        res = {"ok": r["code"] == 0 and bool(r["stdout"].strip()), "text": r["stdout"], "usd": 0.0,
               "error": (r["stderr"] or "")[-600:]}
        if drv == "agy" and res["ok"]:
            try:
                res["text"] = json.loads(r["stdout"]).get("response", "")
            except ValueError:
                pass
        if drv == "claude" and r["stdout"]:
            try:
                d = json.loads(r["stdout"])
                res.update(text=d.get("result", ""), usd=float(d.get("total_cost_usd") or 0), ok=not d.get("is_error"))
            except ValueError:
                pass
    res["seconds"] = round(time.time() - t0, 1)
    if not res.get("ok"):
        blob = (res.get("error") or "") + " " + (res.get("text") or "")[:2000]
        signals = [s.lower() for s in manifest.get("quota_signals", QUOTA_DEFAULT)]
        if any(s in blob.lower() for s in signals):
            _degrade(name, _reset_time(blob), "quota: " + blob[:120])
        else:
            _degrade(name, time.time() + 1800, "failure: " + blob[:120])
    return res

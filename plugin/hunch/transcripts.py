"""Local Claude Code transcripts search (`hunch source transcripts`).

Strictly local: transcript data is private and is NEVER sent to external AI providers,
search engines or any network function.
"""
import json, os, pathlib, re, time

from . import memory, workspace

_SKIP_PREFIXES = ("<system-reminder>", "<task-notification>", "[SYSTEM NOTIFICATION")


def root() -> pathlib.Path:
    if os.environ.get("HUNCH_TRANSCRIPTS_DIR"):
        return pathlib.Path(os.path.expanduser(os.environ["HUNCH_TRANSCRIPTS_DIR"]))
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        return pathlib.Path(os.path.expanduser(os.environ["CLAUDE_CONFIG_DIR"])) / "projects"
    return pathlib.Path.home() / ".claude" / "projects"


def project_folder(cwd: str | None = None) -> str:
    raw = os.path.expanduser(str(cwd or os.getcwd())).rstrip("/") or "/"
    return raw.replace("/", "-")


def _target_folders(r: pathlib.Path, cwd: str | None, all_projects: bool) -> list[pathlib.Path]:
    if all_projects:
        return [d for d in sorted(r.iterdir()) if d.is_dir()]
    raw = os.path.expanduser(str(cwd or os.getcwd())).rstrip("/") or "/"
    res = str(pathlib.Path(raw).resolve()).rstrip("/") or "/"
    names = {raw.replace("/", "-"), res.replace("/", "-")}
    if res.startswith("/private/") and pathlib.Path(res.removeprefix("/private")).exists():
        names.add(res.removeprefix("/private").replace("/", "-"))
    found = [r / n for n in sorted(names) if (r / n).is_dir()]
    if found:
        return found
    pk = memory.project_key(raw)
    pk_names = {pk.replace("/", "-")}
    if pk.startswith("/private/") and pathlib.Path(pk.removeprefix("/private")).exists():
        pk_names.add(pk.removeprefix("/private").replace("/", "-"))
    return [r / n for n in sorted(pk_names) if (r / n).is_dir()]


def _extract_text(rec: dict) -> str:
    msg = rec.get("message")
    content = msg.get("content") if isinstance(msg, dict) else rec.get("content")
    if isinstance(content, str):
        s = content.lstrip()
        return "" if s.startswith(_SKIP_PREFIXES) else content
    if isinstance(content, list):
        parts = []
        for b in content:
            if not isinstance(b, dict) or b.get("type") != "text":
                continue
            txt = str(b.get("text") or "")
            if txt.lstrip().startswith(_SKIP_PREFIXES):
                continue
            if txt.strip():
                parts.append(txt)
        joined = "\n".join(parts)
        return "" if joined.lstrip().startswith(_SKIP_PREFIXES) else joined
    return ""


def _snippet(text: str, shared: set, max_len: int = 300) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    if len(clean) <= max_len:
        return clean
    hits = [(m.start(), m.group(0).lower()) for m in re.finditer(r"[a-zA-Z0-9À-ÿ]{3,}", clean) if m.group(0).lower() in shared]
    pos = hits[0][0] if hits else 0
    if len(hits) > 1:
        pos = max(hits, key=lambda h: len({w for p, w in hits if abs(p - h[0]) <= 120}))[0]
    budget = max_len - 6
    start = max(0, min(pos - budget // 3, len(clean) - budget))
    end = min(len(clean), start + budget)
    pre = "..." if start > 0 else ""
    suf = "..." if end < len(clean) else ""
    return (pre + clean[start:end].strip() + suf)[:max_len]


def search(query: str, cwd: str | None = None, all_projects: bool = False, days: int = 90, n: int = 10) -> list:
    qt = workspace._tokens(query)
    if not qt:
        return []
    r = root()
    if not r.is_dir():
        return []
    now = time.time()
    cur_session = os.environ.get("CLAUDE_SESSION_ID", "").strip()
    matches = []
    for folder in _target_folders(r, cwd, all_projects):
        for f in sorted(folder.glob("*.jsonl")):
            if cur_session and f.stem == cur_session:
                continue
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            if days is not None and (now - mtime) > float(days) * 86400.0:
                continue
            try:
                fh = open(f, encoding="utf-8", errors="replace")
            except OSError:
                continue
            with fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(rec, dict) or rec.get("type") not in ("user", "assistant"):
                        continue
                    sid = str(rec.get("sessionId") or f.stem)
                    if cur_session and sid == cur_session:
                        continue
                    text = _extract_text(rec)
                    if not text:
                        continue
                    shared = qt & workspace._tokens(text)
                    if not shared:
                        continue
                    ts = rec.get("timestamp")
                    if isinstance(ts, (int, float)):
                        date = time.strftime("%Y-%m-%d", time.localtime(ts))
                    elif isinstance(ts, str) and len(ts) >= 10:
                        date = ts[:10]
                    else:
                        date = time.strftime("%Y-%m-%d", time.localtime(mtime))
                    matches.append((len(shared), date, mtime, {
                        "date": date,
                        "project": folder.name,
                        "session_id": sid,
                        "role": rec["type"],
                        "snippet": _snippet(text, shared, 300),
                    }))
    matches.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    return [m[3] for m in matches[: max(0, int(n))]]

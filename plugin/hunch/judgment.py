"""Judgment reflex (Stop hook): catch unresearched recommendations with real consequences.

Zero LLM, zero network, pure regex + local transcript tail inspection.
"""
import json, pathlib, re

_F = re.IGNORECASE

RECOMMEND = re.compile(
    r"(\b(?:i['\u2019]?d|i would|i strongly|we)?\s*recommend\b|\b(?:my|our) recommendation\b|"
    r"\bi['\u2019]?d go with\b|\bgo with\b|\byou should\b|\bthe best (?:option|choice) is\b|"
    r"\brecomendo\b|\bminha recomenda[cç][aã]o\b|\brecomendaria\b|\beu iria de\b|"
    r"\bvale (?:mais )?a pena\b|\ba melhor op[cç][aã]o [eé]\b|\bescolha\b)",
    _F,
)

# Consequence words are deliberately narrow: coding vocabulary ("health check", "API contract", "$1",
# "production build") must not turn ordinary code advice into a "decision".
CONSEQUENCES = [
    ("money", re.compile(
        r"(?:R\$|US\$|€|£)\s?\d|(?<![\w{])\$\d{2,}|\b(prices?|pricing|pre[cç]os?|custos?|custar|contratos?|"
        r"(?:sign\w*|annual|yearly|multi-year) (?:\w+ )?contracts?|invest(?:ir|imento|ment|ing)\w*|assinatura|subscription|mensalidade|per month|por m[eê]s|comiss[aã]o|commission|revenue share|"
        r"free (?:tier|plan)|paid plan|plano (?:gratuito|gr[aá]tis|pago|anual|mensal|free))\b", _F)),
    ("business", re.compile(
        r"\b(concorr[eê]n\w*|concorrentes?|competition|competitors?|nichos?|niches?|clientes pagantes|paying customers|"
        r"marketplace|abrir (?:a|uma|um) (?:empresa|neg[oó]cio|cl[ií]nica|loja)|start(?:ing)? a business)\b", _F)),
    ("career", re.compile(
        r"\b(hire|hiring|contratar|contrata[cç][aã]o|demiss[aã]o|demitir|pedir demiss[aã]o|quit (?:your|the) job)\b", _F)),
    ("ops", re.compile(
        r"\b(migrate (?:to|from|away)|migrar (?:para|de)|migra[cç][aã]o (?:para|de)|rewrite (?:it|the|everything) in|"
        r"reescrever (?:tudo|o sistema)|irrevers[ií]vel|irreversible)\b", _F)),
    ("legal_health", re.compile(
        r"\b(lawsuit|processo judicial|jur[ií]dic\w*|advogad\w*|lawyer|sa[uú]de|medical|m[eé]dic[oa]s?|medicamento\w*|"
        r"diagn[oó]stico m[eé]dico)\b", _F)),
]


# The user's question can itself be the decision ("is it worth...?"): then any answer with consequences is a recommendation.
DECISION_QUESTION = re.compile(
    r"\b(vale a pena|compensa|devo|deveria|qual (?:\w+ ){0,3}(?:uso|usar|escolho|escolher|contrato|compro|assino)|"
    r"is it worth|should i|which (?:\w+ ){0,3}should i|do you recommend|voc[eê] recomenda|what would you (?:pick|choose|use))\b", _F)


def recommendation(text: str, question: str = "") -> tuple[bool, list[str]]:
    t = text or ""
    if not t.strip():
        return False, []
    has_rec = bool(RECOMMEND.search(t)) or bool(DECISION_QUESTION.search(question or ""))
    cons = [name for name, rx in CONSEQUENCES if rx.search(t)]
    signals = (["recommend"] if has_rec else []) + cons
    return bool(has_rec and cons), signals


def _read_tail(transcript_path, max_bytes: int = 512_000) -> list[dict] | None:
    if not transcript_path:
        return None
    try:
        p = pathlib.Path(transcript_path)
        size = p.stat().st_size
        with open(p, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                raw = f.read().decode("utf-8", "replace")
                nl = raw.find("\n")
                raw = raw[nl + 1:] if nl >= 0 else ""
            else:
                raw = f.read().decode("utf-8", "replace")
    except (OSError, TypeError, ValueError):
        return None
    lines = [l for l in raw.splitlines() if l.strip()]
    if not lines:
        return []
    out = []
    for l in lines:
        try:
            obj = json.loads(l)
        except ValueError:
            return None
        if not isinstance(obj, dict):
            return None
        out.append(obj)
    return out


def _is_real_user(obj: dict) -> bool:
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
    role = msg.get("role") or obj.get("type")
    if role != "user":
        return False
    content = msg.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return False
        return any((isinstance(b, dict) and b.get("type") == "text" and str(b.get("text", "")).strip())
                   or (isinstance(b, str) and b.strip()) for b in content)
    return False


def _tool_uses(obj: dict):
    if obj.get("type") == "tool_use" or obj.get("tool_name"):
        yield str(obj.get("name") or obj.get("tool_name") or ""), obj.get("input") or obj.get("tool_input") or {}
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
    content = msg.get("content")
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                yield str(b.get("name") or ""), b.get("input") or {}
    for tc in msg.get("tool_calls") or []:
        if isinstance(tc, dict):
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
            inp = fn.get("input") or fn.get("arguments") or {}
            if isinstance(inp, str):
                try:
                    inp = json.loads(inp)
                except ValueError:
                    inp = {"command": inp}
            yield str(fn.get("name") or ""), inp


def researched_this_turn(transcript_path) -> bool:
    rows = _read_tail(transcript_path)
    if rows is None or not rows:
        return True
    users = [i for i, r in enumerate(rows) if _is_real_user(r)]
    tail = rows[users[-1] + 1:] if users else rows
    for obj in tail:
        for name, inp in _tool_uses(obj):
            if name in ("WebSearch", "WebFetch") or "parallel-search" in name:
                return True
            if name == "Bash":
                cmd = str(inp.get("command", "")) if isinstance(inp, dict) else str(inp)
                if "hunch " in cmd:
                    return True
    return False


def worked_on_files(transcript_path) -> bool:
    """True when this turn edited files: the answer is about the work at hand, not a real-world decision."""
    rows = _read_tail(transcript_path)
    if not rows:
        return False
    users = [i for i, r in enumerate(rows) if _is_real_user(r)]
    for obj in rows[users[-1] + 1:] if users else rows:
        for name, _inp in _tool_uses(obj):
            if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                return True
    return False


def last_user_text(transcript_path) -> str:
    rows = _read_tail(transcript_path)
    for obj in reversed(rows or []):
        if _is_real_user(obj):
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            c = msg.get("content")
            if isinstance(c, str):
                return c
            return "\n".join(str(b.get("text", "")) for b in c if isinstance(b, dict) and b.get("type") == "text")
    return ""


def last_assistant_text(transcript_path) -> str:
    rows = _read_tail(transcript_path)
    if not rows:
        return ""
    for obj in reversed(rows):
        if _is_real_user(obj):
            break
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        if (msg.get("role") or obj.get("type")) != "assistant":
            continue
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            parts = [str(b.get("text", "")) if isinstance(b, dict) else str(b)
                     for b in content if (isinstance(b, dict) and b.get("type") == "text") or isinstance(b, str)]
            txt = "\n".join(p for p in parts if p.strip())
            if txt:
                return txt
    return ""

"""Access-failure detection and the alternative-route message.

The message is built only from static templates and the vetted routes file. Fetched content is
inspected for failure signals but never copied into the message (it is untrusted data).
"""
import re
import urllib.parse

FAIL_WORDS = re.compile(
    r"(forbidden|access denied|not found|too many requests|rate limit|blocked|captcha|just a moment|"
    r"enable javascript|not allowed|isn't accessible|is not accessible|not accessible to|unable to fetch|"
    r"failed to fetch|you've been blocked|request blocked|cloudflare|login required|sign in to continue)", re.I)
STATUS = re.compile(r"\b(401|403|404|410|429|451|503)\b")
NET_CMD = re.compile(r"\b(curl|wget|http(?:ie)?)\b")
URL = re.compile(r"https?://[^\s'\"<>)]+")


def domain_of(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def target(tool_name: str, tool_input: dict) -> str:
    if tool_name == "WebFetch":
        return str(tool_input.get("url", ""))
    if tool_name == "WebSearch":
        doms = tool_input.get("allowed_domains") or []
        return f"https://{doms[0]}" if doms else ""
    m = URL.search(str(tool_input.get("command", "")))
    return m.group(0) if m else ""


def failed(event: str, tool_name: str, tool_input: dict, response) -> bool:
    if tool_name == "Bash" and not NET_CMD.search(str(tool_input.get("command", ""))):
        return False
    if event == "PostToolUseFailure":
        return True
    text = str(response)[:6000]
    low = text.lower()
    # Strong block-page markers count at any length; generic words ("not found", "forbidden") plus a status
    # code count only on short responses, so long pages that merely talk about HTTP errors do not trigger.
    strong = any(w in low for w in ("captcha", "just a moment", "enable javascript", "you've been blocked",
                                     "access denied", "request blocked", "not accessible to", "isn't accessible",
                                     "is not accessible", "unable to fetch", "failed to fetch", "sign in to continue"))
    if strong:
        return True
    return bool(len(str(response)) < 1500 and FAIL_WORDS.search(text) and STATUS.search(text))


def message(url: str, routes: list) -> str:
    dom = domain_of(url)
    verified, warn = [], []
    for r in routes:
        applies = r.get("applies_to", [])
        hit = "*" in applies or (dom and any(dom == a or dom.endswith("." + a) or a in dom for a in applies if a != "*"))
        if not hit:
            continue
        status = r.get("terms", {}).get("status")
        if status == "verified":
            verified.append(r["hint"])
        elif dom and any(a != "*" and (dom == a or dom.endswith("." + a)) for a in applies):
            warn.append(r["hint"])
    lines = [f"[hunch] Access to {dom or 'that source'} failed or looks blocked. "
             "A blocked page is not evidence that the information does not exist. Before concluding, try a "
             "legitimate alternative route and test it:"]
    lines += [f"- {h}" for h in verified]
    lines.append("- If none of these fit, search the web for the platform's official or public data access this year, "
                 "then test candidates (curl is fine).")
    lines += [f"- Caution: {h}" for h in warn]
    lines.append('- If you find a working public route not listed here, record it: '
                 '`hunch routes propose <name> --domain <domain> --how "..." --url <url> --terms-url <terms>`. '
                 'It will not be used automatically until the user approves it.')
    lines.append("Rules: public and official sources only; respect each source's terms; no logins, credentials, "
                 "CAPTCHA solving or paywall bypass. If a route's terms are unclear, tell the user before relying on it. "
                 "Say which route worked.")
    return "\n".join(lines)

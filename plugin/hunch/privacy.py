"""Outbound privacy guard. Everything Hunch sends off the machine passes through guard().

- BLOCK: credentials and secrets (API keys, tokens, private keys, passwords) and user terms marked "block".
- REDACT: local paths, home directory, e-mails, phone numbers, CPF/CNPJ, private IPs, internal hosts,
  and user terms marked "redact".
The user lists sensitive terms (company, clients, projects) in ${data}/config.toml:

    [privacy]
    block_terms = ["acme-internal"]
    redact_terms = ["Acme", "Project Falcon"]
    internal_domains = ["acme.local", "corp.acme.com"]
"""
import os, re, unicodedata

ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u2060\ufeff\u00ad]")

SECRETS = [
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("password_assignment", re.compile(r"(?i)\b(pass(?:word)?|passwd|senha|secret|api[_-]?key|token)\s*[:=]\s*\S{4,}")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-\.=]{16,}")),
]
REDACT = [
    ("local_path", re.compile(r"(?:/Users|/home|/private|/var/folders)/[^\s'\"<>]+|[A-Za-z]:\\Users\\[^\s'\"<>]+|~/[^\s'\"<>]+")),
    ("email", re.compile(r"\b[\w.+\-]+@[\w\-]+\.[\w.\-]+\b")),
    ("cpf", re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")),
    ("cnpj", re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b")),
    ("phone", re.compile(r"(?<!\w)\+?\d{1,3}[\s\-]?\(?\d{2,3}\)?[\s\-]?\d{4,5}[\s\-]?\d{4}(?!\w)")),
    ("private_ip", re.compile(r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")),
    ("internal_host", re.compile(r"\b[\w\-]+\.(?:local|internal|corp|lan|intranet)\b", re.I)),
]


def _terms(cfg: dict, key: str) -> list:
    return [t for t in (cfg.get("privacy", {}).get(key) or []) if isinstance(t, str) and t.strip()]


def guard(text: str, cfg: dict | None = None):
    """Return (allowed, cleaned_text, findings). findings = list of (kind, action)."""
    cfg = cfg or {}
    text = ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text or ""))
    findings = []
    for kind, rx in SECRETS:
        if rx.search(text):
            findings.append((kind, "block"))
    for term in _terms(cfg, "block_terms"):
        if re.search(rf"(?i)\b{re.escape(term)}\b", text):
            findings.append(("user_block_term", "block"))
    cleaned = text
    home = os.path.expanduser("~")
    if home and home != "~" and home in cleaned:
        cleaned = cleaned.replace(home, "[home]")
        findings.append(("home_dir", "redact"))
    for kind, rx in REDACT:
        if rx.search(cleaned):
            cleaned = rx.sub(f"[{kind}]", cleaned)
            findings.append((kind, "redact"))
    for dom in _terms(cfg, "internal_domains"):
        if re.search(rf"(?i){re.escape(dom)}", cleaned):
            cleaned = re.sub(rf"(?i)[\w\-.]*{re.escape(dom)}", "[internal_domain]", cleaned)
            findings.append(("internal_domain", "redact"))
    for term in _terms(cfg, "redact_terms"):
        if re.search(rf"(?i)\b{re.escape(term)}\b", cleaned):
            cleaned = re.sub(rf"(?i)\b{re.escape(term)}\b", "[redacted]", cleaned)
            findings.append(("user_redact_term", "redact"))
    allowed = not any(a == "block" for _k, a in findings)
    return allowed, (cleaned if allowed else ""), findings


def kinds(findings) -> str:
    return ", ".join(sorted({k for k, _a in findings}))

"""Where Hunch may send data. Enforced in code (team, sources) and by the PreToolUse hook (MCP search tools,
WebSearch/WebFetch, and Bash commands that call external AI CLIs directly).

Sources of policy, combined so that the most restrictive wins:
  1. HUNCH_OFFLINE=1 in the environment            -> nothing leaves the machine through Hunch
  2. user config ${data}/config.toml:
       [[policy.project]]
       path = "~/work"            # prefix of the project directory
       external_providers = false # blocks providers with privacy = "external" (agy, Gemini API, Codex)
       anthropic_providers = true # the clean-context Claude provider
       sources = false            # Parallel search, HN, Wayback, Discourse via `hunch source` and the MCP
       web = true                 # Claude Code's own WebSearch/WebFetch
  3. a `.hunch.toml` in the project (searched upward) with a [policy] table: it can only RESTRICT.
Limits: a determined process can still reach the network by other means (custom scripts, other MCP servers);
these rules govern Hunch and the common direct paths, they are not a sandbox.
"""
import os, pathlib, re, tomllib

from . import core

KEYS = ("external_providers", "anthropic_providers", "sources", "web")
EXTERNAL_CLI = re.compile(r"(?:^|[\s;&|(`$/])(agy|codex|gemini|chatgpt|ollama-cloud)(?:\s|$)")


def _repo_policy(cwd: pathlib.Path) -> dict:
    for d in [cwd, *cwd.parents]:
        f = d / ".hunch.toml"
        if f.is_file():
            try:
                return tomllib.loads(f.read_text()).get("policy", {}) or {}
            except (OSError, tomllib.TOMLDecodeError):
                return {k: False for k in KEYS}  # unreadable policy file: fail closed
    return {}


def effective(cwd: str | None = None) -> dict:
    cwd_p = pathlib.Path(cwd or os.getcwd()).resolve()
    pol = {k: True for k in KEYS}
    reasons = []
    if os.environ.get("HUNCH_OFFLINE") == "1":
        pol = {k: False for k in KEYS}
        pol["web"] = True  # Claude Code's own web tools are not Hunch's to switch off unless configured
        reasons.append("HUNCH_OFFLINE=1")
    for rule in core.config().get("policy", {}).get("project", []) or []:
        base = pathlib.Path(os.path.expanduser(str(rule.get("path", "")))).resolve()
        if str(rule.get("path", "")).strip() and (cwd_p == base or base in cwd_p.parents):
            for k in KEYS:
                if rule.get(k) is False:
                    pol[k] = False
            reasons.append(f"user rule for {rule.get('path')}")
    if core.config_error():  # broken config: fail closed, a typo must not drop a corporate policy
        pol = {k: False for k in KEYS}
        reasons.append("config.toml syntax error")
    repo = _repo_policy(cwd_p)
    for k in KEYS:
        if repo.get(k) is False:  # a repository can only restrict
            pol[k] = False
    if repo:
        reasons.append(".hunch.toml")
    pol["reasons"] = reasons
    return pol


def provider_allowed(manifest: dict, cwd: str | None = None) -> bool:
    pol = effective(cwd)
    cls = manifest.get("privacy", "external")
    if cls == "local":
        return True
    if cls == "anthropic":
        return pol["anthropic_providers"]
    return pol["external_providers"]


def bash_calls_external_ai(command: str) -> bool:
    return bool(EXTERNAL_CLI.search(command or ""))

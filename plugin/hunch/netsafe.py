"""Outbound URL safety for URLs that come from untrusted content (provider output, web pages, claims).

Every automatic fetch goes through `open_url`: http(s) only, no credentials in the URL, no local or internal host
names, and every address the host resolves to must be a public (global) address. Redirects are re-checked hop by
hop with the same rules.

Known limit: the check resolves DNS before connecting and urllib resolves again when it connects, so a hostile DNS
server could answer differently the second time (DNS rebinding). Proxies configured in the environment are used as
usual and see the request. This narrows server-side request forgery; it is not a network sandbox.
"""
import ipaddress, socket, urllib.error, urllib.parse, urllib.request

BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home.arpa", ".corp")
MAX_REDIRECTS = 5


def _bad_ip(ip) -> bool:
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_private


def check_url(url: str, resolve=None) -> str | None:
    """Return None when the URL is safe to fetch automatically, else a short reason."""
    try:
        u = urllib.parse.urlsplit(url or "")
        port = u.port
    except ValueError:
        return "malformed URL"
    if u.scheme not in ("http", "https"):
        return "only http(s) URLs are fetched"
    if u.username or u.password or "@" in u.netloc:
        return "URL carries credentials"
    host = (u.hostname or "").rstrip(".").lower()
    if not host:
        return "no host"
    if host == "localhost" or host.endswith(BLOCKED_SUFFIXES) or "." not in host and ":" not in host:
        return "local or internal host name"
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return "non-public address" if _bad_ip(literal) else None
    resolve = resolve or socket.getaddrinfo
    try:
        infos = resolve(host, port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return "host does not resolve"
    addrs = {i[4][0] for i in infos}
    if not addrs:
        return "host does not resolve"
    for a in addrs:
        try:
            if _bad_ip(ipaddress.ip_address(a.split("%")[0])):
                return "host resolves to a non-public address"
        except ValueError:
            return "unparseable address"
    return None


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl or "")
        why = check_url(newurl)
        if why:
            raise urllib.error.URLError(f"redirect blocked: {why}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(req, timeout: float):
    url = req.full_url if isinstance(req, urllib.request.Request) else req
    why = check_url(url)
    if why:
        raise urllib.error.URLError(f"blocked: {why}")
    return urllib.request.build_opener(SafeRedirectHandler).open(req, timeout=timeout)

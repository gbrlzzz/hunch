import os, pathlib, socket, sys, tempfile, unittest, urllib.error, urllib.request
from unittest import mock
os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "plugin"))
from hunch import evidence, netsafe, sources, workspace  # noqa: E402


def resolver(table):
    def fake(host, port, proto=0, *a, **k):
        if host not in table:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, proto, "", (a, port)) for a in table[host]]
    return fake


DNS = resolver({"public.example": ["93.184.216.34"], "rebind.example": ["93.184.216.34", "10.0.0.7"],
                "v6local.example": ["::1"], "mapped.example": ["::ffff:127.0.0.1"], "meta.example": ["169.254.169.254"]})


class CheckUrl(unittest.TestCase):
    def check(self, url):
        return netsafe.check_url(url, resolve=DNS)

    def test_public_https_is_allowed(self):
        self.assertIsNone(self.check("https://public.example/page"))
        self.assertIsNone(self.check("http://93.184.216.34/x"))

    def test_blocked_destinations(self):
        for url in ["file:///etc/passwd", "ftp://public.example/", "gopher://public.example/", "javascript:alert(1)",
                    "https://user:pw@public.example/", "https://token@public.example/",
                    "http://localhost:8080/", "http://app.localhost/", "http://printer.local/", "http://intranet/",
                    "http://127.0.0.1/", "http://10.1.2.3/", "http://192.168.0.1/", "http://172.16.5.4/",
                    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://[fe80::1]/", "http://0.0.0.0/",
                    "http://rebind.example/", "http://v6local.example/", "http://mapped.example/", "http://meta.example/",
                    "http://does-not-exist.example/", "http://[::ffff:10.0.0.1]/"]:
            with self.subTest(url=url):
                self.assertIsNotNone(self.check(url))


class Redirects(unittest.TestCase):
    def test_each_hop_is_rechecked(self):
        h = netsafe.SafeRedirectHandler()
        req = urllib.request.Request("https://public.example/start")
        with mock.patch.object(socket, "getaddrinfo", DNS):
            for bad in ["http://127.0.0.1/admin", "file:///etc/passwd", "http://user:pw@public.example/", "http://meta.example/"]:
                with self.subTest(bad=bad), self.assertRaises(urllib.error.URLError):
                    h.redirect_request(req, None, 302, "Found", {}, bad)
            ok = h.redirect_request(req, None, 302, "Found", {}, "/next")
            self.assertEqual(ok.full_url, "https://public.example/next")

    def test_open_url_refuses_before_connecting(self):
        with mock.patch.object(urllib.request.OpenerDirector, "open") as net:
            with self.assertRaises(urllib.error.URLError):
                netsafe.open_url(urllib.request.Request("http://127.0.0.1:9/"), 5)
            net.assert_not_called()


class Callers(unittest.TestCase):
    def test_fetch_reports_refusal_not_dead_link(self):
        code, why = evidence.fetch("http://192.168.1.1/")
        self.assertEqual(code, -1)
        self.assertIn("non-public", why)

    def test_verify_claims_skips_unsafe_and_private_urls(self):
        iid = workspace.new("netsafe " + self.id(), "explore", {})
        workspace.add_claims(iid, [{"text": "internal", "source_url": "http://10.0.0.5/status", "quote": "x y z w"},
                                   {"text": "secret in url", "source_url": "https://public.example/?key=sk-" + "abcdefghijklmnopqrstu"}],
                             "alpha", "harvest", 1)
        with mock.patch.object(evidence, "_sources_allowed", return_value=True), \
             mock.patch.object(evidence, "resolve_redirects", return_value=0), \
             mock.patch.object(socket, "getaddrinfo", DNS), \
             mock.patch.object(evidence, "fetch") as f:
            evidence.verify_claims(iid)
            f.assert_not_called()
        rows = {r["text"]: r for r in workspace.claims(iid)}
        self.assertEqual(rows["internal"]["status"], "unverified")
        self.assertIn("non-public", rows["internal"]["check"])
        self.assertIn("privacy guard", rows["secret in url"]["check"])

    def test_discourse_source_refuses_internal_host(self):
        with mock.patch.object(sources.policy, "effective", return_value={"sources": True, "reasons": []}), \
             mock.patch.object(socket, "getaddrinfo", DNS):
            with self.assertRaises(SystemExit) as cm, mock.patch.object(sources, "_get") as net:
                sources.discourse.__wrapped__("http://10.0.0.8/t/topic/1")
            net.assert_not_called()
            self.assertIn("non-public", str(cm.exception))


if __name__ == "__main__":
    unittest.main()

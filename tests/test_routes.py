import contextlib, io, json, os, pathlib, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1] / "plugin"
sys.path.insert(0, str(ROOT))
os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
os.environ.pop("CLAUDE_PLUGIN_DATA", None)
from hunch import access, cli, core, routes, sources  # noqa: E402

HOOK = ROOT / "scripts" / "hook.py"


class RoutesTest(unittest.TestCase):
    def setUp(self):
        self._prev_data = os.environ.get("HUNCH_DATA")
        self.d = pathlib.Path(tempfile.mkdtemp())
        os.environ["HUNCH_DATA"] = str(self.d)
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)

    def tearDown(self):
        if self._prev_data is not None:
            os.environ["HUNCH_DATA"] = self._prev_data

    def test_record_and_health_counters(self):
        self.assertEqual(routes.health(), {})
        routes.record("wayback", True)
        routes.record("wayback", True)
        routes.record("wayback", False, "timeout " + "x" * 250)
        h = routes.health()
        self.assertEqual(h["wayback"]["ok"], 2)
        self.assertEqual(h["wayback"]["fail"], 1)
        self.assertIsNotNone(h["wayback"]["last_ok"])
        self.assertIsNotNone(h["wayback"]["last_fail"])
        self.assertEqual(len(h["wayback"]["last_detail"]), 200)

    def test_propose_writes_only_proposed_jsonl_and_rejects_bad_names(self):
        before_config = {p: p.read_bytes() for p in (ROOT / "config").rglob("*.toml")}
        for bad in ["../x", "a", "BadName", "-bad", "foo bar", "a" * 42, "foo/bar", "foo\n"]:
            with self.assertRaises(SystemExit):
                routes.propose(bad, ["example.org"], "use api", "https://example.org/api")
        self.assertEqual(routes.proposed(), [])

        rec = routes.propose(
            "example-api",
            ["d1.org", "d2.org", "d3.org", "d4.org", "d5.org", "d6.org"],
            "h" * 500,
            "https://example.org/" + "u" * 350,
            terms_url="https://example.org/" + "t" * 350,
            note="n" * 350,
        )
        self.assertEqual(rec["status"], "proposed")
        self.assertEqual(len(rec["domains"]), 5)
        self.assertEqual(len(rec["how"]), 400)
        self.assertEqual(len(rec["url"]), 300)
        self.assertEqual(len(rec["terms_url"]), 300)
        self.assertEqual(len(rec["note"]), 300)
        self.assertEqual(len(routes.proposed()), 1)

        self.assertTrue((self.d / "routes_proposed.jsonl").exists())
        self.assertFalse((self.d / "config.toml").exists())
        self.assertFalse((self.d / "routes.toml").exists())
        self.assertEqual(before_config, {p: p.read_bytes() for p in (ROOT / "config").rglob("*.toml")})

    def test_user_verified_and_unclear_routes_and_proposals_never_in_message(self):
        routes.propose("secret-proposal", ["example.org"], "PROPOSED_HINT_NEVER_SHOWN", "https://example.org/prop")
        (self.d / "routes.toml").write_text(
            '[[route]]\n'
            'name = "example-verified"\n'
            'applies_to = ["example.org"]\n'
            'hint = "Use the official example.org JSON feed."\n'
            'terms = { status = "verified", checked = "2026-12-02" }\n\n'
            '[[route]]\n'
            'name = "example-unclear"\n'
            'applies_to = ["unclear.example.net"]\n'
            'hint = "Third-party mirror with unclear terms."\n'
            'terms = { status = "unclear", checked = "2026-12-02" }\n'
        )

        all_r = routes.all_routes()
        self.assertTrue(any(r.get("origin") == "shipped" for r in all_r))
        self.assertTrue(any(r.get("name") == "example-verified" and r.get("origin") == "user" for r in all_r))

        msg_verified = access.message("https://example.org/a", all_r)
        self.assertIn("- Use the official example.org JSON feed.", msg_verified)
        self.assertNotIn("Third-party mirror with unclear terms.", msg_verified)
        self.assertNotIn("PROPOSED_HINT_NEVER_SHOWN", msg_verified)
        self.assertNotIn("secret-proposal", msg_verified)
        self.assertIn("hunch routes propose", msg_verified)

        msg_unclear = access.message("https://unclear.example.net/page", all_r)
        self.assertIn("- Caution: Third-party mirror with unclear terms.", msg_unclear)
        self.assertNotIn("\n- Third-party mirror with unclear terms.", msg_unclear)
        self.assertNotIn("PROPOSED_HINT_NEVER_SHOWN", msg_unclear)

    def test_sources_record_health(self):
        with mock.patch.object(sources, "_get", return_value={"archived_snapshots": {"closest": {"available": True, "url": "https://web.archive.org/x", "timestamp": "20260101"}}}):
            res = sources.wayback("https://example.org")
            self.assertTrue(res["available"])
        self.assertEqual(routes.health()["wayback"]["ok"], 1)

        with mock.patch.object(sources, "_get", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                sources.hn("python")
        self.assertEqual(routes.health()["hn-algolia"]["fail"], 1)
        self.assertEqual(routes.health()["hn-algolia"]["last_detail"], "boom")

    def test_cli_routes_subcommands(self):
        routes.record("wayback", True)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["routes"])
        out = buf.getvalue()
        self.assertIn("wayback", out)
        self.assertIn("shipped", out)
        self.assertIn("ok=1 fail=0", out)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["routes", "propose", "my-route", "--domain", "example.org", "--how", "GET /api", "--url", "https://example.org/api", "--terms-url", "https://example.org/tos"])
        out = buf.getvalue()
        self.assertIn("proposed my-route (not enabled; review terms and add it to", out)
        self.assertIn("routes.toml to enable)", out)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["routes", "proposed"])
        out = buf.getvalue()
        self.assertIn("my-route", out)
        self.assertIn("example.org", out)
        self.assertIn("https://example.org/api", out)
        self.assertIn("https://example.org/tos", out)

    def test_hook_uses_user_routes(self):
        (self.d / "routes.toml").write_text(
            '[[route]]\n'
            'name = "hook-user-route"\n'
            'applies_to = ["example.org"]\n'
            'hint = "USER_HOOK_HINT_TEXT"\n'
            'terms = { status = "verified" }\n'
        )
        env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(ROOT), "CLAUDE_PLUGIN_DATA": str(self.d), "HUNCH_DATA": str(self.d)}
        payload = {"hook_event_name": "PostToolUseFailure", "session_id": "s-route", "tool_name": "WebFetch",
                   "tool_input": {"url": "https://example.org/a"}, "error": "fetch failed"}
        p = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(p.returncode, 0)
        self.assertIn("USER_HOOK_HINT_TEXT", p.stdout)


if __name__ == "__main__":
    unittest.main()

import json, os, pathlib, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1] / "plugin"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hunch import core, providers, pulse, sources, team, workspace  # noqa: E402


HN_FIXTURES = [
    {
        "title": "Thread 1",
        "date": "2026-01-10",
        "url": "https://news.ycombinator.com/item?id=101",
        "excerpt": "We migrated to tool X last quarter and the cold start latency spikes every morning when caches expire across workers.",
    },
    {
        "title": "Thread 2",
        "date": "2026-01-11",
        "url": "https://news.ycombinator.com/item?id=102",
        "excerpt": "The only reliable workaround we found for tool X cold starts is keeping a tiny cron job pinging the health endpoint.",
    },
    {
        "title": "Thread 3",
        "date": "2026-01-12",
        "url": "https://news.ycombinator.com/item?id=103",
        "excerpt": "Short",  # skipped (< 60 chars)
    },
    {
        "title": "Thread 4",
        "date": "2026-01-13",
        "url": "https://news.ycombinator.com/item?id=104",
        "excerpt": "Documentation for the retry policy in tool X is outdated and silently drops failed jobs unless you set max_attempts explicitly.",
    },
]

SEARCH_FIXTURES = [
    {
        "title": "Reddit post 1",
        "date": "2026-01-14",
        "url": "https://reddit.com/r/devops/comments/abc1",
        "excerpt": "After six months on tool X we wrote a small wrapper script to pre-warm instances before traffic hits at 9am every weekday.",
    },
    {
        "title": "Forum post 2",
        "date": "2026-01-15",
        "url": "https://discuss.example.org/t/tool-x-issues/55",
        "excerpt": "Billing surprises with tool X happen mostly when verbose logging is left enabled in production clusters for more than a week.",
    },
]


class TestPulse(unittest.TestCase):
    def setUp(self):
        os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        self.iid = workspace.new(
            "What do practitioners complain about with tool X?",
            "explore",
            {"max_external_calls": 5, "max_usd": 1.0, "max_minutes": 30},
        )

    def test_pulse_checks_quotes_updates_spent_and_records_round(self):
        fake_response = json.dumps({
            "claims": [
                {
                    "text": "Cold start latency spikes when caches expire (2 items)",
                    "kind": "objection",
                    "quote": "the cold start latency spikes every morning when caches expire across workers",
                    "source_id": "P1",
                    "confidence": "high",
                },
                {
                    "text": "Memory leaks crash the daemon every Friday (1 items)",
                    "kind": "objection",
                    "quote": "this completely invented quote does not appear anywhere in the corpus at all",
                    "source_id": "P2",
                    "confidence": "medium",
                },
            ],
            "gaps": ["No enterprise users represented"],
            "directions": ["Check official issue tracker for cold start fixes"],
            "notes": "HN and Reddit skew toward small teams.",
        })

        with mock.patch.object(sources, "hn", return_value=HN_FIXTURES), \
             mock.patch.object(sources, "search", return_value=SEARCH_FIXTURES), \
             mock.patch.object(team, "choose", return_value=[("fake", {"name": "fake", "privacy": "external"})]), \
             mock.patch.object(providers, "call", return_value={"ok": True, "text": fake_response, "usd": 0, "seconds": 0.1}):
            res = pulse.run(self.iid, "tool X")

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["items"], 5)
        self.assertEqual(res["sources"], {"hn": 3, "search": 2})
        self.assertEqual(res["failed_sources"], [])
        self.assertEqual(res["provider"], "fake")
        self.assertEqual(len(res["claims"]), 2)

        by_status = {c["status"]: c for c in res["claims"]}
        self.assertIn("quote_found", by_status)
        self.assertIn("quote_missing", by_status)
        self.assertEqual(by_status["quote_found"]["source_url"], HN_FIXTURES[0]["url"])

        stored = {c["id"]: c for c in workspace.claims(self.iid)}
        self.assertEqual(stored[by_status["quote_found"]["id"]]["status"], "quote_found")
        self.assertEqual(stored[by_status["quote_missing"]["id"]]["status"], "quote_missing")

        meta = workspace.meta(self.iid)
        self.assertEqual(meta["spent"]["external_calls"], 1)

        rds = workspace.rounds(self.iid)
        self.assertEqual(len(rds), 1)
        self.assertEqual(rds[0]["operation"], "pulse")
        self.assertEqual(rds[0]["items"], 5)
        self.assertEqual(rds[0]["provider"], "fake")

        ledger = core.jsonl_read(core.data_dir() / "ledger.jsonl")
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["operation"], "pulse")
        self.assertAlmostEqual(ledger[0]["quality"], 0.5)

    def test_both_sources_fail_returns_too_little_material(self):
        with mock.patch.object(sources, "hn", side_effect=RuntimeError("hn down")), \
             mock.patch.object(sources, "search", side_effect=SystemExit("search blocked")):
            res = pulse.run(self.iid, "tool X")

        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "too little material")
        self.assertEqual(res["items"], 0)
        self.assertEqual(res["failed_sources"], ["hn", "search"])


if __name__ == "__main__":
    unittest.main()

import io, json, os, pathlib, subprocess, sys, tempfile, time, unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1] / "plugin"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
os.environ.pop("CLAUDE_PLUGIN_DATA", None)
from hunch import cli, core, evidence, memory, transcripts, workspace  # noqa: E402

HOOK = ROOT / "scripts" / "hook.py"
BIN = ROOT / "bin" / "hunch"


def run_hook(payload, data_dir):
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(ROOT), "CLAUDE_PLUGIN_DATA": data_dir, "HUNCH_DATA": data_dir}
    p = subprocess.run([sys.executable, "-I", str(HOOK)], input=payload if isinstance(payload, str) else json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=10)
    return p.returncode, p.stdout.strip()


def run_cli(args, data_dir, cwd=None, extra_env=None):
    env = {**os.environ, "HUNCH_DATA": data_dir}
    env.pop("CLAUDE_PLUGIN_DATA", None)
    if extra_env:
        env.update(extra_env)
    p = subprocess.run(["sh", str(BIN), *args], cwd=cwd, capture_output=True, text=True, env=env, timeout=10)
    return p.returncode, p.stdout


def make_inv(iid, question, cwd, created=None, claims=None):
    d = workspace.root() / iid
    d.mkdir(parents=True, exist_ok=True)
    meta = {
        "id": iid, "question": question, "mode": "explore", "cwd": str(cwd),
        "created": time.time() if created is None else created,
        "budget": {"max_external_calls": 5, "max_usd": 1.0, "max_minutes": 30},
        "spent": {"external_calls": 0, "usd": 0.0, "seconds": 0.0},
        "status": "open", "privacy": {"share_local": False}, "rating": None,
    }
    (d / "meta.json").write_text(json.dumps(meta))
    if claims:
        (d / "claims.jsonl").write_text("".join(json.dumps(c) + "\n" for c in claims))
    return meta


class ValidityAndProjectKey(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)

    def test_ttl_and_expired_per_kind(self):
        cfg = core.config()
        self.assertEqual(cfg["memory"]["recall_max"], 5)
        now = time.time()
        cases = [
            ("price", 30), ("version", 30), ("policy", 90), ("experiment", 90),
            ("objection", 120), ("practice", 180), ("fact", 180), ("base_rate", 365),
            ("unknown_kind", 120),
        ]
        meta = {"created": now}
        for kind, ttl in cases:
            fresh = {"kind": kind, "ts": now - (ttl - 1) * 86400}
            stale = {"kind": kind, "ts": now - (ttl + 1) * 86400}
            self.assertFalse(memory.expired(fresh, meta, cfg), kind)
            self.assertTrue(memory.expired(stale, meta, cfg), kind)

    def test_age_days_prefers_checked_at_then_ts_then_meta_created(self):
        now = time.time()
        meta = {"created": now - 100 * 86400}
        self.assertAlmostEqual(memory.age_days({}, meta), 100, delta=0.1)
        self.assertAlmostEqual(memory.age_days({"ts": now - 40 * 86400}, meta), 40, delta=0.1)
        self.assertAlmostEqual(memory.age_days({"ts": now - 40 * 86400, "checked_at": now - 2 * 86400}, meta), 2, delta=0.1)

    def test_verify_claims_sets_checked_at_and_refreshes_validity(self):
        now = time.time()
        iid = "20261001-120000-aa11"
        meta = make_inv(iid, "Acme pricing", tempfile.mkdtemp(), created=now - 45 * 86400, claims=[
            {"id": "c1", "text": "Pro plan is $29/mo", "kind": "price", "status": "unverified",
             "source_url": "https://acme.example/pricing", "quote": "Pro plan costs 29 dollars every month",
             "ts": now - 45 * 86400, "provider": "agy"},
        ])
        self.assertTrue(memory.expired(workspace.claims(iid)[0], meta, core.config()))
        with mock.patch.object(evidence, "fetch", return_value=(200, "<html><body>Pro plan costs 29 dollars every month.</body></html>")), \
             mock.patch.object(evidence.netsafe, "check_url", return_value=None):
            done = evidence.verify_claims(iid)
        self.assertEqual(done["quote_found"], 1)
        updated = workspace.claims(iid)[0]
        self.assertIn("checked_at", updated)
        self.assertFalse(memory.expired(updated, meta, core.config()))

    def test_project_key_nested_dirs_and_fake_git(self):
        base = pathlib.Path(tempfile.mkdtemp()).resolve()
        repo = base / "repo"
        sub = repo / "packages" / "api" / "src"
        sub.mkdir(parents=True)
        (repo / ".git").mkdir()
        plain = base / "plain" / "nested"
        plain.mkdir(parents=True)
        self.assertEqual(memory.project_key(sub), str(repo))
        self.assertEqual(memory.project_key(repo), str(repo))
        self.assertEqual(memory.project_key(plain), str(plain))


class RecallAndHookHint(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        self.repo_a = pathlib.Path(tempfile.mkdtemp()).resolve()
        (self.repo_a / ".git").mkdir()
        self.sub_a = self.repo_a / "src"
        self.sub_a.mkdir()
        self.repo_b = pathlib.Path(tempfile.mkdtemp()).resolve()
        now = time.time()
        make_inv("20261015-100000-a001", "Stripe webhook retry policy and pricing", self.repo_a, created=now - 40 * 86400, claims=[
            {"id": "c1", "text": "Stripe retries failed webhook deliveries for up to 3 days", "kind": "policy",
             "status": "url_ok", "source_url": "https://docs.stripe.com/webhooks", "ts": now - 40 * 86400},
            {"id": "c2", "text": "Stripe Billing starter tier price is 0.5% of volume", "kind": "price",
             "status": "url_ok", "source_url": "https://stripe.com/pricing", "ts": now - 40 * 86400},
        ])
        make_inv("20261101-100000-b002", "Stripe webhook signature verification in Go", self.repo_b, created=now - 5 * 86400, claims=[
            {"id": "c1", "text": "ConstructEvent verifies Stripe-Signature header", "kind": "fact",
             "status": "quote_found", "source_url": "https://docs.stripe.com/webhooks/signatures", "ts": now - 5 * 86400},
        ])

    def test_recall_scoped_vs_all_and_stale_tag(self):
        code, out = run_cli(["recall", "Stripe webhook pricing"], self.d, cwd=self.sub_a)
        self.assertEqual(code, 0)
        self.assertIn("20261015-100000-a001", out)
        self.assertNotIn("20261101-100000-b002", out)
        for line in out.splitlines():
            if "[c2]" in line:
                self.assertIn("[STALE]", line)
            if "[c1]" in line:
                self.assertNotIn("[STALE]", line)
        self.assertIn("Stale claims are leads, not facts: re-check before using them.", out)

        code_all, out_all = run_cli(["recall", "Stripe webhook", "--all", "-n", "1"], self.d, cwd=self.sub_a)
        self.assertEqual(code_all, 0)
        self.assertIn("20261015-100000-a001", out_all)
        self.assertIn("20261101-100000-b002", out_all)
        self.assertNotIn("[c2]", out_all)  # -n 1 caps claims per hit

    def test_hook_hint_only_for_strong_overlap_same_project_and_fresh(self):
        # Strong overlap (>= 3 non-trivial tokens and >= 40% of question) in same project (even from subdir)
        _, out = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": str(self.sub_a),
                           "prompt": "What is the current Stripe webhook retry policy nowadays?"}, self.d)
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("A previous investigation in this project looked at this (20261015-100000-a001,", ctx)
        self.assertIn("hunch recall", ctx)

        # Different project -> freshness fires, but no recall hint
        _, out_other = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": tempfile.mkdtemp(),
                                 "prompt": "What is the current Stripe webhook retry policy nowadays?"}, self.d)
        self.assertNotIn("A previous investigation in this project", out_other)

        # Weak overlap (only 1-2 shared non-trivial tokens) -> no recall hint
        _, out_weak = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": str(self.repo_a),
                                "prompt": "What is the current Twilio SMS pricing nowadays?"}, self.d)
        self.assertIn("additionalContext", out_weak)
        self.assertNotIn("A previous investigation in this project", out_weak)

        # Expired investigation -> no recall hint
        old_proj = pathlib.Path(tempfile.mkdtemp()).resolve()
        make_inv("20250101-100000-c003", "Pydantic latest version migration breaking changes", old_proj, created=time.time() - 200 * 86400)
        _, out_exp = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": str(old_proj),
                               "prompt": "What are the Pydantic latest version migration breaking changes?"}, self.d)
        self.assertNotIn("A previous investigation in this project", out_exp)

    def test_related_stays_under_50ms_with_200_investigations(self):
        now = time.time()
        for i in range(200):
            make_inv(f"20261120-120000-{i:04x}", f"unrelated topic number {i} alpha beta gamma", self.repo_a, created=now - 86400)
        cfg = core.config()
        t0 = time.perf_counter()
        rel = memory.related("What is the current Stripe webhook retry policy?", str(self.sub_a), cfg)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertIsNotNone(rel)
        self.assertEqual(rel["id"], "20261015-100000-a001")
        self.assertLess(elapsed_ms, 50.0)


class TranscriptsAndJobs(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        self.tdir = pathlib.Path(tempfile.mkdtemp())
        self.proj_a = pathlib.Path(tempfile.mkdtemp()).resolve()
        self.proj_b = pathlib.Path(tempfile.mkdtemp()).resolve()

        fa = self.tdir / str(self.proj_a).replace("/", "-")
        fb = self.tdir / str(self.proj_b).replace("/", "-")
        fa.mkdir()
        fb.mkdir()

        padding = "unrelated filler words " * 25
        (fa / "sess-good.jsonl").write_text("\n".join([
            json.dumps({"type": "user", "sessionId": "sess-good", "timestamp": "2026-11-25T10:00:00Z", "cwd": str(self.proj_a),
                        "message": {"role": "user", "content": "<system-reminder>secret hook note about postgres pooler</system-reminder>"}}),
            json.dumps({"type": "user", "sessionId": "sess-good", "timestamp": "2026-11-25T10:01:00Z", "cwd": str(self.proj_a),
                        "message": {"role": "user", "content": "<task-notification>postgres pooler background task</task-notification>"}}),
            json.dumps({"type": "user", "sessionId": "sess-good", "timestamp": "2026-11-25T10:02:00Z", "cwd": str(self.proj_a),
                        "message": {"role": "user", "content": [{"type": "tool_result", "content": "postgres pooler tool output only"}]}}),
            json.dumps({"type": "assistant", "sessionId": "sess-good", "timestamp": "2026-11-25T10:03:00Z", "cwd": str(self.proj_a),
                        "message": {"role": "assistant", "content": [{"type": "text", "text": padding + "We fixed the postgres pooler timeout by setting pgbouncer transaction mode." + padding}]}}),
        ]) + "\n")

        (fa / "sess-cur.jsonl").write_text(json.dumps({
            "type": "user", "sessionId": "sess-cur", "timestamp": "2026-11-26T10:00:00Z", "cwd": str(self.proj_a),
            "message": {"role": "user", "content": "postgres pooler in current session should be skipped"},
        }) + "\n")

        old_file = fa / "sess-old.jsonl"
        old_file.write_text(json.dumps({
            "type": "user", "sessionId": "sess-old", "timestamp": "2026-01-01T10:00:00Z", "cwd": str(self.proj_a),
            "message": {"role": "user", "content": "ancient postgres pooler note"},
        }) + "\n")
        old_ts = time.time() - 120 * 86400
        os.utime(old_file, (old_ts, old_ts))

        (fb / "sess-other.jsonl").write_text(json.dumps({
            "type": "user", "sessionId": "sess-other", "timestamp": "2026-11-27T10:00:00Z", "cwd": str(self.proj_b),
            "message": {"role": "user", "content": "other project postgres pooler discussion"},
        }) + "\n")

    def test_transcripts_scope_days_filters_and_header(self):
        env = {"HUNCH_TRANSCRIPTS_DIR": str(self.tdir), "CLAUDE_SESSION_ID": "sess-cur", "HUNCH_OFFLINE": "1"}
        with mock.patch.dict(os.environ, env):
            hits = transcripts.search("postgres pooler", cwd=str(self.proj_a), all_projects=False, days=90, n=10)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["session_id"], "sess-good")
            self.assertEqual(hits[0]["role"], "assistant")
            self.assertLessEqual(len(hits[0]["snippet"]), 300)
            self.assertIn("pgbouncer", hits[0]["snippet"])
            self.assertNotIn("tool output only", hits[0]["snippet"])
            self.assertNotIn("secret hook note", hits[0]["snippet"])

            all_hits = transcripts.search("postgres pooler", cwd=str(self.proj_a), all_projects=True, days=90, n=10)
            self.assertEqual({h["session_id"] for h in all_hits}, {"sess-good", "sess-other"})

        code, out = run_cli(["source", "transcripts", "postgres pooler"], self.d, cwd=str(self.proj_a), extra_env=env)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("(local transcripts: private data, do not paste into external queries)"))
        self.assertIn("sess-good", out)
        self.assertNotIn("sess-other", out)
        self.assertNotIn("sess-old", out)
        self.assertNotIn("sess-cur", out)

    def test_jobs_default_filters_old_finished_and_all_shows_everything(self):
        jobs = pathlib.Path(self.d) / "jobs"
        jobs.mkdir()
        now = time.time()
        (jobs / "20261129-100000-0001.json").write_text(json.dumps({
            "job": "20261129-100000-0001", "status": "done", "operation": "harvest", "inv": "inv1",
            "started": now - 48 * 3600, "finished": now - 30 * 3600, "summary": "old job",
        }))
        (jobs / "20261201-100000-0002.json").write_text(json.dumps({
            "job": "20261201-100000-0002", "status": "running", "operation": "explore", "inv": "inv2",
            "started": now - 40 * 3600, "summary": "still running",
        }))
        (jobs / "20261202-100000-0003.json").write_text(json.dumps({
            "job": "20261202-100000-0003", "status": "done", "operation": "challenge", "inv": "inv3",
            "started": now - 2 * 3600, "finished": now - 3600, "summary": "recent job",
        }))

        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.main(["jobs"])
        default_out = buf.getvalue()
        self.assertIn("20261201-100000-0002", default_out)
        self.assertIn("20261202-100000-0003", default_out)
        self.assertNotIn("20261129-100000-0001", default_out)

        buf_all = io.StringIO()
        with redirect_stdout(buf_all):
            cli.main(["jobs", "--all"])
        all_out = buf_all.getvalue()
        self.assertIn("20261129-100000-0001", all_out)
        self.assertIn("20261201-100000-0002", all_out)
        self.assertIn("20261202-100000-0003", all_out)


if __name__ == "__main__":
    unittest.main()

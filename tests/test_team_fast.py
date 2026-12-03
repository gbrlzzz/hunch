import http.server, io, json, os, pathlib, subprocess, sys, tempfile, threading, time, unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1] / "plugin"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
os.environ.pop("CLAUDE_PLUGIN_DATA", None)
from hunch import cli, core, evidence, providers, team, workspace  # noqa: E402

HOOK = ROOT / "scripts" / "hook.py"


def run_hook(payload, data_dir):
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(ROOT), "CLAUDE_PLUGIN_DATA": data_dir, "HUNCH_DATA": data_dir}
    p = subprocess.run([sys.executable, "-I", str(HOOK)],
                       input=payload if isinstance(payload, str) else json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=10)
    return p.returncode, p.stdout.strip()


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        port = self.server.server_address[1]
        if self.path.startswith("/url?"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port}/articles/real-doc?utm_source=agy&id=42")
            self.end_headers()
        elif self.path.startswith("/other-redir"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port}/articles/not-allowlisted")
            self.end_headers()
        elif self.path.startswith("/articles/real-doc"):
            body = ("<html><body><p>Verbatim grounding quote from primary page.</p>"
                    + ("padding text " * 6000) + "</body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass
        elif self.path.startswith("/articles/not-allowlisted"):
            body = b"<html><body>Non-allowlisted destination page.</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        return


class TestRedirectResolution(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        self.port = self.srv.server_address[1]
        self.thr = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thr.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_contract_and_allowlist_rules(self):
        contract = (ROOT / "prompts" / "_contract.md").read_text()
        self.assertIn("copy the link exactly as your search tool returned it, even a redirect link", contract)
        self.assertIn("never rebuild or guess a URL", contract)
        self.assertIn("Hunch checks quotes literally", contract)

        self.assertTrue(evidence._is_redirect_url("https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbCd"))
        self.assertTrue(evidence._is_redirect_url("https://www.google.com/url?q=https://example.org/a"))
        self.assertTrue(evidence._is_redirect_url("https://google.com/url?url=https://example.org/b"))
        self.assertFalse(evidence._is_redirect_url("https://www.google.com/search?q=python"))
        self.assertFalse(evidence._is_redirect_url("https://bit.ly/3xyz"))
        self.assertFalse(evidence._is_redirect_url("https://example.org/url?q=1"))

    def test_resolve_redirects_302_and_allowlist_enforced(self):
        # The local test server stands in for a public site; real loopback targets are refused (see test_netsafe).
        p = mock.patch.object(evidence.netsafe, "check_url", return_value=None)
        p.start()
        self.addCleanup(p.stop)
        iid = workspace.new("Redirect test question", "explore", {"max_external_calls": 4, "max_usd": 1.0, "max_minutes": 10})
        allow_orig = f"http://127.0.0.1:{self.port}/url?q=real"
        other_orig = f"http://127.0.0.1:{self.port}/other-redir"
        workspace.add_claims(iid, [
            {"text": "Grounded vendor pricing page alpha", "source_url": allow_orig,
             "quote": "Verbatim grounding quote from primary page"},
            {"text": "Unrelated forum thread omega beta", "source_url": other_orig,
             "quote": "Non-allowlisted destination page"},
        ], "agy", "harvest", 1)

        # Without allowlisting 127.0.0.1/url, nothing is rewritten even though the server 302-redirects.
        self.assertEqual(evidence.resolve_redirects(iid), 0)
        for c in workspace.claims(iid):
            self.assertNotIn("via", c)

        # Allowlist 127.0.0.1/url only: /url resolves, while /other-redir is NOT rewritten.
        allow = (*evidence.REDIRECT_ALLOWLIST, "127.0.0.1/url")
        with mock.patch.object(evidence, "REDIRECT_ALLOWLIST", allow):
            done = evidence.verify_claims(iid)

        self.assertEqual(done["quote_found"], 2)
        by_id = {c["id"]: c for c in workspace.claims(iid)}
        expected_final = f"http://127.0.0.1:{self.port}/articles/real-doc?utm_source=agy&id=42"
        self.assertEqual(by_id["c1"]["source_url"], expected_final)
        self.assertEqual(by_id["c1"]["via"], allow_orig)
        self.assertEqual(workspace.domain(by_id["c1"]["source_url"]), "127.0.0.1")
        self.assertEqual(workspace._canon(by_id["c1"]["source_url"]), f"127.0.0.1:{self.port}/articles/real-doc?id=42")

        self.assertEqual(by_id["c2"]["source_url"], other_orig)
        self.assertNotIn("via", by_id["c2"])


class TestWorkspaceFlockThreads(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)

    def test_flock_under_threads_no_lost_lines_or_spend(self):
        iid = workspace.new("Concurrency lock test", "explore", {"max_external_calls": 200, "max_usd": 10.0, "max_minutes": 30})
        seed = workspace.add_claims(iid, [{"text": f"seed{k}zeta{k*37} ledger{k}omega"} for k in range(10)],
                                    "claude-session", "own", 1)
        self.assertEqual(len(seed["added"]), 10)

        n_threads = 10
        per_thread = 8
        barrier = threading.Barrier(n_threads)
        errors = []

        def worker(tid: int):
            try:
                barrier.wait(timeout=5)
                for j in range(per_thread):
                    # Completely distinct tokens per claim so dedupe does not merge them
                    tok = f"thread{tid}item{j}alpha{tid * 100 + j}"
                    workspace.add_claims(iid, [{"text": f"{tok} {tok}q {tok}r"}], f"prov-{tid}", "harvest", 2)
                    workspace.add_round(iid, {"round": 2, "provider": f"prov-{tid}", "operation": "harvest",
                                              "returned": 1, "new": 1, "dup": 0, "seq": f"{tid}-{j}", "ts": time.time()})
                    workspace.spend(iid, 1, 0.01, 0.5)
                workspace.mark(iid, f"c{tid + 1}", status="accepted", decisive=True, dissent=f"dissent-{tid}", note=f"note-{tid}")
            except BaseException as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertTrue((workspace.root() / iid / ".lock").exists())

        rows = workspace.claims(iid)
        expected_claims = 10 + n_threads * per_thread
        self.assertEqual(len(rows), expected_claims)
        self.assertEqual(len({r["id"] for r in rows}), expected_claims)
        for i in range(n_threads):
            seeded = next(r for r in rows if r["id"] == f"c{i + 1}")
            self.assertEqual(seeded["status"], "accepted")
            self.assertTrue(seeded["decisive"])
            self.assertEqual(seeded["note"], f"note-{i}")

        rds = workspace.rounds(iid)
        self.assertEqual(len(rds), n_threads * per_thread)

        meta = workspace.meta(iid)
        self.assertEqual(meta["spent"]["external_calls"], n_threads * per_thread)
        self.assertAlmostEqual(meta["spent"]["usd"], round(n_threads * per_thread * 0.01, 4), places=4)


class TestCritiqueAndQuick(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)

    def test_critique_prompt_and_manifests(self):
        pfile = ROOT / "prompts" / "critique.md"
        self.assertTrue(pfile.is_file())
        raw = pfile.read_text()
        self.assertIn("{question}", raw)
        self.assertIn("{focus}", raw)
        self.assertIn("{context}", raw)
        self.assertIn("objection", raw)
        self.assertIn("direction", raw)
        self.assertNotIn("critique", team.NEEDS_SEARCH)

        expected_typical = {"gemini-api": 10, "claude": 60, "codex": 90, "agy": 150}
        provs = core.providers()
        for name, typ in expected_typical.items():
            self.assertIn("critique", provs[name]["operations"], name)
            self.assertEqual(provs[name]["typical_seconds"], typ, name)

        iid = workspace.new("Critique build test?", "quick", {"max_external_calls": 2, "max_usd": 1.0, "max_minutes": 10})
        built = team.build_prompt(iid, "critique", focus="My draft conclusion")
        self.assertIn("Critique build test?", built)
        self.assertIn("My draft conclusion", built)

    def test_quick_uses_different_fast_providers_and_respects_timeout(self):
        seen_calls = []
        lock = threading.Lock()

        def fake_call(manifest, prompt):
            with lock:
                seen_calls.append((manifest["name"], manifest["timeout"], prompt))
            if "plan an investigation" in prompt:
                payload = {
                    "claims": [{"text": "Search Japanese engineering blogs for benchmarks", "kind": "direction"}],
                    "directions": ["Check memory footprint under sustained load"],
                    "gaps": ["Production tail latency at p99"],
                    "notes": "blind angles",
                }
            else:
                payload = {
                    "claims": [{"text": "Draft ignores license change in v4; check commercial terms", "kind": "objection"}],
                    "directions": [],
                    "gaps": ["Exact v4 commercial license clause"],
                    "notes": "fast critique",
                }
            return {"ok": True, "text": json.dumps(payload), "usd": 0.01, "seconds": 0.05}

        with mock.patch.object(providers, "available", return_value=(True, "ok")), \
             mock.patch.object(providers, "call", side_effect=fake_call):
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["quick", "Which embedded KV store should we use?", "--draft", "Use ToolX v4", "--timeout", "60"])
            out = buf.getvalue()

        # With --timeout 60, only gemini-api (10s) and claude (60s) fit; agy (150s, prior 0.7) and codex (90s) do not.
        called_names = [n for n, _, _ in seen_calls]
        self.assertEqual(len(called_names), 2)
        self.assertEqual(set(called_names), {"gemini-api", "claude"})
        for _n, tmo, _p in seen_calls:
            self.assertEqual(tmo, 60)

        self.assertIn("leads to check yourself (not facts)", out)
        self.assertIn("directions:", out)
        self.assertIn("objections:", out)
        self.assertIn("slow searching provider is worth it", out.lower())
        self.assertIn('hunch ask harvest --background --focus "', out)

        iid = workspace.resolve(None)
        meta = workspace.meta(iid)
        self.assertEqual(meta["mode"], "quick")
        self.assertEqual(meta["budget"]["max_external_calls"], 2)
        self.assertEqual(meta["spent"]["external_calls"], 2)
        rds = workspace.rounds(iid)
        self.assertEqual({r["operation"] for r in rds}, {"expand", "critique"})

        # With --timeout 300, agy (150s, highest prior) becomes eligible, and gemini-api timeout caps at manifest 240.
        seen_calls.clear()
        with mock.patch.object(providers, "available", return_value=(True, "ok")), \
             mock.patch.object(providers, "call", side_effect=fake_call), \
             mock.patch("random.random", return_value=0.99):
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                cli.main(["quick", "Another distinct quick question?", "--timeout", "300"])
        by_prov = {n: tmo for n, tmo, _ in seen_calls}
        # Selection samples from posteriors (Thompson), so assert the properties, not a fixed pair.
        self.assertEqual(len(by_prov), 2)
        manifests = core.providers()
        for name, tmo in by_prov.items():
            self.assertEqual(tmo, min(int(manifests[name].get("timeout", 420)), 300))


class TestParallelExploreAndDecide(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)

    def test_explore_round2_runs_in_parallel_with_diverse_providers(self):
        round2_providers = []
        lock = threading.Lock()

        def fake_call(manifest, prompt):
            if "plan an investigation" in prompt:
                return {"ok": True, "text": json.dumps({
                    "claims": [{"text": f"Angle from {manifest['name']}", "kind": "direction"}],
                    "directions": ["Focus on practitioner failure modes"],
                    "gaps": ["unverified rate limit under burst"],
                }), "usd": 0.0, "seconds": 0.01}
            # Round 2: harvest and challenge each sleep 0.5 s
            time.sleep(0.5)
            with lock:
                round2_providers.append(manifest["name"])
            return {"ok": True, "text": json.dumps({
                "claims": [{"text": f"Round 2 finding by {manifest['name']} on burst limits", "kind": "fact"}],
                "directions": [], "gaps": [],
            }), "usd": 0.0, "seconds": 0.5}

        with mock.patch.object(providers, "available", return_value=(True, "ok")), \
             mock.patch.object(providers, "call", side_effect=fake_call):
            t0 = time.perf_counter()
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["explore", "How do teams handle webhook burst limits?", "--inline"])
            elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, 0.9, f"Expected parallel round 2 < 0.9s, took {elapsed:.2f}s")
        self.assertEqual(len(round2_providers), 2)
        self.assertEqual(len(set(round2_providers)), 2, f"Expected different providers, got {round2_providers}")

        iid = workspace.resolve(None)
        rds = workspace.rounds(iid)
        r2_ops = {r["operation"] for r in rds if r["round"] == 2}
        self.assertEqual(r2_ops, {"harvest", "challenge"})

    def test_decide_runs_harvest_and_challenge_in_parallel(self):
        parallel_provs = []
        lock = threading.Lock()

        def fake_call(manifest, prompt):
            if "Design the cheapest way" in prompt:
                return {"ok": True, "text": json.dumps({
                    "claims": [{"text": "Prototype 1-day benchmark on real workload", "kind": "experiment"}],
                    "directions": [], "gaps": [],
                }), "usd": 0.0, "seconds": 0.01}
            time.sleep(0.45)
            with lock:
                parallel_provs.append(manifest["name"])
            return {"ok": True, "text": json.dumps({
                "claims": [{"text": f"Decision finding from {manifest['name']}", "kind": "fact"}],
                "directions": [], "gaps": [],
            }), "usd": 0.0, "seconds": 0.45}

        with mock.patch.object(providers, "available", return_value=(True, "ok")), \
             mock.patch.object(providers, "call", side_effect=fake_call):
            t0 = time.perf_counter()
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["decide", "Postgres vs ClickHouse for analytics", "--options", "Postgres|ClickHouse", "--inline"])
            elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, 0.85, f"Expected parallel harvest+challenge < 0.85s, took {elapsed:.2f}s")
        self.assertEqual(len(parallel_provs), 2)
        self.assertEqual(len(set(parallel_provs)), 2)


class TestHookQuickReflex(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        # a user-written manifest counts as consent, so the hook sees one usable provider
        (pathlib.Path(self.d) / "providers").mkdir()
        (pathlib.Path(self.d) / "providers" / "t.toml").write_text('name = "t"\ndriver = "command"\nargv = ["sh"]\n')

    def test_effort_2_suggests_quick_when_team_allowed_and_effort_3_keeps_explore(self):
        code, out = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s",
                              "prompt": "compare the latest pricing plans of Vercel and Netlify"}, self.d)
        self.assertEqual(code, 0)
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Effort: level 2", ctx)
        self.assertIn('For a second mind in seconds, run `hunch quick "<question>" --draft "<your current answer in one line>"` (foreground, ~10–60 s) and check its leads yourself.', ctx)
        self.assertNotIn("hunch explore", ctx)

        # Restrict team in project policy -> no hunch quick nudge at level 2
        proj = tempfile.mkdtemp()
        (pathlib.Path(self.d) / "config.toml").write_text(
            f'[[policy.project]]\npath = "{proj}"\nexternal_providers = false\nanthropic_providers = false\n'
        )
        try:
            _, out_restricted = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": proj,
                                          "prompt": "compare the latest pricing plans of Vercel and Netlify"}, self.d)
            ctx_r = json.loads(out_restricted)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Effort: level 2", ctx_r)
            self.assertNotIn("hunch quick", ctx_r)
        finally:
            (pathlib.Path(self.d) / "config.toml").unlink(missing_ok=True)

        # Effort level 3 keeps explore and foreground / run_in_background note
        _, out3 = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s",
                            "prompt": "how are people finding opportunities in developer tools nowadays"}, self.d)
        ctx3 = json.loads(out3)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Effort: level 3", ctx3)
        self.assertIn("hunch explore", ctx3)
        self.assertIn("not with run_in_background", ctx3)
        self.assertNotIn("hunch quick", ctx3)


if __name__ == "__main__":
    unittest.main()

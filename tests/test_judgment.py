import io, json, os, pathlib, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1] / "plugin"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
os.environ.pop("CLAUDE_PLUGIN_DATA", None)
from hunch import cli, core, detector, evidence, judgment, team, workspace  # noqa: E402

HOOK = ROOT / "scripts" / "hook.py"
WAKE = ROOT / "scripts" / "wake.py"


def run_hook(payload, data_dir):
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(ROOT), "CLAUDE_PLUGIN_DATA": data_dir, "HUNCH_DATA": data_dir}
    p = subprocess.run([sys.executable, "-I", str(HOOK)],
                       input=payload if isinstance(payload, str) else json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=10)
    return p.returncode, p.stdout.strip()


def write_transcript(dirpath, rows, name="transcript.jsonl"):
    p = pathlib.Path(dirpath) / name
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    return str(p)


class DesignOperation(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)

    def test_design_prompt_and_providers(self):
        prompt_file = ROOT / "prompts" / "design.md"
        self.assertTrue(prompt_file.is_file())
        raw = prompt_file.read_text()
        self.assertIn("{question}", raw)
        self.assertIn("{context}", raw)
        self.assertIn("experiment", raw)
        self.assertNotIn("design", team.NEEDS_SEARCH)

        provs = core.providers()
        for name in ("agy", "claude", "gemini-api", "codex"):
            self.assertIn("design", provs[name]["operations"], name)

        iid = workspace.new("Should we build or buy auth?", "decide", {"max_external_calls": 4, "max_usd": 1.0, "max_minutes": 10})
        built = team.build_prompt(iid, "design")
        self.assertIn("Should we build or buy auth?", built)
        self.assertIn("experiment", built)


class DecideCLI(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        # a user-written manifest counts as consent: one usable provider
        os.makedirs(os.path.join(self.d, "providers"), exist_ok=True)
        with open(os.path.join(self.d, "providers", "t.toml"), "w") as fh:
            fh.write('name = "t"\ndriver = "command"\nargv = ["sh"]\n')

    def test_ask_design_parses_and_decide_starts_background_job(self):
        iid = workspace.new("Test q", "decide", {"max_external_calls": 3, "max_usd": 1.0, "max_minutes": 10})
        with mock.patch.object(team, "run", return_value={"ok": True, "round": 1, "spent": {"external_calls": 1}, "results": []}) as mrun:
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["ask", "design", "--inv", iid])
            mrun.assert_called_once()
            self.assertEqual(mrun.call_args[0][1], "design")

        dummy_proc = mock.Mock(pid=43210)
        with mock.patch("subprocess.Popen", return_value=dummy_proc) as mpopen:
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["decide", "Postgres vs DynamoDB", "--options", "Postgres|DynamoDB", "--calls", "4"])
            out = buf.getvalue()
            self.assertIn("started background job ", out)
            argv = mpopen.call_args[0][0]
            self.assertIn("decide", argv)
            self.assertIn("--inline", argv)
            self.assertIn("Postgres|DynamoDB", argv)
            jobs = list((pathlib.Path(self.d) / "jobs").glob("*.json"))
            self.assertEqual(len(jobs), 1)
            j = json.loads(jobs[0].read_text())
            self.assertEqual(j["status"], "running")
            self.assertEqual(j["operation"], "decide")

    def test_decide_inline_steps_and_conditional_resolve(self):
        calls = []

        def fake_run(iid, op, provider="auto", **kw):
            calls.append((op, kw))
            workspace.add_claims(iid, [{"text": f"claim from {op}"}], "agy", op, len(calls))
            return {"ok": True, "round": len(calls), "results": [{"provider": "agy", "ok": True, "new": 1}]}

        with mock.patch.object(team, "run", side_effect=fake_run), \
             mock.patch.object(evidence, "verify_claims", return_value={}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["decide", "Pick queue", "--options", "SQS|Kafka", "--inline", "--job", "job-nodisp"])
            self.assertEqual([op for op, _ in calls], ["harvest", "challenge", "design"])
            self.assertEqual(calls[0][1]["focus"], "decisive facts and base rates for: SQS|Kafka")
            j = json.loads((pathlib.Path(self.d) / "jobs" / "job-nodisp.json").read_text())
            self.assertEqual(j["status"], "done")
            self.assertEqual(workspace.meta(j["inv"])["mode"], "decide")

        calls.clear()

        def fake_run_disputed(iid, op, provider="auto", **kw):
            calls.append((op, kw))
            res = workspace.add_claims(iid, [{"text": f"disputed claim in {op}"}], "agy", op, len(calls))
            if op == "challenge" and res["added"]:
                workspace.mark(iid, res["added"][0]["id"], status="disputed", dissent="conflicting benchmark")
            return {"ok": True, "round": len(calls), "results": [{"provider": "agy", "ok": True, "new": 1}]}

        with mock.patch.object(team, "run", side_effect=fake_run_disputed), \
             mock.patch.object(evidence, "verify_claims", return_value={}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["decide", "Pick message broker", "--inline", "--job", "job-disp"])
            self.assertEqual([op for op, _ in calls], ["harvest", "challenge", "resolve", "design"])

    def test_crash_marks_job_failed_in_decide_and_explore(self):
        for subcmd in ("decide", "explore"):
            jid = f"crash-{subcmd}"
            jf = pathlib.Path(self.d) / "jobs" / f"{jid}.json"
            jf.parent.mkdir(parents=True, exist_ok=True)
            jf.write_text(json.dumps({"job": jid, "operation": subcmd, "status": "running"}))
            with mock.patch.object(team, "run", side_effect=RuntimeError(f"{subcmd} boom")):
                with self.assertRaises(RuntimeError):
                    cli.main([subcmd, f"Some question for {subcmd}", "--inline", "--job", jid])
            j = json.loads(jf.read_text())
            self.assertEqual(j["status"], "failed")
            self.assertIn(f"{subcmd} boom", j["summary"])

    def test_wake_handles_hunch_decide(self):
        jobs = pathlib.Path(self.d) / "jobs"
        jobs.mkdir(exist_ok=True)
        (jobs / "20261202-130000-0002.json").write_text(
            json.dumps({"job": "20261202-130000-0002", "status": "done", "inv": "20261202-130000-abcd", "summary": "decide done"})
        )
        env = {**os.environ, "HUNCH_DATA": self.d}
        p = subprocess.run(
            [sys.executable, "-I", str(WAKE)], capture_output=True, text=True, env=env, timeout=15,
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": 'hunch decide "X vs Y"'},
                              "tool_response": {"stdout": "started background job 20261202-130000-0002 (decision analysis)."}}),
        )
        self.assertEqual(p.returncode, 2)
        self.assertIn("decide done", p.stderr)


class EffortLadder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def test_effort_levels_0_to_4(self):
        for p in ["só responde o que acha", "responda sem pesquisar", "just answer from memory", "don't search", "no need to search"]:
            self.assertEqual(detector.effort_level(p, 8, True), 0, p)
        self.assertEqual(detector.effort_level("is this a known bug in pydantic?", 4, False), 1)
        self.assertEqual(detector.effort_level("which is the best library for PDFs today?", 5, False), 2)
        self.assertEqual(detector.effort_level("map out opportunities in developer tools", 4, True), 3)
        self.assertEqual(detector.effort_level("what are people using nowadays for RAG?", 7, False), 3)
        for p in ["pesquisa a fundo sobre isso", "quero uma pesquisa completa", "do a deep dive on billing",
                  "thorough comparison", "explain in depth", "investigação completa sobre opções"]:
            self.assertEqual(detector.effort_level(p, 3, False), 4, p)

    def test_hook_effort_injection_and_opt_out(self):
        _c, out = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s",
                            "prompt": "qual a versão mais recente do Next.js? sem pesquisar, só responde"}, self.d)
        self.assertEqual(out, "")
        ev = json.loads((pathlib.Path(self.d) / "events.jsonl").read_text().splitlines()[-1])
        self.assertEqual(ev["effort"], 0)
        self.assertFalse(ev["fired"])

        _c, out = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s",
                            "prompt": "do a deep dive into how teams price AI SaaS nowadays and write a relatório"}, self.d)
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Effort: level 4", ctx)
        self.assertIn("report only if the user asked for one", ctx)
        ev = json.loads((pathlib.Path(self.d) / "events.jsonl").read_text().splitlines()[-1])
        self.assertEqual(ev["effort"], 4)


class RecommendationAndStopHook(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        # a user-written manifest counts as consent: one usable provider
        os.makedirs(os.path.join(self.d, "providers"), exist_ok=True)
        with open(os.path.join(self.d, "providers", "t.toml"), "w") as fh:
            fh.write('name = "t"\ndriver = "command"\nargv = ["sh"]\n')

    def test_recommendation_en_and_pt(self):
        positives = [
            "I recommend migrating the main database to DynamoDB in production; it costs about $400/month.",
            "I'd go with Vendor B before signing the annual contract.",
            "You should hire a senior engineer or invest in managed hosting.",
            "My recommendation is to get legal counsel because this change is irreversible.",
            "Recomendo migrar para o plano empresarial de R$ 800 em produção.",
            "Eu iria de Postgres; não vale a pena reescrever o sistema agora.",
            "A melhor opção é cuidar da saúde antes de pedir demissão.",
            "Go with Stripe for lower contract price in US$ 200.",
        ]
        for t in positives:
            ok, sigs = judgment.recommendation(t)
            self.assertTrue(ok, f"expected True for: {t} (got {sigs})")

        negatives = [
            "You should rename this variable and update the unit test.",
            "I recommend extracting this loop into a helper method.",
            "Recomendo separar essa função em dois métodos menores.",
            "Escolha um nome mais descritivo para o argumento local.",
            "The production migration cost $12,000 and required a legal contract.",
            "O preço em produção subiu para R$ 500 no novo contrato anual.",
        ]
        for t in negatives:
            ok, sigs = judgment.recommendation(t)
            self.assertFalse(ok, f"expected False for: {t} (got {sigs})")

    def test_researched_this_turn(self):
        self.assertTrue(judgment.researched_this_turn(str(pathlib.Path(self.d) / "missing.jsonl")))
        garbled = pathlib.Path(self.d) / "bad.jsonl"
        garbled.write_text("not json at all\n{{{")
        self.assertTrue(judgment.researched_this_turn(str(garbled)))

        tp = write_transcript(self.d, [
            {"role": "user", "content": "Should we migrate to service X?"},
            {"role": "assistant", "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "git status"}}]},
            {"role": "user", "content": [{"type": "tool_result", "content": "clean"}]},
            {"role": "assistant", "content": "I recommend migrating to X, price is $99."},
        ])
        self.assertFalse(judgment.researched_this_turn(tp))

        # Research in an earlier turn does not count for a new real user question.
        tp_old = write_transcript(self.d, [
            {"role": "user", "content": "Check X"},
            {"role": "assistant", "content": [{"type": "tool_use", "name": "WebSearch", "input": {"query": "X pricing"}}]},
            {"role": "user", "content": [{"type": "tool_result", "content": "results"}]},
            {"role": "assistant", "content": "Checked."},
            {"role": "user", "content": "Now should we migrate to Y in production?"},
            {"role": "assistant", "content": "I recommend migrating to Y ($500)."},
        ])
        self.assertFalse(judgment.researched_this_turn(tp_old))

        for tool_block in [
            {"type": "tool_use", "name": "WebSearch", "input": {"query": "Y pricing"}},
            {"type": "tool_use", "name": "WebFetch", "input": {"url": "https://example.com"}},
            {"type": "tool_use", "name": "mcp__plugin_hunch_parallel-search__web_search", "input": {"objective": "Y"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": 'hunch decide "X vs Y"'}},
        ]:
            tp_ok = write_transcript(self.d, [
                {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Should we buy Y?"}]}},
                {"type": "assistant", "message": {"role": "assistant", "content": [tool_block]}},
                {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
                {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Go with Y ($50)."}]}},
            ])
            self.assertTrue(judgment.researched_this_turn(tp_ok), str(tool_block))

    def test_stop_hook_end_to_end(self):
        msg = "I recommend migrating to Vendor Z in production; the contract costs $600/month."
        tp_unresearched = write_transcript(self.d, [
            {"role": "user", "content": "Which vendor should we pick?"},
            {"role": "assistant", "content": msg},
        ], name="unresearched.jsonl")
        tp_researched = write_transcript(self.d, [
            {"role": "user", "content": "Which vendor should we pick?"},
            {"role": "assistant", "content": [{"type": "tool_use", "name": "WebSearch", "input": {"query": "Vendor Z pricing"}}]},
            {"role": "user", "content": [{"type": "tool_result", "content": "pricing page"}]},
            {"role": "assistant", "content": msg},
        ], name="researched.jsonl")

        # Does not block when research happened this turn.
        code, out = run_hook({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": tp_researched,
                              "last_assistant_message": msg}, self.d)
        self.assertEqual((code, out), (0, ""))

        # Does not block when stop_hook_active is true.
        code, out = run_hook({"hook_event_name": "Stop", "session_id": "s1", "stop_hook_active": True,
                              "transcript_path": tp_unresearched, "last_assistant_message": msg}, self.d)
        self.assertEqual((code, out), (0, ""))

        # Blocks unresearched consequential recommendation (also reading text from transcript when omitted).
        code, out1 = run_hook({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": tp_unresearched}, self.d)
        self.assertEqual(code, 0)
        d1 = json.loads(out1)
        self.assertEqual(d1["decision"], "block")
        self.assertIn("hunch decide", d1["reason"])

        # Event log contains no text excerpts.
        events_raw = (pathlib.Path(self.d) / "events.jsonl").read_text()
        self.assertNotIn("Vendor Z", events_raw)

        # Second time in same session still allowed (max_per_session = 2), third time suppressed.
        _c, out2 = run_hook({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": tp_unresearched,
                             "last_assistant_message": msg}, self.d)
        self.assertEqual(json.loads(out2)["decision"], "block")
        _c, out3 = run_hook({"hook_event_name": "Stop", "session_id": "s1", "transcript_path": tp_unresearched,
                             "last_assistant_message": msg}, self.d)
        self.assertEqual(out3, "")


if __name__ == "__main__":
    unittest.main()


class DecisionQuestion(unittest.TestCase):
    def test_question_makes_answer_a_recommendation(self):
        from hunch import judgment
        ans = "Vale, mas só em nichos: a cauda longa fatura pouco e a comissão pesa."
        self.assertFalse(judgment.recommendation(ans)[0])
        self.assertTrue(judgment.recommendation(ans, "Vale a pena fazer um app para o Atlassian Marketplace?")[0])
        self.assertTrue(judgment.recommendation("Brevo: free plan covers 300/day.", "Which email provider should I use?")[0])
        self.assertFalse(judgment.recommendation("Rename it to fetch_user.", "should I rename this function?")[0])

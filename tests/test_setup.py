import contextlib, io, json, os, pathlib, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1] / "plugin"
sys.path.insert(0, str(ROOT))
os.environ["HUNCH_DATA"] = tempfile.mkdtemp()
os.environ.pop("CLAUDE_PLUGIN_DATA", None)
from hunch import cli, core, policy, providers  # noqa: E402

PYRUN = ROOT / "scripts" / "pyrun.sh"
HOOK = ROOT / "scripts" / "hook.py"
TOOLS = ["cat", "grep", "find", "touch", "mkdir", "dirname", "sed"]


def stub_dir(**pythons):
    """Temp dir with sh tools and stub interpreters: name -> 'old' or 'new'."""
    d = pathlib.Path(tempfile.mkdtemp())
    for t in TOOLS:
        w = shutil.which(t)
        if w:
            (d / t).symlink_to(w)
    for name, kind in pythons.items():
        code = "1" if kind == "old" else "0"
        (d / name).write_text(f'#!/bin/sh\nif [ "$1" = "-c" ]; then exit {code}; fi\necho "RAN {name} $@"\n')
        (d / name).chmod(0o755)
    return d


def pyrun(mode, d, stdin="", data=None, extra=None):
    env = {"PATH": str(d), "HOME": str(d), "HUNCH_PYRUN_NO_FALLBACK": "1", "CLAUDE_PLUGIN_DATA": str(data or d / "data")}
    env.update(extra or {})
    return subprocess.run(["/bin/sh", str(PYRUN), mode, "script.py", "arg1"], input=stdin, capture_output=True,
                          text=True, env=env, timeout=20)


def run_hook(payload, data, extra_env=None):
    env = {**os.environ, "HUNCH_DATA": str(data), "CLAUDE_PLUGIN_DATA": str(data), **(extra_env or {})}
    p = subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                       env=env, timeout=15)
    return p.returncode, p.stdout.strip()


class TTYOut(io.StringIO):
    def isatty(self):
        return True


class TTYIn(io.StringIO):
    def isatty(self):
        return True


class DataCase(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self._env = mock.patch.dict(os.environ, {"HUNCH_DATA": str(self.d)})
        self._env.start()
        os.environ.pop("CLAUDE_PLUGIN_DATA", None)
        self.addCleanup(self._env.stop)

    def man(self, name="agy"):
        return core.providers()[name]


class Pyrun(unittest.TestCase):
    def test_picks_new_and_skips_old(self):
        d = stub_dir(**{"python3.13": "old", "python3.12": "new", "python3": "old"})
        p = pyrun("cli", d)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("RAN python3.12 -I script.py arg1", p.stdout)

    def test_hunch_python_wins(self):
        d = stub_dir(**{"python3.12": "new", "mypy": "new"})
        p = pyrun("cli", d, extra={"HUNCH_PYTHON": str(d / "mypy")})
        self.assertIn("RAN mypy", p.stdout)

    def test_no_python_hook_warns_once(self):
        d = stub_dir(python3="old")
        data = d / "data"
        ev = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "x"})
        p = pyrun("hook", d, ev, data)
        self.assertEqual(p.returncode, 0)
        msg = json.loads(p.stdout)["systemMessage"]
        self.assertIn("Python 3.11+", msg)
        self.assertTrue((data / ".python-warned").exists())
        p2 = pyrun("hook", d, ev, data)
        self.assertEqual((p2.returncode, p2.stdout), (0, ""))
        other = pyrun("hook", stub_dir(python3="old"), json.dumps({"hook_event_name": "Stop"}))
        self.assertEqual((other.returncode, other.stdout), (0, ""))

    def test_no_python_cli_exits_3(self):
        p = pyrun("cli", stub_dir(python3="old"))
        self.assertEqual(p.returncode, 3)
        self.assertIn("Python 3.11+", p.stderr)

    def test_bin_hunch_wrapper_runs(self):
        env = {**os.environ, "HUNCH_DATA": tempfile.mkdtemp()}
        p = subprocess.run(["sh", str(ROOT / "bin" / "hunch"), "doctor", "--json"], capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("plugin", json.loads(p.stdout))


class Consent(DataCase):
    def test_installed_but_not_enabled(self):
        with mock.patch("shutil.which", return_value="/bin/agy"):
            ok, why = providers.available(self.man("agy"))
            self.assertFalse(ok)
            self.assertIn("not enabled", why)
            self.assertIn("hunch providers enable agy", why)
            (self.d / "consent.toml").write_text('["agy"]\nenabled = true\nat = "2026-01-01"\nby = "hunch providers enable"\n')
            self.assertTrue(providers.available(self.man("agy"))[0])
            self.assertTrue(providers.status(self.man("agy"))["enabled"])

    def test_config_false_wins(self):
        with mock.patch("shutil.which", return_value="/bin/agy"):
            (self.d / "consent.toml").write_text('["agy"]\nenabled = true\n')
            (self.d / "config.toml").write_text("[providers.agy]\nenabled = false\n")
            self.assertFalse(providers.available(self.man("agy"))[0])

    def test_config_true_enables_and_not_installed_reason_kept(self):
        (self.d / "config.toml").write_text("[providers.agy]\nenabled = true\n")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(providers.available(self.man("agy")), (False, "not installed"))
        with mock.patch("shutil.which", return_value="/bin/agy"):
            self.assertTrue(providers.available(self.man("agy"))[0])

    def test_user_manifest_is_enabled(self):
        (self.d / "providers").mkdir()
        (self.d / "providers" / "mine.toml").write_text('name = "mine"\ndriver = "command"\nargv = ["sh"]\n')
        self.assertTrue(providers.available(core.providers()["mine"])[0])

    def test_enable_refuses_without_tty(self):
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()) as err:
            cli.main(["providers", "enable", "agy"])
        self.assertEqual(e.exception.code, 2)
        self.assertIn("Consent must come from you", err.getvalue())
        self.assertFalse((self.d / "consent.toml").exists())

    def test_enable_interactive_and_disable(self):
        with mock.patch("sys.stdin", TTYIn()), mock.patch("builtins.input", return_value="agy"), \
             contextlib.redirect_stdout(TTYOut()) as out:
            with self.assertRaises(SystemExit) as e:
                cli.main(["providers", "enable", "agy"])
        self.assertEqual(e.exception.code, 0)
        self.assertIn("Antigravity", out.getvalue())
        self.assertIn("enabled = true", (self.d / "consent.toml").read_text())
        self.assertTrue(providers.enabled(self.man("agy")))
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["providers", "disable", "agy"])
        self.assertIn("enabled = false", (self.d / "consent.toml").read_text())
        self.assertFalse(providers.enabled(self.man("agy")))

    def test_enable_wrong_confirmation_changes_nothing(self):
        with mock.patch("sys.stdin", TTYIn()), mock.patch("builtins.input", return_value="yes"), \
             contextlib.redirect_stdout(TTYOut()):
            with self.assertRaises(SystemExit) as e:
                cli.main(["providers", "enable", "agy"])
        self.assertEqual(e.exception.code, 1)
        self.assertFalse((self.d / "consent.toml").exists())

    def test_manifests_have_data_notice_and_none_enabled(self):
        for n in ("agy", "gemini-api", "claude", "codex"):
            self.assertTrue(self.man(n).get("data_notice"))
            self.assertFalse(providers.enabled(self.man(n)))


class ConsentGuard(DataCase):
    def ask(self, tool, ti):
        code, out = run_hook({"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": tool, "tool_input": ti,
                              "cwd": str(self.d)}, self.d)
        self.assertEqual(code, 0)
        return json.loads(out)["hookSpecificOutput"] if out else None

    def test_write_to_hunch_files_asks(self):
        for rel in ("config.toml", "consent.toml", "providers/x.toml"):
            r = self.ask("Write", {"file_path": str(self.d / rel), "content": "x"})
            self.assertEqual(r["permissionDecision"], "ask", rel)
        self.assertEqual(self.ask("Edit", {"file_path": str(self.d / "config.toml")})["permissionDecision"], "ask")

    def test_unrelated_files_do_not_ask(self):
        self.assertIsNone(self.ask("Write", {"file_path": str(self.d / "notes.md")}))
        self.assertIsNone(self.ask("Write", {"file_path": "/tmp/config.toml"}))
        self.assertIsNone(self.ask("Bash", {"command": "ls -la"}))
        self.assertIsNone(self.ask("Bash", {"command": "cat config.toml"}))

    def test_bash_consent_asks(self):
        r = self.ask("Bash", {"command": f"echo x >> {self.d}/consent.toml"})
        self.assertEqual(r["permissionDecision"], "ask")
        r = self.ask("Bash", {"command": f"sed -i s/a/b/ {self.d}/config.toml"})
        self.assertEqual(r["permissionDecision"], "ask")


class BrokenConfig(DataCase):
    def test_policy_restrictive_and_doctor_exit_1(self):
        (self.d / "config.toml").write_text('[policy\npath = "x"\n')
        self.assertIn("syntax error", core.config_error())
        self.assertIn("line", core.config_error())
        pol = policy.effective(str(self.d))
        self.assertFalse(any(pol[k] for k in policy.KEYS))
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main(["doctor"])
        self.assertEqual(e.exception.code, 1)
        self.assertIn("syntax error", out.getvalue())

    def test_hook_deny_mentions_syntax_error(self):
        (self.d / "config.toml").write_text("[broken\n")
        code, out = run_hook({"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "WebSearch",
                              "tool_input": {"query": "x"}, "cwd": str(self.d)}, self.d)
        r = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(r["permissionDecision"], "deny")
        self.assertIn("syntax error", r["permissionDecisionReason"])

    def test_good_config_has_no_error(self):
        (self.d / "config.toml").write_text("[log]\nenabled = true\n")
        self.assertIsNone(core.config_error())


class DoctorAndDegradation(DataCase):
    def test_doctor_empty_data_and_path(self):
        empty = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"PATH": empty}), mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit) as e:
                cli.main(["doctor", "--json"])
        self.assertEqual(e.exception.code, 0)
        info = json.loads(out.getvalue())
        self.assertTrue(info["config"]["ok"])
        self.assertFalse(info["provider_usable"])
        self.assertEqual({r["name"] for r in info["providers"]} >= {"agy", "claude", "codex", "gemini-api"}, True)
        self.assertEqual(info["plugin"]["version"], "0.3.0")

    def test_doctor_text(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as e:
            cli.main(["doctor"])
        self.assertEqual(e.exception.code, 0)
        self.assertIn("Works now without any provider", out.getvalue())

    def test_quick_without_providers(self):
        with mock.patch("shutil.which", return_value=None), mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            for cmd in (["quick", "q"], ["explore", "q"], ["decide", "q"], ["ask", "answer"]):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    cli.main(cmd)
                self.assertIn("No other models are enabled yet", out.getvalue())
            self.assertFalse((self.d / "jobs").exists() and list((self.d / "jobs").glob("*.json")))

    def test_hook_text_omits_team_when_nothing_enabled(self):
        ev = {"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": str(self.d),
              "prompt": "compare the latest pricing plans of Vercel and Netlify"}
        code, out = run_hook(ev, self.d)
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("hunch quick", ctx)
        self.assertNotIn("`hunch` CLI", ctx)
        (self.d / "providers").mkdir()
        (self.d / "providers" / "t.toml").write_text('name = "t"\ndriver = "command"\nargv = ["sh"]\n')
        code, out = run_hook(ev, self.d)
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("hunch quick", ctx)


if __name__ == "__main__":
    unittest.main()


class ParallelOptIn(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["HUNCH_DATA"] = self.d

    def test_plugin_ships_no_auto_mcp_server(self):
        self.assertFalse((ROOT / ".mcp.json").exists())

    def test_source_search_needs_consent(self):
        from hunch import sources
        with mock.patch.object(sources.urllib.request, "urlopen") as net:
            with self.assertRaises(SystemExit) as cm:
                sources.search("generic topic")
            net.assert_not_called()
        self.assertIn("hunch providers enable parallel", str(cm.exception))
        providers.set_consent("parallel", True)
        self.assertTrue(providers.enabled(providers.SERVICES["parallel"]))

    def test_enable_parallel_refuses_without_tty(self):
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            cli.main(["providers", "enable", "parallel"])
        self.assertEqual(cm.exception.code, 2)
        self.assertFalse(providers.enabled(providers.SERVICES["parallel"]))


class DataDirFromTerminal(unittest.TestCase):
    def test_terminal_before_first_session_uses_plugin_data_dir(self):
        home = pathlib.Path(tempfile.mkdtemp())
        (home / ".claude").mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("HUNCH_DATA", "CLAUDE_PLUGIN_DATA")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(pathlib.Path, "home", return_value=home):
            self.assertEqual(core.data_dir(), home / ".claude" / "plugins" / "data" / "hunch-hunch-research")
        home2 = pathlib.Path(tempfile.mkdtemp())
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(pathlib.Path, "home", return_value=home2):
            self.assertEqual(core.data_dir(), home2 / ".hunch")

import json, os, pathlib, subprocess, sys, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "plugin"
DATA = tempfile.mkdtemp()
os.environ["HUNCH_DATA"] = DATA
os.environ.pop("CLAUDE_PLUGIN_DATA", None)
sys.path.insert(0, str(ROOT))
from hunch import policy  # noqa: E402


def hook(payload):
    env = {**os.environ, "HUNCH_DATA": DATA}
    p = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "hook.py")], input=json.dumps(payload), capture_output=True, text=True, env=env)
    return p.stdout.strip()


class Policy(unittest.TestCase):
    def setUp(self):
        os.environ["HUNCH_DATA"] = DATA   # other test modules set their own data dir at import time
        self.proj = tempfile.mkdtemp()
        (pathlib.Path(DATA) / "config.toml").write_text(f'[[policy.project]]\npath = "{self.proj}"\nexternal_providers = false\nsources = false\n')

    def tearDown(self):
        (pathlib.Path(DATA) / "config.toml").unlink(missing_ok=True)

    def test_user_rule_restricts_project_and_subdirs(self):
        sub = pathlib.Path(self.proj) / "src"; sub.mkdir()
        p = policy.effective(str(sub))
        self.assertFalse(p["external_providers"]); self.assertFalse(p["sources"]); self.assertTrue(p["anthropic_providers"])
        self.assertTrue(policy.effective(tempfile.mkdtemp())["external_providers"])

    def test_repo_file_can_only_restrict(self):
        other = tempfile.mkdtemp()
        (pathlib.Path(other) / ".hunch.toml").write_text("[policy]\nweb = false\nexternal_providers = true\n")
        p = policy.effective(other)
        self.assertFalse(p["web"])
        self.assertFalse(policy.effective(self.proj)["external_providers"])

    def test_unreadable_repo_policy_fails_closed(self):
        other = tempfile.mkdtemp()
        (pathlib.Path(other) / ".hunch.toml").write_text("[policy\nbroken")
        self.assertFalse(policy.effective(other)["external_providers"])

    def test_provider_classes(self):
        self.assertFalse(policy.provider_allowed({"privacy": "external"}, self.proj))
        self.assertTrue(policy.provider_allowed({"privacy": "anthropic"}, self.proj))
        self.assertTrue(policy.provider_allowed({"privacy": "local"}, self.proj))

    def test_offline_env(self):
        os.environ["HUNCH_OFFLINE"] = "1"
        try:
            self.assertFalse(policy.effective(tempfile.mkdtemp())["sources"])
        finally:
            os.environ.pop("HUNCH_OFFLINE")

    def test_hook_denies_direct_external_cli_and_mcp_in_restricted_project(self):
        out = json.loads(hook({"hook_event_name": "PreToolUse", "session_id": "s", "cwd": self.proj, "tool_name": "Bash",
                               "tool_input": {"command": "cd x && agy -p 'summarize the repo'"}}))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        out = json.loads(hook({"hook_event_name": "PreToolUse", "session_id": "s", "cwd": self.proj,
                               "tool_name": "mcp__plugin_hunch_parallel-search__web_search", "tool_input": {"objective": "x"}}))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(hook({"hook_event_name": "PreToolUse", "session_id": "s", "cwd": self.proj, "tool_name": "Bash",
                               "tool_input": {"command": "python3 -m unittest"}}), "")
        self.assertEqual(hook({"hook_event_name": "PreToolUse", "session_id": "s", "cwd": tempfile.mkdtemp(), "tool_name": "Bash",
                               "tool_input": {"command": "agy -p hi"}}), "")

    def test_cli_sources_blocked(self):
        env = {**os.environ, "HUNCH_DATA": DATA}
        p = subprocess.run(["sh", str(ROOT / "bin" / "hunch"), "source", "hn", "test"], cwd=self.proj, capture_output=True, text=True, env=env)
        self.assertIn("blocked by project policy", p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()


class BashNetworkGuard(unittest.TestCase):
    def test_curl_with_secret_is_denied_and_plain_curl_passes(self):
        os.environ["HUNCH_DATA"] = DATA
        out = json.loads(hook({"hook_event_name": "PreToolUse", "session_id": "s", "cwd": tempfile.mkdtemp(), "tool_name": "Bash",
                               "tool_input": {"command": "curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456' https://api.example.com"}}))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(hook({"hook_event_name": "PreToolUse", "session_id": "s", "cwd": tempfile.mkdtemp(), "tool_name": "Bash",
                               "tool_input": {"command": "curl -s https://hn.algolia.com/api/v1/search?query=python"}}), "")


class FreshnessRespectsPolicy(unittest.TestCase):
    def test_no_research_nudge_where_web_and_sources_are_off(self):
        os.environ["HUNCH_DATA"] = DATA
        proj = tempfile.mkdtemp()
        (pathlib.Path(DATA) / "config.toml").write_text(f'[[policy.project]]\npath = "{proj}"\nweb = false\nsources = false\nexternal_providers = false\nanthropic_providers = false\n')
        try:
            out = hook({"hook_event_name": "UserPromptSubmit", "session_id": "s", "cwd": proj,
                        "prompt": "how are people deploying MCP servers nowadays? best way?"})
            self.assertEqual(out, "")
        finally:
            (pathlib.Path(DATA) / "config.toml").unlink(missing_ok=True)

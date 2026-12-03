"""Run external tools in isolation: no shell, minimal environment, private temp dir, timeout, capped output.

The output is returned as text to be parsed as DATA. It is never executed and never used to change
configuration, permissions or budgets.
"""
import os, subprocess, tempfile, time

BASE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "USER", "TMPDIR")


def run(argv: list, stdin_text: str = "", timeout: int = 300, env_keep: tuple = (), max_out: int = 400_000) -> dict:
    env = {k: os.environ[k] for k in BASE_ENV + tuple(env_keep) if k in os.environ}
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="hunch-") as cwd:
        try:
            p = subprocess.run(argv, input=stdin_text, capture_output=True, text=True, cwd=cwd, env=env,
                               timeout=timeout, shell=False)
            out, err, code = p.stdout[:max_out], p.stderr[-8000:], p.returncode
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or "")[:max_out] if isinstance(e.stdout, str) else ""
            err, code = f"timeout after {timeout}s", 124
        except FileNotFoundError as e:
            out, err, code = "", f"not found: {e}", 127
    return {"stdout": out, "stderr": err, "code": code, "seconds": round(time.time() - t0, 1)}

#!/usr/bin/env python3
"""Explicit user feedback and quiet mode. Called only by the plugin's slash commands (a user action).

  feedback.py DATA_DIR hit|wrong|miss [note]   -> appends to feedback.jsonl
  feedback.py DATA_DIR quiet [minutes|off]      -> sets quiet mode (default 120 minutes)
  feedback.py DATA_DIR status                   -> short summary of recent activity
"""
import json, pathlib, sys, time


def main() -> None:
    if len(sys.argv) < 3:
        print("usage: feedback.py DATA_DIR hit|wrong|miss|quiet|status [arg]")
        return
    d = pathlib.Path(sys.argv[1]); d.mkdir(parents=True, exist_ok=True)
    cmd, arg = sys.argv[2], " ".join(sys.argv[3:]).strip()
    if cmd in ("hit", "wrong", "miss"):
        rec = {"ts": round(time.time(), 3), "kind": cmd, "note": arg[:500]}
        try:
            with open(d / "events.jsonl") as ef:
                armed = [json.loads(l) for l in ef if '"arm"' in l]
            if armed and armed[-1].get("arm") in ("full", "minimal"):
                rec["arm"] = armed[-1]["arm"]
        except (OSError, ValueError):
            pass
        with open(d / "feedback.jsonl", "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        labels = {"hit": "useful intervention", "wrong": "unnecessary or wrong intervention",
                  "miss": "missed research (false negative)"}
        print(f"Recorded: {labels[cmd]}.")
    elif cmd == "quiet":
        st_p = d / "state.json"
        try:
            st = json.loads(st_p.read_text())
        except (OSError, ValueError):
            st = {}
        if arg == "off":
            st["quiet_until"] = 0
            print("Quiet mode off.")
        else:
            minutes = int(arg) if arg.isdigit() else 120
            st["quiet_until"] = time.time() + minutes * 60
            print(f"Reflexes quiet for {minutes} minutes.")
        st_p.write_text(json.dumps(st))
    elif cmd == "status":
        ev = []
        try:
            ev = [json.loads(l) for l in open(d / "events.jsonl")][-500:]
        except OSError:
            pass
        fr = [e for e in ev if e.get("reflex") == "freshness"]
        ac = [e for e in ev if e.get("reflex") == "access"]
        print(f"Last {len(ev)} events: freshness fired {sum(e['fired'] for e in fr)}/{len(fr)} prompts; "
              f"access fired {sum(e['fired'] for e in ac)}/{len(ac)} failures.")
    else:
        print(f"unknown command: {cmd}")


if __name__ == "__main__":
    main()

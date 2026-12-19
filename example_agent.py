"""Run next to YGOAgentCLI.exe. No arguments = an offline protocol check."""
import json
from pathlib import Path
import subprocess
import sys


def decide(request: dict, cards: dict) -> dict:
    """Replace this function with your policy. IDs are local to this request."""
    prompt = request["prompt"]
    actions = prompt["actions"]
    priorities = ("pass", "no", "finish", "summon", "attack", "battle_phase", "end", "main2")
    for kind in priorities:
        choices = [a for a in actions if a["kind"] == kind]
        if kind == "summon":
            choices = [a for a in choices if 1 <= cards.get(str(a["card"]), {}).get("level", 0) <= 4]
        if choices:
            action = max(choices, key=lambda a: cards.get(str(a["card"]), {}).get("atk", 0))
            picks = [action["id"]]
            break
    else:
        picks = [a["id"] for a in actions if a["kind"] not in ("unselect", "cancel")][:prompt["minimum"]]
        if len(picks) < prompt["minimum"]:
            picks = [next(a["id"] for a in actions if a["kind"] == "cancel")]
    return {"request_id": prompt["request_id"], "picks": picks, "reason": "local example"}


def main():
    exe = Path(__file__).resolve().with_name("YGOAgentCLI.exe")
    args = sys.argv[1:] or ["--demo"]
    cmd = [str(exe)] if exe.exists() else [sys.executable, "-m", "ygo_agent"]
    with subprocess.Popen([*cmd, "--stdio", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as client:
        cards = {}
        try:
            for line in client.stdout:
                msg = json.loads(line)
                if msg["api"] != "ygo-agent/1":
                    raise ValueError("Incompatible client")
                if msg["type"] == "hello":
                    cards = msg["cards"]
                elif msg["type"] == "prompt":
                    answer = decide(msg, cards)
                    print(json.dumps(answer), file=client.stdin, flush=True)
                elif msg["type"] == "result":
                    print(msg["result"])
        finally:
            client.stdin.close()
        return client.wait()


if __name__ == "__main__":
    raise SystemExit(main())

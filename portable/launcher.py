"""Windows portable launcher. Never start a game host or a network listener."""
from pathlib import Path
import sys


if __name__ == "__main__":
    if Path(sys.executable).stem.lower() == "ygoagent" or sys.argv[1:] == ["--gui"]:
        from ygo_agent.desktop import start
        start()
    else:
        from ygo_agent.app import main
        raise SystemExit(main())

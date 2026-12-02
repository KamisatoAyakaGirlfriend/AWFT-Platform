"""Console launcher preserving interactive prompts and a diagnostic log."""
from __future__ import annotations

import os
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    path = ROOT / "simulate_account.log"
    with path.open("w", encoding="utf-8") as log:
        try:
            for name in ["manifest.json", "reinforce.py", "models/agent_reinforce.pt", "data_2026/data_ready.json"]:
                if not (ROOT / name).is_file():
                    raise ValueError(f"找不到 {name}。請把第三步檔案放進原本 awft_model_check 資料夾，並確認第二步已成功。")
            environment = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            command = [sys.executable, "-u", str(ROOT / "account_simulator.py"), *sys.argv[1:]]
            with subprocess.Popen(command, cwd=ROOT, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace") as process:
                assert process.stdout is not None
                # Input prompts have no newline, so relay characters immediately.
                for character in iter(lambda: process.stdout.read(1), ""):
                    sys.stdout.write(character)
                    sys.stdout.flush()
                    log.write(character)
                    log.flush()
                code = process.wait()
            if code:
                print(f"\n請保留 {path.name} 或回傳最後錯誤畫面。", flush=True)
            return code
        except Exception:
            text = traceback.format_exc()
            print(text, file=sys.stderr, flush=True)
            log.write(text)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())

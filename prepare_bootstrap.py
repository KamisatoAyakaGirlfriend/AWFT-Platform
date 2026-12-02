"""Run step 2 with the existing environment from the successful model check."""
from __future__ import annotations

import importlib.metadata
import os
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run(command: list[str], log) -> None:
    environment = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    with subprocess.Popen(command, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as process:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
            log.flush()
        code = process.wait()
    if code:
        raise RuntimeError(f"步驟執行失敗（代碼 {code}），請查看 prepare_2026.log。")


def main() -> int:
    log_path = ROOT / "prepare_2026.log"
    with log_path.open("w", encoding="utf-8") as log:
        try:
            if not (ROOT / "manifest.json").is_file() or not (ROOT / "models" / "agent_reinforce.pt").is_file():
                raise RuntimeError("請把第二步工具放進原本的 awft_model_check 資料夾，再執行。")
            print("第二步：準備 2026 行情與模型特徵。", flush=True)
            requirements = {"yfinance": "1.8.0", "stockstats": "0.6.5", "exchange-calendars": "4.13.3"}
            installed = True
            for package, wanted in requirements.items():
                try:
                    installed = installed and importlib.metadata.version(package) == wanted
                except importlib.metadata.PackageNotFoundError:
                    installed = False
            try:
                pandas_version = tuple(int(part) for part in importlib.metadata.version("pandas").split(".")[:2])
                installed = installed and (2, 2) <= pandas_version < (3, 0)
            except importlib.metadata.PackageNotFoundError:
                installed = False
            if not installed:
                print("安裝資料處理套件，沿用第一步的執行環境…", flush=True)
                run([sys.executable, "-m", "pip", "install", "-r", "requirements-data.txt", "--index-url", "https://pypi.org/simple"], log)
            run([sys.executable, "prepare_2026.py", *sys.argv[1:]], log)
            return 0
        except Exception:
            text = traceback.format_exc()
            print(text, file=sys.stderr)
            log.write(text); log.flush()
            print(f"請保留 {log_path.name}，方便確認錯誤原因。", flush=True)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())

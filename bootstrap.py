"""Create an isolated local environment, install dependencies, and run the check."""
from __future__ import annotations

import os
import subprocess
import sys
import traceback
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "setup_and_check.log"


def run(command: list[str], log) -> None:
    # No shell is used: folders containing spaces or Chinese names are supported.
    environment = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    with subprocess.Popen(command, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as process:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line); log.flush()
        code = process.wait()
    if code:
        raise RuntimeError(f"步驟執行失敗（代碼 {code}），請查看 {LOG.name}。")


def main() -> int:
    if not (3, 10) <= sys.version_info[:2] < (3, 15):
        print("請使用 Python 3.10～3.14，建議使用 Python 3.12。")
        return 1
    with LOG.open("w", encoding="utf-8") as log:
        try:
            print("AWFT 模型檢查工具")
            print("首次執行會建立獨立環境，下載 CPU 版 PyTorch 與必要套件，請保持網路連線。")
            print("此步驟只檢查模型，不會修改網站或資料庫。\n")
            environment = ROOT / ".venv"
            python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if not python.is_file():
                print("[1/3] 建立 Python 執行環境…", flush=True)
                venv.EnvBuilder(with_pip=True).create(environment)
            else:
                print("[1/3] 使用本工具的 Python 執行環境。", flush=True)
            probe = subprocess.run([str(python), "-c", "import torch,numpy,pandas; assert int(torch.__version__.split('.')[0]) == 2"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if probe.returncode:
                print("[2/3] 安裝必要套件…", flush=True)
                run([str(python), "-m", "pip", "install", "--upgrade", "pip", "--index-url", "https://pypi.org/simple"], log)
                run([str(python), "-m", "pip", "install", "-r", "requirements-base.txt", "--index-url", "https://pypi.org/simple"], log)
                run([str(python), "-m", "pip", "install", "-r", "requirements-torch.txt", "--index-url", "https://download.pytorch.org/whl/cpu"], log)
            else:
                print("[2/3] 套件已就緒。", flush=True)
            print("[3/3] 載入模型並檢查輸入、輸出…", flush=True)
            run([str(python), "check_model.py"], log)
            return 0
        except Exception:
            text = traceback.format_exc()
            log.write(text); log.flush()
            print(text, file=sys.stderr)
            print(f"\n請保留 {LOG.name}，可用來確認失敗原因。")
            return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Install a narrow 2026 API branch, preserving the existing UI and DB settings."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MARKER = "AWFT_OVERVIEW_2026_V1"

BRANCH = """
    // AWFT_OVERVIEW_2026_V1: opening fills and closing values are stored separately.
    if (substr($date, 0, 4) === '2026') {
        require_once __DIR__ . '/portfolio_2026.php';
        $snapshot = portfolio2026Load($conn, $date, $config);
        $conn->close();
        portfolioReply($snapshot);
    }
"""

JS_HELPER = """
  // AWFT_OVERVIEW_2026_V1
  let awft2026OriginalLabels;
  function awft2026UpdateLabels(account) {
    const subtitle = document.getElementById('pf-subtitle');
    const definition = document.querySelector('.pf-allocation .pf-definition');
    const method = document.querySelectorAll('.pf-buy-method p');
    const note = document.querySelector('.pf-buy-note');
    if (!awft2026OriginalLabels) awft2026OriginalLabels = {
      subtitle: subtitle?.textContent, definition: definition?.textContent,
      method: method[1]?.textContent, note: note?.textContent
    };
    const current = account.account_mode === 'annual_reset_next_open';
    if (subtitle) subtitle.textContent = current
      ? '年度獨立模擬 · 收盤決策、次日開盤成交 · 收盤估值 · 美元 USD'
      : awft2026OriginalLabels.subtitle;
    if (definition) definition.textContent = current
      ? '持股權重以當日收盤市值計算。明細表的交易現金流占比以昨日收盤價估算、不含費用；買入為負、賣出為正。帳戶現金則依實際模擬成交價格與費用計算。'
      : awft2026OriginalLabels.definition;
    if (method[1]) method[1].textContent = current
      ? '買入前三名依次日開盤的實際模擬成交金額排序；「占昨日總資產」採成交金額除以昨日收盤總資產。明細表的現金流占比則採昨日收盤價估算。'
      : awft2026OriginalLabels.method;
    if (note) note.textContent = current
      ? '此排名為所選日期的模擬成交結果，股數採模型的還原價格模擬單位。'
      : awft2026OriginalLabels.note;
  }
"""


def patch_php(text):
    if MARKER in text:
        return text
    if 'function portfolioReply(' not in text or "portfolio_calculations.php" not in text:
        raise ValueError("get_portfolio.php 與之前串接版本不同，請回傳這個檔案核對。")
    pattern = r"(?m)^[ \t]*\$conn->set_charset\(['\"]utf8mb4['\"]\);[ \t]*$"
    matches = list(re.finditer(pattern, text))
    if len(matches) != 1:
        raise ValueError("無法確認 get_portfolio.php 的連線位置，請回傳這個檔案。")
    at = matches[0].end()
    return text[:at] + "\n" + BRANCH + text[at:]


def patch_js(text):
    if MARKER in text:
        return text
    anchor = "text('pf-total', money.format(data.summary.total_asset));"
    if text.count(anchor) != 1 or text.count("'use strict';") != 1:
        raise ValueError("portfolio.js 與目前已知版本不同，請回傳這個檔案核對。")
    text = text.replace("'use strict';", "'use strict';\n" + JS_HELPER, 1)
    text = text.replace(anchor, "awft2026UpdateLabels(data);\n    " + anchor, 1)
    return text.replace("percent(-r.cash_flow_ratio)", "percent(-(r.actual_cash_flow_ratio ?? r.cash_flow_ratio))")


def atomic_write(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="awft_", suffix=".tmp", delete=False) as f:
        temp = Path(f.name)
        f.write(content)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def install(website):
    website = website.expanduser().resolve()
    names = ["k.html", "get_portfolio.php", "portfolio.js", "portfolio_config.php"]
    missing = [n for n in names if not (website / n).is_file()]
    if missing:
        raise ValueError("此資料夾缺少：" + ", ".join(missing) + "。請選擇目前使用的平台資料夾。")
    old_php = (website / "get_portfolio.php").read_bytes()
    old_js = (website / "portfolio.js").read_bytes()
    helper_path = website / "portfolio_2026.php"
    if helper_path.exists() and MARKER not in helper_path.read_text(encoding="utf-8-sig"):
        raise ValueError("網站已有其他來源的 portfolio_2026.php，請先回傳檔案核對。")
    plan = {"get_portfolio.php": patch_php(old_php.decode("utf-8-sig")).encode("utf-8"),
            "portfolio.js": patch_js(old_js.decode("utf-8-sig")).encode("utf-8"),
            "portfolio_2026.php": (ROOT / "portfolio_2026.php").read_bytes()}
    # Validate available local PHP before changing any website file.
    php = shutil.which("php")
    for parent in website.parents:
        candidate = parent / "php" / "php.exe"
        if candidate.is_file():
            php = str(candidate)
            break
    if php:
        with tempfile.TemporaryDirectory(prefix="awft_php_check_") as temporary:
            for name, content in plan.items():
                if name.endswith(".php"):
                    check_path = Path(temporary) / name
                    check_path.write_bytes(content)
                    completed = subprocess.run([php, "-l", str(check_path)], capture_output=True, text=True,
                                               encoding="utf-8", errors="replace")
                    if completed.returncode:
                        raise ValueError("PHP 語法核對失敗：" + completed.stdout + completed.stderr)
    backup = ROOT / "website_backups" / datetime.now().strftime("before_overview2026_%Y%m%d_%H%M%S_%f")
    backup.mkdir(parents=True, exist_ok=False)
    originals = {}
    for name in plan:
        path = website / name
        originals[name] = path.read_bytes() if path.exists() else None
        if path.exists():
            shutil.copy2(path, backup / name)
    (backup / "restore_info.json").write_text(json.dumps({"website": str(website),
        "previously_absent": [n for n, c in originals.items() if c is None]}, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        for name, content in plan.items():
            atomic_write(website / name, content)
    except Exception:
        for name, content in originals.items():
            if content is None:
                (website / name).unlink(missing_ok=True)
            else:
                atomic_write(website / name, content)
        raise
    return website, backup


def main():
    parser = argparse.ArgumentParser(description="連接 2026 總覽快照，自動備份網站原檔。")
    parser.add_argument("--website", type=Path)
    args = parser.parse_args()
    try:
        website = args.website
        if website is None:
            saved = ROOT / "website_installation.json"
            default = Path(r"C:\xampp\htdocs\finance02")
            if saved.is_file():
                info = json.loads(saved.read_text(encoding="utf-8"))
                # Also accept keys used by earlier connection tools.
                location = info.get("website_dir") or info.get("website") or info.get("path")
                if isinstance(location, str):
                    default = Path(location)
            text = input(f"網站資料夾完整路徑（直接 Enter 使用 {default}）：").strip().strip('"')
            website = Path(text) if text else default
        website, backup = install(website)
        print("\n========== 2026 總覽串接完成 ==========", flush=True)
        print(f"網站資料夾：{website}")
        print(f"原檔備份：{backup}")
        print("接著到 phpMyAdmin 選 us → 匯入 → 選本次的 01_import_2026.sql。")
        print("匯入成功後，回平台按 Ctrl+F5，選 2026 年已匯入的交易日，再查看當日投資組合。")
        return 0
    except Exception:
        traceback.print_exc()
        print("\n串接未完成，請保留最後錯誤畫面。", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

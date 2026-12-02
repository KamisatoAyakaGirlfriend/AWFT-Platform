"""Install additive next-session plans into the existing local update pipeline."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MARKER = "AWFT_NEXT_PLAN_2026_V1"

EXPORT_HOOK = '''
# AWFT_NEXT_PLAN_2026_V1: preserve the original overview, additionally export pending plans.
_awft_plan_original_write_outputs = write_outputs
def write_outputs(result, data_report, manifest, output):
    completion = _awft_plan_original_write_outputs(result, data_report, manifest, output)
    from awft_next_plan import write_plan_export
    return write_plan_export(result, data_report, manifest, output, completion)

'''

AUTO_HOOK = '''
# AWFT_NEXT_PLAN_2026_V1: publish only after the original overview import succeeds.
SOURCE_NAMES = list(SOURCE_NAMES) + ['awft_next_plan.py']
def _awft_publish_plan_result(root, config, result, output=None):
    if 'next_plan' in result:
        return result
    if output is None:
        run = result.get('output_directory')
        if not run:
            raise ValueError('下一交易日計畫尚未匯出，請執行 RUN_UPDATE_NOW.bat 重新更新。')
        output = Path(run) / 'overview_export'
    from awft_next_plan import publish_export
    publication = publish_export(output, config['website'])
    result = {**result, 'next_plan': publication}
    json_write(root / STATUS_NAME, result)
    return result

_awft_plan_original_finish_import = finish_import
def finish_import(root, db, staging, output, run, completion, fingerprint, *, retry=False):
    result = _awft_plan_original_finish_import(root, db, staging, output, run, completion, fingerprint, retry=retry)
    return _awft_publish_plan_result(root, db.config, result, output)

_awft_plan_original_update = update
def update(root, config, db, **kwargs):
    result = _awft_plan_original_update(root, config, db, **kwargs)
    # Existing immutable files are never overwritten. Re-check the export if needed.
    if result.get('status') == 'up_to_date':
        result.pop('next_plan', None)
    return _awft_publish_plan_result(root, config, result)

_awft_plan_original_retry = retry_latest_import
def retry_latest_import(root, config, db, **kwargs):
    result = _awft_plan_original_retry(root, config, db, **kwargs)
    if 'next_plan' not in result:
        candidates = sorted((root / 'auto_update_runs').glob('run_*/overview_export/export_complete.json'), reverse=True)
        if not candidates:
            raise ValueError('找不到已完成的計畫匯出，請執行 RUN_UPDATE_NOW.bat。')
        return _awft_publish_plan_result(root, config, result, candidates[0].parent)
    return result

'''


def insert_hook(text, hook):
    if MARKER in text:
        return text
    anchor = '\nif __name__ == "__main__":' if '\nif __name__ == "__main__":' in text else "\nif __name__ == '__main__':"
    if text.count(anchor) != 1:
        raise ValueError("Python 啟動程式版本不同，已停止安裝。")
    changed = text.replace(anchor, '\n' + hook + anchor)
    ast.parse(changed)
    return changed


def patch_schedule(text):
    if MARKER in text:
        return text
    anchor = '$awftDaily = New-ScheduledTaskTrigger -Daily -At $awftClock'
    original = '-Trigger @($awftDaily,$awftLogon)'
    if text.count(anchor) != 1 or text.count(original) != 1:
        raise ValueError("排程工具版本不同，已停止安裝。")
    block = '''# AWFT_NEXT_PLAN_2026_V1: summer/winter closes plus the existing daily catch-up.
$awftPlanTimes = @('01:50','02:50','04:50','05:50','06:20',$At) | Select-Object -Unique
$awftPlanTriggers = @()
foreach ($awftPlanTime in $awftPlanTimes) {
    $awftPlanClock = [datetime]::ParseExact($awftPlanTime, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
    $awftPlanTriggers += New-ScheduledTaskTrigger -Daily -At $awftPlanClock
}'''
    return text.replace(anchor, block).replace(original, '-Trigger ($awftPlanTriggers + @($awftLogon))')


def patch_html(text):
    if 'next-plan.js?' in text:
        return text
    if text.count('</head>') != 1 or 'id="portfolio-section"' not in text or 'portfolio.js?' not in text:
        raise ValueError("網站首頁版本不同，已停止安裝。")
    return text.replace('</head>', '  <link href="next-plan.css?v=20261130-1" rel="stylesheet">\n'
                        '  <script src="next-plan.js?v=20261130-1" defer></script>\n</head>')


def install(root, website):
    root, website = Path(root), Path(website)
    for name in ['auto_update_2026.py', 'export_overview_2026.py', 'manage_awft_schedule.ps1', 'awft_next_plan.py', 'account_simulator.py']:
        if not (root / name).is_file():
            raise ValueError(f"缺少 {name}。請將更新包內容放進原本 awft_model_check 資料夾。")
    source_dir = root / 'next_plan_web'
    assets = ['next-plan.js', 'next-plan.css', 'get_next_plan.php']
    if any(not (source_dir / name).is_file() for name in assets):
        raise ValueError("請一併複製更新包中的 next_plan_web 資料夾。")
    manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8-sig'))
    actual = hashlib.sha256((root / 'models/agent_reinforce.pt').read_bytes()).hexdigest()
    if actual != manifest['model_sha256'] or int(manifest['train_period'][-4:]) >= 2026:
        raise ValueError("模型檢查碼或訓練年份不符合原本 2026 推論設定。")
    changes = {}
    exporter = (root / 'export_overview_2026.py').read_text(encoding='utf-8-sig')
    updater = (root / 'auto_update_2026.py').read_text(encoding='utf-8-sig')
    if not re.search(r'def write_outputs\(result, (?:data_)?report, manifest, output\)', exporter) or 'def finish_import(root, db, staging, output, run, completion, fingerprint' not in updater:
        raise ValueError("總覽或更新工具版本不同，已停止安裝。")
    changes[root / 'export_overview_2026.py'] = insert_hook(exporter, EXPORT_HOOK).encode('utf-8')
    changes[root / 'auto_update_2026.py'] = insert_hook(updater, AUTO_HOOK).encode('utf-8')
    changes[root / 'manage_awft_schedule.ps1'] = patch_schedule((root / 'manage_awft_schedule.ps1').read_text(encoding='utf-8-sig')).encode('utf-8-sig')
    changes[website / 'k.html'] = patch_html((website / 'k.html').read_text(encoding='utf-8-sig')).encode('utf-8')
    for name in assets:
        changes[website / name] = (source_dir / name).read_bytes()
    backup = root / 'website_backups' / datetime.now().strftime('before_next_plan_%Y%m%d_%H%M%S_%f')
    backup.mkdir(parents=True, exist_ok=False)
    original = {}
    from awft_next_plan import atomic
    try:
        for path, content in changes.items():
            old = path.read_bytes() if path.is_file() else None
            original[path] = old
            if old is not None:
                section = 'website' if path.parent == website else 'model_tools'
                target = backup / section / path.name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(old)
            atomic(path, content)
    except Exception:
        for path, content in original.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                atomic(path, content)
        raise
    print(f"已安裝下一交易日計畫。原檔備份：{backup}")
    print("原本投資組合、2021～2025 歷史資料與模型權重均保留。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--website', type=Path)
    parser.add_argument('--files-only', action='store_true', help='Install files without running update/schedule (diagnostic).')
    args = parser.parse_args()
    try:
        config_path = ROOT / 'awft_auto_update_config.json'
        if not config_path.is_file():
            raise ValueError("請先完成原本 SETUP_AUTO_UPDATE.bat 設定，再安裝此功能。")
        config = json.loads(config_path.read_text(encoding='utf-8-sig'))
        website = args.website or Path(config['website'])
        if args.website and website.resolve() != Path(config['website']).resolve():
            raise ValueError("網站路徑與原本自動更新設定不同，請先統一設定。")
        from auto_update_2026 import update_lock
        with update_lock(ROOT):
            install(ROOT, website)
        if not args.files_only:
            subprocess.run([sys.executable, '-u', str(ROOT / 'auto_update_2026.py'), '--force'], cwd=ROOT, check=True)
            subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                            str(ROOT / 'manage_awft_schedule.ps1'), '-Mode', 'Install', '-At', config.get('daily_time', '08:30')], cwd=ROOT, check=True)
            print("下一交易日計畫與排程設定完成：01:50、02:50、04:50、05:50、06:20，另保留原本日常補查與登入補查。")
            print("每天僅使用已完成且驗證齊全的行情；第一次的過去紀錄會標示『歷史重建』。")
            print("回到網站按 Ctrl+F5，點『下一交易日計畫』及『最新已發布計畫』。")
        return 0
    except Exception as error:
        print(f"設定未完成：{error}", file=sys.stderr)
        print("若檔案已安裝，可在排除問題後再次執行 INSTALL_NEXT_PLAN.bat。", file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

"""Daily local AWFT update: validated staging, direct DB import, and Windows scheduling."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_NAME = 'awft_auto_update_config.json'
STATUS_NAME = 'awft_auto_update_status.json'
DATA_NAMES = ['model_input.csv', 'prices_snapshot.csv', 'data_ready.json']
SOURCE_NAMES = ['prepare_2026.py', 'account_simulator.py', 'reinforce.py',
                'export_overview_2026.py', 'models/agent_reinforce.pt', 'manifest.json']
MARKER = 'AWFT_AUTO_UPDATE_2026_V1'


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def json_read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='awft_', suffix='.tmp', delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(data)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def json_write(path, value):
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode())


class UpdateBusy(RuntimeError):
    pass


@contextlib.contextmanager
def update_lock(root):
    path = root / 'awft_auto_update.lock'
    handle = path.open('a+b')
    handle.seek(0, 2)
    if handle.tell() == 0:
        handle.write(b'0')
        handle.flush()
    handle.seek(0)
    try:
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise UpdateBusy('已有另一個自動更新正在執行，本次略過。') from error
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise UpdateBusy('已有另一個自動更新正在執行，本次略過。') from error
        yield
    finally:
        handle.close()


class Tee:
    def __init__(self, screen, log):
        self.screen, self.log = screen, log
    def write(self, value):
        self.log.write(value)
        self.log.flush()
        if self.screen is not None:
            self.screen.write(value)
            self.screen.flush()
    def flush(self):
        self.log.flush()


def pipeline_hash(root):
    digest = hashlib.sha256()
    for name in SOURCE_NAMES:
        path = root / name
        if not path.is_file():
            raise ValueError(f'缺少 {name}，請把更新工具放進原本 awft_model_check 資料夾。')
        digest.update(name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def run_step(command, root, timeout=3600):
    environment = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    with subprocess.Popen(command, cwd=root, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding='utf-8', errors='replace', text=True) as process:
        timed_out = threading.Event()
        def stop_overdue():
            if process.poll() is None:
                timed_out.set()
                try:
                    process.kill()
                except OSError:
                    pass
        timer = threading.Timer(timeout, stop_overdue)
        timer.daemon = True
        timer.start()
        try:
            assert process.stdout is not None
            for line in process.stdout:
                print(line, end='', flush=True)
            code = process.wait()
        finally:
            timer.cancel()
        if timed_out.is_set():
            raise RuntimeError('此步驟超過執行時間，本次未繼續匯入。')
        if code:
            raise RuntimeError(f'更新步驟失敗（代碼 {code}），請查看本次記錄上方的錯誤訊息。')


class Database:
    def __init__(self, root, config):
        self.root, self.config = root, config
    def call(self, mode, **values):
        command = [self.config['php'], '-d', 'display_errors=stderr', '-d', 'display_startup_errors=0',
                   str(self.root / 'awft_db_worker.php'), '--mode', mode,
                   '--website', self.config['website']]
        for key, value in values.items():
            command.extend(['--' + key, str(value)])
        completed = subprocess.run(command, cwd=self.root, capture_output=True, text=True,
                                   encoding='utf-8', errors='replace', timeout=300)
        messages = [line[len('AWFT_DB_RESULT:'):] for line in completed.stdout.splitlines()
                    if line.startswith('AWFT_DB_RESULT:')]
        if len(messages) != 1:
            raise RuntimeError('PHP 資料庫工具未回傳完整結果；請確認 XAMPP 的 PHP CLI 與 mysqli 擴充套件可使用。')
        value = json.loads(messages[0])
        if completed.returncode or not value.get('ok'):
            raise RuntimeError(value.get('error', '資料庫操作未完成。'))
        return value['result']
    def inspect(self):
        return self.call('inspect')
    def import_result(self, output, backup):
        return self.call('import', sql=output/'01_import_2026.sql',
                         completion=output/'export_complete.json', backup=backup)


def latest_sessions():
    from prepare_2026 import calendar_range
    _, target, _ = calendar_range(2026, None)
    return target


def validate_export(output, sessions, initial_cash):
    completed = json_read(output / 'export_complete.json')
    if (completed.get('status') != 'complete' or completed.get('year') != 2026
            or completed.get('first_date') != sessions[0] or completed.get('last_date') != sessions[-1]
            or completed.get('trading_days') != len(sessions)
            or completed.get('reinforce_records') != 30 * len(sessions)
            or not math.isclose(completed.get('initial_cash', -1), initial_cash, rel_tol=0, abs_tol=1e-8)):
        raise ValueError('本次匯出結果與完整 2026 交易日或初始本金不一致，已停止更新。')
    for name, entry in completed['files'].items():
        if Path(name).name != name:
            raise ValueError('匯出檔案名稱不合法。')
        content = (output / name).read_bytes()
        if len(content) != entry['bytes'] or hashlib.sha256(content).hexdigest() != entry['sha256']:
            raise ValueError('匯出檔案與完成報告的檢查碼不一致。')
    snapshots = json_read(output / 'daily_portfolio_2026.json')
    if [s['date'] for s in snapshots] != sessions or any(s['batch_id'] != completed['batch_id'] for s in snapshots):
        raise ValueError('快照日期不完整，已停止更新。')
    return completed


class PublishData:
    """Publish the ready marker last; restore old bytes if DB import fails."""
    def __init__(self, staging, destination, backup):
        self.staging, self.destination, self.backup = staging, destination, backup
        self.absent = []
        self.changed = []
        self.done = False
    def __enter__(self):
        report = json_read(self.staging / 'data_ready.json')
        for name in DATA_NAMES[:-1]:
            content = (self.staging / name).read_bytes()
            entry = report['files'][name]
            if hashlib.sha256(content).hexdigest() != entry['sha256']:
                raise ValueError('新行情與資料準備報告不一致，已停止切換。')
        self.destination.mkdir(parents=True, exist_ok=True)
        self.backup.mkdir(parents=True, exist_ok=False)
        for name in DATA_NAMES:
            target = self.destination / name
            if target.is_file():
                shutil.copy2(target, self.backup / name)
            else:
                self.absent.append(name)
        try:
            for name in DATA_NAMES:
                atomic_bytes(self.destination / name, (self.staging / name).read_bytes())
                self.changed.append(name)
        except Exception:
            self.restore()
            raise
        return self
    def restore(self):
        for name in self.changed:
            if name in self.absent:
                (self.destination / name).unlink(missing_ok=True)
            else:
                atomic_bytes(self.destination / name, (self.backup / name).read_bytes())
    def committed(self):
        self.done = True
    def __exit__(self, kind, error, traceback):
        if not self.done:
            self.restore()


def finish_import(root, db, staging, output, run, completion, fingerprint, *, retry=False):
    suffix = '_retry_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f') if retry else ''
    with PublishData(staging, root/'data_2026', run/('previous_data_2026'+suffix)) as publication:
        imported = db.import_result(output, run/('database_before_2026'+suffix+'.json'))
        if imported.get('batch_id') != completion['batch_id'] or imported.get('last_date') != completion['last_date']:
            raise RuntimeError('資料庫回傳的完成批次不一致，請保留本次記錄。')
        publication.committed()
    try:
        for name in DATA_NAMES:
            (staging/name).unlink(missing_ok=True)
        staging.rmdir()
    except OSError:
        print('更新已完成；本次暫存行情副本保留在記錄資料夾。', flush=True)
    result = {'status': 'updated', 'checked_at_utc': now_utc(), 'updated_at_utc': now_utc(),
              'last_date': completion['last_date'], 'records': completion['reinforce_records'],
              'last_successful_pipeline_sha256': fingerprint, 'output_directory': str(run),
              'summary': imported['summary'], 'message': '行情、2026 總覽資料庫與模型用行情已完成更新。'}
    json_write(root/STATUS_NAME, result)
    print(f"\n========== 自動更新成功：{completion['last_date']} / {completion['reinforce_records']} 筆 ==========", flush=True)
    print('回到平台重新讀取，即可查看新日期；本次已完成資料庫匯入。', flush=True)
    return result


def validate_cached_market(directory, completion):
    report = json_read(directory/'data_ready.json')
    if (report.get('status') != 'ready' or report.get('schema_version') != 1 or report.get('year') != 2026
            or report.get('first_date') != completion['first_date'] or report.get('last_date') != completion['last_date']
            or report.get('model_sha256') != completion['model_sha256']
            or report.get('files') != completion['data_files']):
        raise ValueError('待恢復的行情與匯出來源不一致，請改用 RUN_UPDATE_NOW.bat 重新更新。')
    for name in DATA_NAMES[:-1]:
        content = (directory/name).read_bytes()
        entry = report['files'][name]
        if len(content) != entry['bytes'] or hashlib.sha256(content).hexdigest() != entry['sha256']:
            raise ValueError('待恢復的行情檔案未通過檢查，請改用 RUN_UPDATE_NOW.bat 重新更新。')


def retry_latest_import(root, config, db, *, session_provider=latest_sessions):
    candidates = sorted((root/'auto_update_runs').glob('run_*/overview_export/export_complete.json'), reverse=True)
    if not candidates:
        raise ValueError('找不到已完成的匯出結果，請改執行 SETUP_AUTO_UPDATE.bat。')
    output = candidates[0].parent
    run = output.parent
    cached = json_read(candidates[0])
    sessions = [d for d in session_provider() if d <= cached.get('last_date', '')]
    if not sessions:
        raise ValueError('待恢復結果的日期不在已完成行情範圍。')
    completion = validate_export(output, sessions, float(config['initial_cash']))
    manifest = json_read(root/'manifest.json')
    model_sha = hashlib.sha256((root/'models/agent_reinforce.pt').read_bytes()).hexdigest()
    if completion['model_sha256'] != model_sha or manifest['model_sha256'] != model_sha:
        raise ValueError('模型已變更，請改用 SETUP_AUTO_UPDATE.bat 重新計算。')
    before = db.inspect()
    if before['batch']['last_date'] > completion['last_date']:
        raise ValueError('資料庫已有更晚的日期，已停止恢復舊結果；請使用正常設定工具。')
    fingerprint = None
    source_file = run/'update_source.json'
    if source_file.is_file():
        fingerprint = json_read(source_file)['pipeline_sha256']
        if fingerprint != pipeline_hash(root):
            raise ValueError('交易程式已變更，請改用 SETUP_AUTO_UPDATE.bat 重新計算。')
    staging = run/'new_data_2026'
    if not staging.is_dir():
        if before['batch']['batch_id'] != completion['batch_id']:
            raise ValueError('待恢復行情已不存在，請改用 SETUP_AUTO_UPDATE.bat 重新更新。')
        validate_cached_market(root/'data_2026', completion)
        print('這批結果已完成匯入與行情切換，接著確認排程。', flush=True)
        previous = json_read(root/STATUS_NAME) if (root/STATUS_NAME).is_file() else {}
        result = {**previous, 'status': 'up_to_date', 'checked_at_utc': now_utc(),
                  'last_date': completion['last_date'], 'message': '已確認最近的匯出結果完成匯入與行情切換。'}
        json_write(root/STATUS_NAME, result)
        return result
    validate_cached_market(staging, completion)
    print(f"沿用已完成的匯出：{run.name} / {completion['last_date']}。", flush=True)
    print('本次略過下載與模型計算，直接重試逐句匯入。', flush=True)
    return finish_import(root, db, staging, output, run, completion, fingerprint, retry=True)


def update(root, config, db, *, force=False, session_provider=latest_sessions, runner=run_step):
    sessions = session_provider()
    if not sessions:
        raise ValueError('目前尚無可用的 2026 已完成交易日。')
    before = db.inspect()
    batch = before['batch']
    cash = float(config['initial_cash'])
    if float(batch['initial_cash']) != cash or float(batch['fee_rate']) != .001:
        raise ValueError('目前總覽的本金或費用率與排程設定不同，請重新執行設定工具核對。')
    if batch['last_date'] > sessions[-1]:
        raise ValueError('資料庫截止日超過目前日曆的已完成行情，請先核對電腦時間。')
    fingerprint = pipeline_hash(root)
    manifest = json_read(root/'manifest.json')
    old_state = json_read(root/STATUS_NAME) if (root/STATUS_NAME).is_file() else {}
    if (not force and batch['last_date'] == sessions[-1]
            and batch['first_date'] == sessions[0]
            and before['snapshot_rows'] == len(sessions)
            and before['reinforce_rows'] == len(sessions)*30
            and batch['model_sha256'] == manifest['model_sha256']
            and old_state.get('last_successful_pipeline_sha256') == fingerprint):
        result = {**old_state, 'status': 'up_to_date', 'checked_at_utc': now_utc(),
                  'last_date': sessions[-1], 'message': '資料已是最新，沒有新交易日，本次略過下載與匯入。'}
        json_write(root/STATUS_NAME, result)
        print(f"資料已是最新：{sessions[-1]}。沒有新交易日，本次略過下載與匯入。", flush=True)
        return result
    stamp = datetime.now().strftime('run_%Y%m%d_%H%M%S_%f')
    run = root/'auto_update_runs'/stamp
    run.mkdir(parents=True, exist_ok=False)
    json_write(run/'update_source.json', {'pipeline_sha256': fingerprint, 'created_at_utc': now_utc()})
    staging, output = run/'new_data_2026', run/'overview_export'
    print(f"[1/3] 下載並驗證完整行情：{sessions[0]} 至 {sessions[-1]}…", flush=True)
    runner([sys.executable, '-u', str(root/'prepare_2026.py'), '--year', '2026', '--refresh',
            '--end', sessions[-1], '--output-dir', str(staging)], root)
    print('[2/3] 沿用既有模型，重新計算年度獨立帳戶…', flush=True)
    runner([sys.executable, '-u', str(root/'export_overview_2026.py'), '--data-dir', str(staging),
            '--initial-cash', str(cash), '--end', sessions[-1], '--output-dir', str(output)], root)
    completion = validate_export(output, sessions, cash)
    print('[3/3] 備份目前資料，再自動匯入 MySQL 並核對結果…', flush=True)
    return finish_import(root, db, staging, output, run, completion, fingerprint)


RELOAD_METHOD = '''    def unchanged(self):
        # AWFT_AUTO_UPDATE_2026_V1: reload only a complete, checksum-validated ready batch.
        try:
            current = hashlib.sha256((self.data_dir / "data_ready.json").read_bytes()).hexdigest()
        except OSError as error:
            raise RequestError("模型行情暫時無法讀取，請稍後重試。", 503) from error
        if current == self.ready_hash:
            return
        if not self.lock.acquire(blocking=False):
            raise RequestError("模型正在計算或更新行情，請稍後重試。", 503)
        try:
            current = hashlib.sha256((self.data_dir / "data_ready.json").read_bytes()).hexdigest()
            if current == self.ready_hash:
                return
            from account_simulator import load_market, load_policy
            data, manifest, report = load_market(self.data_dir)
            policy = load_policy(manifest)
            after = hashlib.sha256((self.data_dir / "data_ready.json").read_bytes()).hexdigest()
            if after != current:
                raise RequestError("行情批次正在切換，請稍後重試。", 503)
            days = sorted(data.date.unique().tolist())
            if not days:
                raise RequestError("新的模型行情尚未完整，請稍後重試。", 503)
            self.data, self.manifest, self.report, self.policy = data, manifest, report, policy
            self.days, self.ready_hash = days, after
            print(f"[行情更新] 已自動載入至 {days[-1]}", flush=True)
        except (OSError, ValueError, KeyError) as error:
            raise RequestError("新行情尚未驗證完成，請稍後重試。", 503) from error
        finally:
            self.lock.release()

'''


def patch_model_service(text):
    if MARKER in text:
        return text
    start = text.find('    def unchanged(self):\n')
    end = text.find('    def dispatch(', start)
    if start < 0 or end < 0 or '行情資料已更新' not in text[start:end] or 'self.lock = threading.Lock()' not in text:
        raise ValueError('模型服務版本與目前已知版本不同，請回傳 model_web_service.py 核對。')
    text = text[:start] + RELOAD_METHOD + text[end:]
    original = 'rows = self.data.loc[(self.data.tic == stock) & self.data.date.between(start, end), ["date", "open", "high", "low", "close"]]'
    replacement = 'market = self.data\n            rows = market.loc[(market.tic == stock) & market.date.between(start, end), ["date", "open", "high", "low", "close"]]'
    if text.count(original) != 1:
        raise ValueError('模型服務的個股資料查詢版本不同，請回傳 model_web_service.py 核對。')
    text = text.replace(original, replacement)
    compile(text, 'model_web_service.py', 'exec')
    return text


def website_default(root):
    record = root/'website_installation.json'
    if record.is_file():
        value = json_read(record)
        for name in ['website_directory', 'website_dir', 'website', 'path']:
            if isinstance(value.get(name), str):
                return Path(value[name])
    return Path(r'C:\xampp\htdocs\finance02')


def setup(root, website, at):
    if datetime.strptime(at, '%H:%M').strftime('%H:%M') != at:
        raise ValueError('排程時間請使用 HH:mm，例如 08:30。')
    pipeline_hash(root)
    if not (root/'.venv/Scripts/python.exe').is_file():
        raise ValueError('請把更新包的全部檔案放進原本含有 .venv 的 awft_model_check 資料夾。')
    website = website.expanduser().resolve()
    for name in ['portfolio_config.php', 'portfolio_2026.php', 'get_portfolio.php']:
        if not (website/name).is_file():
            raise ValueError('此網站尚未完成 2026 總覽串接，請先核對網站資料夾。')
    php = next((p/'php/php.exe' for p in website.parents if (p/'php/php.exe').is_file()), None)
    if php is None:
        raise ValueError('找不到網站所屬 XAMPP 的 php/php.exe，請核對網站資料夾。')
    config = {'schema_version': 1, 'year': 2026, 'website': str(website), 'php': str(php),
              'daily_time': at, 'initial_cash': 1000000.0}
    inspection = Database(root, config).inspect()
    config['initial_cash'] = float(inspection['batch']['initial_cash'])
    if not math.isfinite(config['initial_cash']) or config['initial_cash'] <= 0:
        raise ValueError('目前總覽的初始本金不合法。')
    path = root/'model_web_service.py'
    original = path.read_text(encoding='utf-8-sig')
    patched = patch_model_service(original)
    if patched != original:
        backup = root/'website_backups'/datetime.now().strftime('before_auto_update_%Y%m%d_%H%M%S_%f')
        backup.mkdir(parents=True, exist_ok=False)
        shutil.copy2(path, backup/path.name)
        atomic_bytes(path, patched.encode('utf-8'))
        print('已備份並更新模型服務；設定完成後請將舊模型服務視窗關閉，再重新開啟一次。', flush=True)
    json_write(root/CONFIG_NAME, config)
    return config


def show_status(root):
    status = json_read(root/STATUS_NAME) if (root/STATUS_NAME).is_file() else {}
    task = json_read(root/'awft_auto_task_info.json') if (root/'awft_auto_task_info.json').is_file() else {}
    print('最新狀態：', status.get('message', '尚未完成第一次更新。'))
    print('資料截止：', status.get('last_date', '未知'))
    print('排程時間：', task.get('daily_time', '尚未安裝') if task.get('enabled', True) else '已移除')
    print('最近記錄：', root/'auto_update_logs/latest.log')


def main():
    parser = argparse.ArgumentParser(description='2026 AWFT 本機自動更新工具。')
    parser.add_argument('--setup', action='store_true')
    parser.add_argument('--retry-import', action='store_true')
    parser.add_argument('--install-schedule', action='store_true')
    parser.add_argument('--status', action='store_true')
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--website', type=Path)
    parser.add_argument('--time', default='08:30')
    args = parser.parse_args()
    if args.setup and args.retry_import:
        parser.error('--setup 與 --retry-import 請擇一使用。')
    if args.status:
        show_status(ROOT)
        return 0
    logs = ROOT/'auto_update_logs'
    logs.mkdir(exist_ok=True)
    log_path = logs/datetime.now().strftime('update_%Y%m%d_%H%M%S_%f.log')
    with log_path.open('w', encoding='utf-8') as log, contextlib.redirect_stdout(Tee(sys.stdout, log)), contextlib.redirect_stderr(Tee(sys.stderr, log)):
        try:
            with update_lock(ROOT):
                if args.setup:
                    website = args.website
                    if website is None:
                        default = website_default(ROOT)
                        value = input(f'網站資料夾完整路徑（直接 Enter 使用 {default}）：').strip().strip('"')
                        website = Path(value) if value else default
                    config = setup(ROOT, website, args.time)
                    run_step(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                              str(ROOT/'manage_awft_schedule.ps1'), '-Mode', 'Check', '-At', config['daily_time']], ROOT, timeout=60)
                else:
                    if not (ROOT/CONFIG_NAME).is_file():
                        raise ValueError('請先執行 SETUP_AUTO_UPDATE.bat 完成設定。')
                    config = json_read(ROOT/CONFIG_NAME)
                if args.install_schedule and not args.setup:
                    run_step(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                              str(ROOT/'manage_awft_schedule.ps1'), '-Mode', 'Check', '-At', config['daily_time']], ROOT, timeout=60)
                if args.retry_import:
                    retry_latest_import(ROOT, config, Database(ROOT, config))
                else:
                    update(ROOT, config, Database(ROOT, config), force=args.force or args.setup)
                if args.setup or args.install_schedule:
                    run_step(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                              str(ROOT/'manage_awft_schedule.ps1'), '-Mode', 'Install', '-At', config['daily_time']], ROOT, timeout=60)
                    print('\n========== 自動排程設定完成 ==========')
                    print(f"每天 {config['daily_time']}（Windows 台北時間）及登入後補查。")
                    print('執行時需有網路、已登入 Windows，且 XAMPP 的 MySQL 已啟動。')
                    print('請重新開啟一次 START_MODEL_SERVICE.bat，讓資金模擬啟用自動載入新行情。')
            return 0
        except UpdateBusy as error:
            print(str(error), flush=True)
            return 0
        except Exception as error:
            previous = json_read(ROOT/STATUS_NAME) if (ROOT/STATUS_NAME).is_file() else {}
            previous.update(status='error', checked_at_utc=now_utc(), message=str(error), error_log=str(log_path))
            json_write(ROOT/STATUS_NAME, previous)
            print(f'\n本次未完成：{error}\n記錄：{log_path}', flush=True)
            return 1
        finally:
            log.flush()
            atomic_bytes(logs/'latest.log', log_path.read_bytes())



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


if __name__ == '__main__':
    raise SystemExit(main())

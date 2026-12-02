"""Loopback HTTP adapter for the tested, stateful account simulator."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import math
import re
import secrets
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 8765
MAX_BODY = 4096
TOKEN_FILE = ROOT / "model_web_token.json"
REASONS = {
    "hold": "不交易", "filled": "已成交", "insufficient_cash": "現金不足，未成交",
    "partial_insufficient_cash": "現金不足，部分成交", "no_position": "沒有可賣持股",
    "partial_no_position": "持股不足，部分成交", "end_of_period": "期間結束，未執行",
}


class RequestError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def service_token() -> str:
    if TOKEN_FILE.is_file():
        value = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))["token"]
        if re.fullmatch(r"[0-9a-f]{64}", value):
            return value
        raise ValueError("模型服務連線設定不完整，請重新執行 CONNECT_WEBSITE.bat。")
    from prepare_2026 import atomic_bytes, json_bytes
    value = secrets.token_hex(32)
    atomic_bytes(TOKEN_FILE, json_bytes({"token": value}))
    return value


def one_parameter(query: dict[str, list[str]], name: str, default: str = "") -> str:
    values = query.get(name, [default])
    if len(values) != 1:
        raise RequestError("查詢參數重複。", 400)
    return values[0]


def web_result(raw: dict, report: dict) -> dict:
    s = raw["summary"]
    decisions = [{key: row[key] for key in ["decision_date", "ticker", "requested_units", "executed_units", "execution_date", "status", "risk_override"]} for row in raw["decisions"]]
    skipped = [{"date": row["execution_date"], "stock": row["ticker"], "reason": REASONS[row["status"]]}
               for row in decisions if row["status"] in ["insufficient_cash", "partial_insufficient_cash", "no_position", "partial_no_position"]]
    return {
        "status": "ok", "mode": "daily_model_inference", "model": "AWFT", "price_basis": "adjusted_simulation_units",
        "initial_cash": s["initial_cash"], "requested_start": raw["requested_start"], "requested_end": raw["requested_end"],
        "actual_start": raw["actual_start"], "actual_end": raw["actual_end"], "tickers": raw["tickers"],
        "summary": {"total_asset": s["final_equity"], "cash": s["final_cash"], "stock_value": s["holdings_value"],
                    "pnl": s["pnl"], "return_rate": s["return_pct"] / 100, "max_drawdown": s["max_drawdown_pct"] / 100,
                    "realized_pnl": s["realized_pnl"], "unrealized_pnl": s["unrealized_pnl"], "fees": s["total_fees"],
                    "trade_count": s["trade_count"], "trading_days": s["trading_days"], "decision_count": s["decision_count"]},
        "series": [{"date": row["date"], "asset": row["equity"], "cash": row["cash"], "stock_value": row["holdings_value"],
                    "realized_pnl": row["realized_pnl"], "unrealized_pnl": row["unrealized_pnl"], "fees": row["fees"],
                    "shares": row["shares"], "basis": row["basis"], "prices": row["prices"]} for row in raw["daily"]],
        "holdings": [{"stock": row["ticker"], "shares": row["units"], "average_cost": row["average_cost"], "price": row["price"],
                      "market_value": row["market_value"], "weight": row["weight_pct"] / 100, "unrealized_pnl": row["unrealized_pnl"]} for row in raw["holdings"]],
        "trades": [{"date": row["date"], "signal_date": row["decision_date"], "stock": row["ticker"], "side": row["side"],
                    "shares": row["units"], "price": row["price"], "fee": row["fee"], "cash_change": row["cash_change"],
                    "cash_after": row["cash_after"], "realized_pnl": row["realized_pnl"]} for row in raw["trades"]],
        "decisions": decisions, "skipped": skipped, "no_signal_days": [],
        "data_batch": report["created_at_utc"], "rules": raw["rules"],
    }


class ModelAPI:
    def __init__(self, data_dir: Path, token: str, loaded=None):
        from account_simulator import load_market, load_policy
        self.data_dir = data_dir
        self.token = token
        if loaded is None:
            self.data, self.manifest, self.report = load_market(data_dir)
            self.policy = load_policy(self.manifest)
        else:
            self.data, self.manifest, self.report, self.policy = loaded
        self.ready_hash = hashlib.sha256((data_dir / "data_ready.json").read_bytes()).hexdigest()
        self.days = sorted(self.data.date.unique().tolist())
        self.lock = threading.Lock()

    def unchanged(self):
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

    def dispatch(self, method: str, path: str, payload=None, token: str = ""):
        if not hmac.compare_digest(token, self.token):
            raise RequestError("模型服務連線驗證失敗，請重新執行 CONNECT_WEBSITE.bat。", 403)
        self.unchanged()
        url = urlsplit(path)
        query = parse_qs(url.query, keep_blank_values=True)
        if method == "GET" and url.path == "/metadata":
            if query:
                raise RequestError("資料範圍查詢不接受額外參數。", 400)
            return {"status": "ok", "mode": "daily_model_inference", "model": "AWFT", "min_date": "2025-01-01",
                    "first_trading_date": self.days[0], "max_date": self.days[-1], "tickers": self.manifest["tickers"],
                    "cost_rate": .001, "hmax": 100, "vix_threshold": 70, "price_basis": "adjusted_simulation_units",
                    "data_batch": self.report["created_at_utc"]}
        if method == "GET" and url.path == "/stock":
            from account_simulator import iso_date
            if set(query) != {"stock", "start", "end"}:
                raise RequestError("個股查詢參數不完整。", 400)
            stock = one_parameter(query, "stock")
            start, end = iso_date(one_parameter(query, "start")), iso_date(one_parameter(query, "end"))
            if stock not in self.manifest["tickers"] or start > end or start < "2025-01-01" or end > self.days[-1]:
                raise RequestError("股票或查詢期間不在模型資料範圍。")
            market = self.data
            rows = market.loc[(market.tic == stock) & market.date.between(start, end), ["date", "open", "high", "low", "close"]]
            return {"status": "ok", "stock": stock, "price_basis": "adjusted_simulation_units", "rows": rows.to_dict("records")}
        if method == "POST" and url.path == "/simulate":
            from account_simulator import simulate, iso_date
            if query or not isinstance(payload, dict) or set(payload) != {"cash", "start", "end"}:
                raise RequestError("模擬設定不完整。", 400)
            text = str(payload["cash"])
            if not re.fullmatch(r"\d{1,10}(?:\.\d{1,2})?", text):
                raise RequestError("請輸入有效本金，最多兩位小數。")
            cash = float(text)
            if not math.isfinite(cash) or not 1 <= cash <= 1e9:
                raise RequestError("本金須為 1 至 1,000,000,000 美元。")
            start, end = iso_date(payload["start"]), iso_date(payload["end"])
            if not self.lock.acquire(blocking=False):
                raise RequestError("目前有另一段模擬正在計算，請稍後再試。", 409)
            try:
                raw = simulate(self.data, self.manifest, cash, start, end, self.policy)
            finally:
                self.lock.release()
            return web_result(raw, self.report)
        raise RequestError("找不到這個模型服務功能。", 404)


def make_handler(api: ModelAPI, port: int):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ModelService"
        sys_version = ""

        def log_message(self, message, *args):
            # Do not log headers, credentials, request bodies or filesystem details.
            print(f"[網頁請求] {self.command} {urlsplit(self.path).path}", flush=True)

        def reply(self, status, data):
            encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def request(self):
            try:
                if self.client_address[0] != "127.0.0.1" or self.headers.get("Host") not in [f"127.0.0.1:{port}", f"localhost:{port}"]:
                    raise RequestError("不接受此連線來源。", 403)
                token = self.headers.get("X-Model-Token", "")
                if not hmac.compare_digest(token, api.token):
                    raise RequestError("模型服務連線驗證失敗。", 403)
                payload = None
                if self.command == "POST":
                    if self.headers.get("Transfer-Encoding"):
                        raise RequestError("不支援此傳輸方式。", 400)
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                    except ValueError as error:
                        raise RequestError("請求長度不正確。", 400) from error
                    if not 0 < length <= MAX_BODY:
                        raise RequestError("請求內容過長或為空。", 413)
                    if self.headers.get_content_type() != "application/json":
                        raise RequestError("請使用 JSON 傳入模擬設定。", 415)
                    try:
                        payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as error:
                        raise RequestError("模擬設定格式錯誤。", 400) from error
                data = api.dispatch(self.command, self.path, payload, token)
                self.reply(200, data)
            except RequestError as error:
                self.reply(error.status, {"error": str(error)})
            except (ValueError, TypeError) as error:
                self.reply(422, {"error": str(error)})
            except Exception:
                traceback.print_exc()
                self.reply(500, {"error": "模型計算未完成，請查看模型服務視窗。"})

        do_GET = request
        do_POST = request

        def do_OPTIONS(self):
            self.reply(405, {"error": "此服務由網站伺服器呼叫。"})

    return Handler


def serve(data_dir: Path, port: int, open_page: bool):
    print("[1/2] 載入模型及核對每日行情，請稍候…", flush=True)
    token = service_token()
    api = ModelAPI(data_dir, token)
    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False
    with Server(("127.0.0.1", port), make_handler(api, port)) as server:
        print("[2/2] 模型服務已啟動", flush=True)
        print(f"可模擬：2025-01-01 至 {api.days[-1]} · AWFT · 每日重新推論", flush=True)
        print("請保持這個視窗開啟，再到網站的「資金模擬」輸入本金與日期。", flush=True)
        if open_page:
            installation = ROOT / "website_installation.json"
            if installation.is_file():
                info = json.loads(installation.read_text(encoding="utf-8"))
                webbrowser.open(info["url"])
        try:
            server.serve_forever(poll_interval=.5)
        except KeyboardInterrupt:
            print("\n模型服務已停止。", flush=True)


def stdio(data_dir: Path):
    # Internal QA transport; dispatch and model engine are the production code.
    with contextlib.redirect_stdout(sys.stderr):
        api = ModelAPI(data_dir, service_token())
    for line in sys.stdin:
        request = {}
        try:
            request = json.loads(line)
            value = api.dispatch(request["method"], request["path"], request.get("payload"), api.token)
            response = {"id": request["id"], "status": 200, "data": value}
        except RequestError as error:
            response = {"id": request.get("id"), "status": error.status, "data": {"error": str(error)}}
        except (ValueError, TypeError) as error:
            response = {"id": request.get("id"), "status": 422, "data": {"error": str(error)}}
        except Exception:
            traceback.print_exc(file=sys.stderr)
            response = {"id": request.get("id"), "status": 500, "data": {"error": "模型服務未完成計算。"}}
        print(json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":")), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="網站使用的本機逐日模型服務。")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data_2026")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--open-page", action="store_true")
    parser.add_argument("--stdio", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        print("模型服務連接埠不合法。", file=sys.stderr)
        return 1
    try:
        if args.stdio:
            stdio(args.data_dir)
        else:
            serve(args.data_dir, args.port, args.open_page)
        return 0
    except OSError as error:
        if getattr(error, "winerror", None) == 10048 or getattr(error, "errno", None) == 98:
            print("模型服務連接埠已被使用。如果舊的模型服務視窗仍開著，直接使用網站即可。", file=sys.stderr)
        else:
            traceback.print_exc()
        return 1
    except Exception:
        traceback.print_exc()
        print("模型服務未啟動，請保留此畫面，確認前面三步已成功。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

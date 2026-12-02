"""Causal, stateful portfolio simulation with the existing trained policy.

Prices and quantities use the original model's adjusted-price convention.
This is an offline research simulator, not an order routing application.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import sys
import traceback
import webbrowser
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
FEE_RATE = 0.001
HMAX = 100
VIX_LIMIT = 70.0


def iso_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("日期請使用 YYYY-MM-DD，例如 2026-01-02。") from error
    if parsed.isoformat() != value:
        raise ValueError("日期請使用完整 YYYY-MM-DD。")
    return value


def load_market(data_dir: Path):
    from prepare_2026 import INDICATORS, DATA_COLUMNS, technical_features, turbulence_series, validate_model_data, validate_prices
    import exchange_calendars as xcals

    if importlib.metadata.version("stockstats") != "0.6.5":
        raise ValueError("請先執行 RUN_PREPARE_2026.bat，準備相容的資料處理套件。")
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    report = json.loads((data_dir / "data_ready.json").read_text(encoding="utf-8"))
    if report.get("status") != "ready" or report.get("schema_version") != 1:
        raise ValueError("第二步資料尚未準備完成。")
    if report.get("stock_order") != manifest["tickers"] or report.get("indicator_order") != INDICATORS:
        raise ValueError("資料的股票或指標順序與模型不相符。")
    model_path = ROOT / "models" / "agent_reinforce.pt"
    model_sha = hashlib.sha256(model_path.read_bytes()).hexdigest()
    if model_sha != manifest["model_sha256"] or model_sha != report["model_sha256"]:
        raise ValueError("模型檔與前兩步檢查的模型不一致。")
    for name in ["model_input.csv", "prices_snapshot.csv"]:
        content = (data_dir / name).read_bytes()
        if hashlib.sha256(content).hexdigest() != report["files"][name]["sha256"]:
            raise ValueError(f"{name} 與第二步完成報告不一致，請重新執行第二步。")
    saved = pd.read_csv(data_dir / "model_input.csv", dtype={"date": str, "tic": str})
    snapshot = pd.read_csv(data_dir / "prices_snapshot.csv", dtype={"date": str, "tic": str})
    tickers = manifest["tickers"]
    if set(snapshot.tic) != {*tickers, "^VIX"}:
        raise ValueError("行情快照的股票清單不正確。")
    calendar = xcals.get_calendar("XNYS", start="2022-01-01", end=report["last_date"])
    all_sessions = calendar.sessions_in_range(calendar.first_session, report["last_date"]).strftime("%Y-%m-%d").tolist()
    for ticker in [*tickers, "^VIX"]:
        validate_prices(snapshot.loc[snapshot.tic == ticker], ticker, all_sessions)
    target = [day for day in all_sessions if day >= "2025-01-01"]
    # Recompute from ONE price vintage to support 2025 -> 2026 without annual resets.
    prices = snapshot.loc[snapshot.tic.isin(tickers)].copy()
    features = technical_features(prices, tickers)
    vix = snapshot.loc[snapshot.tic == "^VIX", ["date", "close"]].rename(columns={"close": "vix"})
    features = features.merge(vix, on="date", how="left", validate="many_to_one")
    features = features.merge(turbulence_series(prices), on="date", how="left", validate="many_to_one")
    features = features.loc[features.date.isin(target), DATA_COLUMNS].sort_values(["date", "tic"]).reset_index(drop=True)
    validate_model_data(features, tickers, target)
    saved_sessions = [day for day in target if report["first_date"] <= day <= report["last_date"]]
    validate_model_data(saved, tickers, saved_sessions)
    rebuilt = features.loc[features.date.isin(saved_sessions)].reset_index(drop=True)
    numeric = [column for column in DATA_COLUMNS if column not in ["date", "tic"]]
    if not np.allclose(rebuilt[numeric].to_numpy(), saved[numeric].to_numpy(), rtol=1e-8, atol=1e-8):
        raise ValueError("重算的特徵與第二步檔案不一致，請保留錯誤訊息。")
    return features, manifest, report


def load_policy(manifest: dict) -> Callable[[np.ndarray], np.ndarray]:
    import torch
    from reinforce import ReinforceAgent

    torch.set_num_threads(1)
    payload = torch.load(ROOT / "models" / "agent_reinforce.pt", weights_only=True, map_location="cpu")
    if payload["state_dim"] != 301 or payload["action_dim"] != 30:
        raise ValueError("模型維度不正確。")
    agent = ReinforceAgent(state_dim=301, action_dim=30, hidden_dim=payload["hidden_dim"], seed=payload["seed"], device="cpu")
    agent.policy.load_state_dict(payload["policy_state_dict"], strict=True)
    agent.policy.eval()

    def predict(observation: np.ndarray) -> np.ndarray:
        result, _ = agent.predict(observation, deterministic=True)
        return np.asarray(result, dtype=float).reshape(-1)
    return predict


@dataclass
class Account:
    cash: float
    shares: np.ndarray
    basis: np.ndarray
    realized: float = 0.0
    fees: float = 0.0
    trades: list[dict] = field(default_factory=list)

    @classmethod
    def open(cls, initial_cash: float, count: int):
        if not math.isfinite(initial_cash) or initial_cash <= 0:
            raise ValueError("初始資金必須是大於 0 的有限數字。")
        return cls(float(initial_cash), np.zeros(count, dtype=np.int64), np.zeros(count, dtype=float))

    def check(self):
        if not math.isfinite(self.cash) or self.cash < -1e-7 or np.any(self.shares < 0):
            raise ArithmeticError("帳戶現金或持股不合法。")
        if not np.isfinite(self.basis).all() or np.any(self.basis < -1e-7):
            raise ArithmeticError("帳戶持股成本不合法。")
        if self.cash < 0:
            self.cash = 0.0

    def trade(self, index: int, quantity: int, price: float, execution_date: str, order: dict, ticker: str, fee_rate: float):
        requested = int(quantity)
        if quantity == 0:
            return 0, "hold"
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"{ticker} 成交價不合法。")
        if quantity > 0:
            available = int(math.floor(self.cash / (price * (1 + fee_rate))))
            units = min(quantity, available)
            if units <= 0:
                return 0, "insufficient_cash"
            gross = units * price
            fee = gross * fee_rate
            change = -(gross + fee)
            self.cash += change
            self.shares[index] += units
            self.basis[index] += gross + fee
            realized = 0.0
            reason = "filled" if units == requested else "partial_insufficient_cash"
        else:
            units = min(abs(quantity), int(self.shares[index]))
            if units <= 0:
                return 0, "no_position"
            cost = self.basis[index] * units / int(self.shares[index])
            gross = units * price
            fee = gross * fee_rate
            change = gross - fee
            realized = change - cost
            self.cash += change
            self.shares[index] -= units
            self.basis[index] -= cost
            if self.shares[index] == 0:
                self.basis[index] = 0.0
            self.realized += realized
            reason = "filled" if units == abs(requested) else "partial_no_position"
            units = -units
        self.fees += fee
        self.check()
        self.trades.append({
            "decision_date": order["decision_date"], "date": execution_date,
            "ticker": ticker, "side": "Buy" if units > 0 else "Sell", "units": abs(units),
            "price": price, "gross": gross, "fee": fee, "cash_change": change,
            "cash_after": self.cash, "units_after": int(self.shares[index]),
            "realized_pnl": realized, "risk_override": order["risk_override"],
        })
        return units, reason


def make_observation(rows: pd.DataFrame, account: Account, indicators: list[str]) -> np.ndarray:
    observation = np.asarray([account.cash] + rows.close.tolist() + account.shares.tolist()
                             + [float(value) for indicator in indicators for value in rows[indicator]], dtype=np.float32)
    if observation.shape != (301,) or not np.isfinite(observation).all():
        raise ValueError("模型輸入必須為 301 維有限數字。")
    return observation


def simulate(data: pd.DataFrame, manifest: dict, initial_cash: float, requested_start: str, requested_end: str,
             policy: Callable[[np.ndarray], np.ndarray], fee_rate: float = FEE_RATE,
             hmax: int = HMAX, progress: bool = False) -> dict:
    start, end = iso_date(requested_start), iso_date(requested_end)
    if start > end:
        raise ValueError("開始日期不能晚於結束日期。")
    dates = sorted(data.date.unique().tolist())
    if start < "2025-01-01" or end > dates[-1]:
        raise ValueError(f"目前可模擬 2025-01-01 至 {dates[-1]}，請把起訖日期設在此範圍。")
    chosen = [day for day in dates if start <= day <= end]
    if not chosen:
        raise ValueError("所選期間沒有交易日。")
    if not 0 <= fee_rate < 1 or not isinstance(hmax, int) or hmax < 1:
        raise ValueError("交易成本或每檔交易上限不合法。")
    tickers, indicators = manifest["tickers"], manifest["indicators"]
    if len(tickers) != 30 or len(set(tickers)) != 30 or len(indicators) != 8:
        raise ValueError("模型必須使用固定的 30 檔股票與 8 個指標。")
    account = Account.open(initial_cash, len(tickers))
    daily, decisions = [], []
    pending = []
    peak, max_drawdown = float(initial_cash), 0.0
    for day_index, day in enumerate(chosen):
        rows = data.loc[data.date == day].reset_index(drop=True)
        if rows.tic.tolist() != tickers:
            raise ValueError(f"{day} 的股票順序或筆數不完整。")
        opening, closing = rows.open.to_numpy(dtype=float), rows.close.to_numpy(dtype=float)
        if not np.isfinite(opening).all() or not np.isfinite(closing).all() or np.any(opening <= 0) or np.any(closing <= 0):
            raise ValueError(f"{day} 含無效行情。")
        # Execute ONLY yesterday's orders, before reading today's close/features.
        sells = sorted([o for o in pending if o["requested_units"] < 0], key=lambda o: (o["requested_units"], o["index"]))
        buys = sorted([o for o in pending if o["requested_units"] > 0], key=lambda o: (-o["requested_units"], o["index"]))
        for order in sells + buys:
            index = order["index"]
            units, reason = account.trade(index, order["requested_units"], float(opening[index]), day, order, tickers[index], fee_rate)
            order.update({"executed_units": units, "execution_date": day, "status": reason})
        for order in pending:
            if order["requested_units"] == 0:
                order.update({"executed_units": 0, "execution_date": day, "status": "hold"})
        account.check()
        holdings_value = float(account.shares @ closing)
        equity = account.cash + holdings_value
        unrealized = holdings_value - float(account.basis.sum())
        pnl = equity - initial_cash
        if not math.isclose(pnl, account.realized + unrealized, rel_tol=1e-9, abs_tol=1e-6):
            raise ArithmeticError("已實現加未實現損益與總損益不一致。")
        peak = max(peak, equity)
        drawdown = (peak - equity) / peak
        max_drawdown = max(max_drawdown, drawdown)
        daily.append({
            "date": day, "cash": account.cash, "holdings_value": holdings_value, "equity": equity,
            "pnl": pnl, "return_pct": pnl / initial_cash * 100, "drawdown_pct": drawdown * 100,
            "realized_pnl": account.realized, "unrealized_pnl": unrealized, "fees": account.fees,
            "shares": account.shares.tolist(), "basis": account.basis.tolist(), "prices": closing.tolist(),
        })
        observation = make_observation(rows, account, indicators)
        action = np.asarray(policy(observation), dtype=float).reshape(-1)
        if action.shape != (30,) or not np.isfinite(action).all() or np.any(np.abs(action) > 1.000001):
            raise ValueError(f"{day} 的模型動作不合法。")
        quantities = np.trunc(np.clip(action, -1, 1) * hmax).astype(int)
        vix_values = rows.vix.to_numpy(dtype=float)
        if not np.isfinite(vix_values).all() or not np.allclose(vix_values, vix_values[0]):
            raise ValueError(f"{day} 的 VIX 不完整。")
        risk = bool(vix_values[0] >= VIX_LIMIT)
        if risk:
            quantities = -account.shares.copy()
        pending = []
        for index, ticker in enumerate(tickers):
            decision = {
                "decision_date": day, "ticker": ticker, "index": index,
                "cash_at_decision": account.cash, "units_at_decision": int(account.shares[index]),
                "model_action": float(action[index]), "model_requested_units": int(np.trunc(np.clip(action[index], -1, 1) * hmax)),
                "requested_units": int(quantities[index]), "vix": float(vix_values[0]), "risk_override": risk,
                "execution_date": None, "executed_units": 0,
                "status": "end_of_period" if day_index == len(chosen) - 1 else "pending",
            }
            pending.append(decision)
            decisions.append(decision)
        if progress and (day_index == 0 or (day_index + 1) % 25 == 0 or day_index == len(chosen) - 1):
            print(f"[模擬 {day_index + 1}/{len(chosen)}] {day}：總資產 US$ {equity:,.2f}", flush=True)
    last = daily[-1]
    holdings = []
    for index, ticker in enumerate(tickers):
        quantity = int(account.shares[index])
        if quantity:
            value = quantity * last["prices"][index]
            holdings.append({"ticker": ticker, "units": quantity, "average_cost": float(account.basis[index] / quantity),
                             "price": last["prices"][index], "market_value": value, "cost_basis": float(account.basis[index]),
                             "unrealized_pnl": value - float(account.basis[index]), "weight_pct": value / last["equity"] * 100})
    summary = {
        "initial_cash": initial_cash, "final_equity": last["equity"], "final_cash": last["cash"],
        "holdings_value": last["holdings_value"], "pnl": last["pnl"], "return_pct": last["return_pct"],
        "max_drawdown_pct": max_drawdown * 100, "realized_pnl": last["realized_pnl"],
        "unrealized_pnl": last["unrealized_pnl"], "total_fees": account.fees,
        "trade_count": len(account.trades), "decision_count": len(chosen), "trading_days": len(chosen),
        "pending_last_day_orders": sum(order["requested_units"] != 0 for order in pending),
        "insufficient_cash_orders": sum(order["status"] in ["insufficient_cash", "partial_insufficient_cash"] for order in decisions),
    }
    return {
        "schema_version": 1, "status": "complete", "model": "AWFT", "mode": "daily_model_inference",
        "requested_start": start, "requested_end": end, "actual_start": chosen[0], "actual_end": chosen[-1],
        "tickers": tickers, "summary": summary, "daily": daily, "trades": account.trades,
        "decisions": decisions, "holdings": sorted(holdings, key=lambda item: -item["market_value"]),
        "rules": {
            "decision": "daily close with current cash and positions", "execution": "next session adjusted open",
            "first_day": "cash only; first decision after close", "final_day": "no forced liquidation; last decision remains unexecuted",
            "price_basis": "Yahoo dividend/split-adjusted OHLC, matching model input; quantities are simulation units",
            "dividend_accounting": "reflected through adjusted price series; not credited as separate cash",
            "fee_rate_each_side": fee_rate, "hmax": hmax, "vix_liquidation_threshold": VIX_LIMIT,
            "risk_timing": "previous decision close VIX; execute liquidation at next open",
            "buy_priority": "descending requested units, ties by fixed ticker order; sell first",
            "cost_basis": "weighted average including buy fees; realized proceeds net of sell fees",
            "max_drawdown": "daily close equity including initial cash baseline", "account_reset": "never within the selected period",
            "leverage": False, "short_selling": False, "slippage_rate": 0,
        },
    }


def save_result(result: dict, data_report: dict, output: Path) -> Path:
    from prepare_2026 import atomic_bytes, json_bytes

    output.mkdir(parents=True, exist_ok=False)
    result["source"] = {
        "model_sha256": data_report["model_sha256"], "model_source_commit": data_report["model_source_commit"],
        "data_created_at_utc": data_report["created_at_utc"], "input_files": data_report["files"],
        "created_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
        "versions": {package: importlib.metadata.version(package) for package in ["numpy", "pandas", "stockstats", "torch"]},
    }
    daily = pd.DataFrame([{key: value for key, value in row.items() if key not in ["shares", "basis", "prices"]} for row in result["daily"]])
    trade_columns = ["decision_date", "date", "ticker", "side", "units", "price", "gross", "fee", "cash_change", "cash_after", "units_after", "realized_pnl", "risk_override"]
    holding_columns = ["ticker", "units", "average_cost", "price", "market_value", "cost_basis", "unrealized_pnl", "weight_pct"]
    files = {
        "simulation_result.json": json_bytes(result),
        "daily_assets.csv": daily.to_csv(index=False, lineterminator="\n").encode("utf-8-sig"),
        "trades.csv": pd.DataFrame(result["trades"], columns=trade_columns).to_csv(index=False, lineterminator="\n").encode("utf-8-sig"),
        "holdings.csv": pd.DataFrame(result["holdings"], columns=holding_columns).to_csv(index=False, lineterminator="\n").encode("utf-8-sig"),
        "model_decisions.csv": pd.DataFrame(result["decisions"]).drop(columns="index").to_csv(index=False, lineterminator="\n").encode("utf-8-sig"),
    }
    template = (ROOT / "simulation_report_template.html").read_text(encoding="utf-8")
    payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    files["result.html"] = template.replace("__SIMULATION_DATA__", payload).encode("utf-8")
    for name, content in files.items():
        atomic_bytes(output / name, content)
    completion = {"status": "complete", "schema_version": 1, "files": {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)} for name, content in files.items()}, "summary": result["summary"]}
    atomic_bytes(output / "simulation_complete.json", json_bytes(completion))
    return output / "result.html"


def main() -> int:
    parser = argparse.ArgumentParser(description="以既有模型、每日市場與當前帳戶狀態，重新逐日推論。")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data_2026")
    parser.add_argument("--initial-cash", type=float)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--open-report", action="store_true")
    args = parser.parse_args()
    try:
        print("[1/3] 核對模型、資料完整性與相同還原基準的技術指標…", flush=True)
        data, manifest, report = load_market(args.data_dir)
        default_start = report["first_date"]
        last = report["last_date"]
        print(f"\n可模擬日期：{data.date.min()} 至 {last}（週末／假日取所選期間內的交易日）。", flush=True)
        print("本版使用原模型的還原價格，股數為模擬股數。收盤決策，下一交易日開盤成交。", flush=True)
        initial_cash = args.initial_cash
        if initial_cash is None:
            text = input("初始資金（美元，直接 Enter 使用 10000）：").strip()
            initial_cash = float(text.replace(",", "")) if text else 10000.0
        start = args.start or input(f"開始日期（直接 Enter 使用 {default_start}）：").strip() or default_start
        end = args.end or input(f"結束日期（直接 Enter 使用 {last}）：").strip() or last
        print("[2/3] 逐日推論與帳戶模擬…", flush=True)
        policy = load_policy(manifest)
        result = simulate(data, manifest, initial_cash, start, end, policy, progress=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        output = args.output_dir or ROOT / "simulation_output" / f"run_{stamp}"
        print("[3/3] 寫入資產曲線、持股與交易明細…", flush=True)
        page = save_result(result, report, output)
        summary = result["summary"]
        print("\n========== 逐日模型模擬成功 ==========", flush=True)
        print(f"實際期間：{result['actual_start']} 至 {result['actual_end']} / {summary['trading_days']} 個交易日")
        print(f"初始資金：US$ {summary['initial_cash']:,.2f}")
        print(f"期末總資產：US$ {summary['final_equity']:,.2f}")
        print(f"剩餘現金：US$ {summary['final_cash']:,.2f} / 持股市值：US$ {summary['holdings_value']:,.2f}")
        print(f"總損益：US$ {summary['pnl']:,.2f} / 報酬率：{summary['return_pct']:.2f}%")
        print(f"已實現：US$ {summary['realized_pnl']:,.2f} / 未實現：US$ {summary['unrealized_pnl']:,.2f}")
        print(f"收盤最大回落：{summary['max_drawdown_pct']:.2f}% / 已成交 {summary['trade_count']} 筆")
        print(f"結果網頁：{page.resolve()}")
        print("結果已存檔；可在 simulation_output 中開啟本次資料夾的 result.html。", flush=True)
        if args.open_report:
            try:
                webbrowser.open(page.resolve().as_uri())
            except Exception:
                print("瀏覽器未自動開啟，請自行按兩下 result.html。")
        return 0
    except Exception:
        print("\n模擬未完成，請保留 simulate_account.log 與最後錯誤訊息。", file=sys.stderr, flush=True)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

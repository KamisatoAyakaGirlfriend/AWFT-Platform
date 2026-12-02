"""Export the existing next-open simulator to the 2026 overview, without DB access."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIELDS = ["stock", "date", "signal", "executed_shares", "trade_price",
          "prev_total_asset", "cash_flow_ratio", "portfolio_weight"]


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def number(value, name, minimum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} 必須是有限數字。")
    value = float(value)
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} 小於允許範圍。")
    return value


def integer(value, name, minimum=None):
    n = number(value, name, minimum)
    if n != math.trunc(n) or abs(n) > 2147483647:
        raise ValueError(f"{name} 不是有效的整數股數。")
    return int(n)


def near(a, b, name):
    if not math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-6):
        raise ValueError(f"{name} 核對失敗：{a} / {b}。")


def build_snapshots(result, data_report, manifest):
    """Independently replay actual fills, then validate every closing snapshot."""
    tickers = result["tickers"]
    if (tickers != manifest["tickers"] or len(tickers) != 30 or len(set(tickers)) != 30
            or any(not re.fullmatch(r"[A-Z]{1,5}", t) for t in tickers)):
        raise ValueError("股票清單不是模型固定的 30 檔。")
    if data_report["model_sha256"] != manifest["model_sha256"]:
        raise ValueError("模型與資料準備報告不一致。")
    if data_report.get("year") != 2026:
        raise ValueError("請先執行 RUN_PREPARE_2026.bat，準備 2026 年資料。")
    daily = result["daily"]
    if not daily or daily[0]["date"] != data_report["first_date"]:
        raise ValueError("必須從資料準備報告中的 2026 年第一個交易日開始。")
    if daily[-1]["date"] > data_report["last_date"]:
        raise ValueError("模擬期間超過已準備的行情。")
    initial = number(result["summary"]["initial_cash"], "初始資金", 1)
    fee_rate = number(result["rules"]["fee_rate_each_side"], "手續費率", 0)
    if fee_rate >= 1 or result["rules"]["execution"] != "next session adjusted open":
        raise ValueError("匯出工具需要第三步的次日開盤成交規則。")
    dates = [d["date"] for d in daily]
    if dates != sorted(set(dates)) or any(not re.fullmatch(r"2026-\d{2}-\d{2}", d) for d in dates):
        raise ValueError("日期必須是不重複、依序排列的 2026 年交易日。")
    for d in dates:
        datetime.strptime(d, "%Y-%m-%d")
    fills = {}
    for trade in result["trades"]:
        key = (trade["date"], trade["ticker"])
        if key in fills or trade["date"] not in dates or trade["ticker"] not in tickers:
            raise ValueError("成交日期、股票或同日成交筆數不符合模擬器規則。")
        if trade["side"] not in ["Buy", "Sell"]:
            raise ValueError("成交方向不合法。")
        if trade["date"] == dates[0] or trade["decision_date"] != dates[dates.index(trade["date"]) - 1]:
            raise ValueError("成交必須來自前一交易日的決策。")
        fills[key] = trade
    cash, previous_asset = initial, initial
    holdings = dict.fromkeys(tickers, 0)
    previous_prices = None
    snapshots, all_rows = [], []
    for d in daily:
        day = d["date"]
        if len(d["shares"]) != 30 or len(d["prices"]) != 30:
            raise ValueError(f"{day} 的持股或收盤價不完整。")
        closing = [number(p, f"{day} 收盤價", 1e-12) for p in d["prices"]]
        shares = [integer(q, f"{day} 持股", 0) for q in d["shares"]]
        rows, counts = [], {"Buy": 0, "Sell": 0, "Hold": 0}
        for i, ticker in enumerate(tickers):
            fill = fills.get((day, ticker))
            units = 0
            trade_price = closing[i]
            if fill is not None:
                units = integer(fill["units"], "成交股數", 1)
                if fill["side"] == "Sell":
                    units = -units
                trade_price = number(fill["price"], "成交價格", 1e-12)
                gross = abs(units) * trade_price
                near(number(fill["gross"], "成交金額", 0), gross, "成交金額")
                near(number(fill["fee"], "費用", 0), gross * fee_rate, "成交費用")
                expected_change = -units * trade_price - gross * fee_rate
                near(number(fill["cash_change"], "現金變化"), expected_change, "成交現金流")
                cash += expected_change
            holdings[ticker] += units
            if holdings[ticker] < 0 or holdings[ticker] != shares[i]:
                raise ValueError(f"{day} {ticker} 的累積成交與持股不一致。")
            reference = previous_prices[i] if previous_prices is not None else closing[i]
            signal = "Buy" if units > 0 else "Sell" if units < 0 else "Hold"
            counts[signal] += 1
            rows.append({"stock": ticker, "date": day, "signal": signal,
                         "executed_shares": units, "trade_price": trade_price,
                         "prev_total_asset": previous_asset,
                         "cash_flow_ratio": -units * reference / previous_asset,
                         "actual_cash_flow_ratio": -units * trade_price / previous_asset,
                         "reference_price": reference, "close_price": closing[i],
                         "holdings": shares[i], "market_value": shares[i] * closing[i]})
        if cash < -1e-6:
            raise ValueError(f"{day} 的現金為負。")
        saved_cash = number(d["cash"], "每日現金", 0)
        near(cash, saved_cash, f"{day} 現金")
        stock_value = sum(r["market_value"] for r in rows)
        near(stock_value, number(d["holdings_value"], "持股市值", 0), f"{day} 持股市值")
        equity = saved_cash + stock_value
        near(equity, number(d["equity"], "每日總資產", 1e-12), f"{day} 總資產")
        for r in rows:
            r["portfolio_weight"] = r["market_value"] / equity
        near(sum(r["portfolio_weight"] for r in rows) + saved_cash / equity, 1, "配置合計")
        rows.sort(key=lambda r: (-r["portfolio_weight"], r["stock"]))
        snapshots.append({"schema_version": 1, "status": "ok", "date": day,
                          "model": "reinforce", "currency": "USD",
                          "account_mode": "annual_reset_next_open", "rows": rows,
                          "summary": {"total_asset": equity, "cash": saved_cash,
                                      "cash_weight": saved_cash / equity,
                                      "stock_weight": stock_value / equity,
                                      "stock_count": 30, "held_count": sum(q > 0 for q in shares),
                                      "action_counts": counts}})
        all_rows.extend(rows)
        previous_asset, previous_prices = equity, closing
    summary = result["summary"]
    near(snapshots[-1]["summary"]["total_asset"], number(summary["final_equity"], "期末總資產"), "期末總資產")
    near(snapshots[-1]["summary"]["cash"], number(summary["final_cash"], "期末現金"), "期末現金")
    batch_info = {"year": 2026, "initial_cash": initial, "fee_rate": fee_rate,
                  "first_date": dates[0], "last_date": dates[-1],
                  "model_sha256": manifest["model_sha256"],
                  "model_train_period": manifest.get("train_period", "unknown"),
                  "data_created_at_utc": data_report["created_at_utc"],
                  "data_files": data_report["files"]}
    batch_id = hashlib.sha256(encoded({"source": batch_info, "snapshots": snapshots}).encode()).hexdigest()
    batch_info["batch_id"] = batch_id
    for snapshot in snapshots:
        snapshot["batch_id"] = batch_id
    return all_rows, snapshots, batch_info


def sql_value(value):
    # UTF-8 hex literals avoid dependence on MySQL quote/backslash SQL modes.
    if isinstance(value, str):
        return "CONVERT(0x" + value.encode("utf-8").hex() + " USING utf8mb4)"
    if isinstance(value, int):
        return str(value)
    return repr(number(value, "SQL 數值"))


def insert_rows(table, fields, records, update_fields, chunk=150):
    names = ",".join(f"`{f}`" for f in fields)
    updates = ",".join(f"`{f}`=VALUES(`{f}`)" for f in update_fields)
    for start in range(0, len(records), chunk):
        values = ["(" + ",".join(sql_value(r[f]) for f in fields) + ")" for r in records[start:start+chunk]]
        yield f"INSERT INTO `{table}` ({names}) VALUES\n" + ",\n".join(values) + "\nON DUPLICATE KEY UPDATE " + updates + ";\n"


def make_sql(rows, snapshots, batch):
    parts = ["-- AWFT 2026 overview export. Only 2026 reinforce keys are inserted/updated.\n",
             "USE `us`;\nSET NAMES utf8mb4;\n",
             "CREATE TABLE IF NOT EXISTS `awft_overview_batches` (\n"
             "`year` SMALLINT NOT NULL PRIMARY KEY, `batch_id` CHAR(64) NOT NULL,\n"
             "`first_date` DATE NOT NULL, `last_date` DATE NOT NULL,\n"
             "`initial_cash` DOUBLE NOT NULL, `fee_rate` DOUBLE NOT NULL,\n"
             "`model_sha256` CHAR(64) NOT NULL, `data_created_at_utc` VARCHAR(64) NOT NULL\n"
             ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;\n",
             "CREATE TABLE IF NOT EXISTS `awft_overview_snapshots` (\n"
             "`date` DATE NOT NULL PRIMARY KEY, `batch_id` CHAR(64) NOT NULL, `payload` LONGTEXT NOT NULL\n"
             ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;\nSTART TRANSACTION;\n"]
    parts.extend(insert_rows("reinforce", FIELDS, rows, FIELDS[2:]))
    records = [{"date": s["date"], "batch_id": batch["batch_id"], "payload": encoded(s)} for s in snapshots]
    parts.extend(insert_rows("awft_overview_snapshots", ["date", "batch_id", "payload"], records,
                             ["batch_id", "payload"], chunk=1))
    batch_fields = ["year", "batch_id", "first_date", "last_date", "initial_cash", "fee_rate",
                    "model_sha256", "data_created_at_utc"]
    parts.extend(insert_rows("awft_overview_batches", batch_fields, [batch], batch_fields[1:]))
    parts.append("COMMIT;\n")
    return "".join(parts)


def write_outputs(result, report, manifest, output):
    rows, snapshots, batch = build_snapshots(result, report, manifest)
    sql = make_sql(rows, snapshots, batch)
    csv_file = io.StringIO(newline="")
    writer = csv.DictWriter(csv_file, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    output.mkdir(parents=True, exist_ok=False)
    files = {"01_import_2026.sql": sql.encode("utf-8"),
             "reinforce_2026.csv": csv_file.getvalue().encode("utf-8-sig"),
             "daily_portfolio_2026.json": encoded(snapshots).encode("utf-8")}
    for name, content in files.items():
        (output / name).write_bytes(content)
    completion = {"status": "complete", **batch, "trading_days": len(snapshots),
                  "reinforce_records": len(rows), "last_day": snapshots[-1]["summary"],
                  "cash_flow_definition": "signed filled units valued at previous close / previous closing equity; fees excluded",
                  "files": {n: {"bytes": len(v), "sha256": hashlib.sha256(v).hexdigest()} for n, v in files.items()}}
    (output / "export_complete.json").write_text(json.dumps(completion, ensure_ascii=False, indent=2), encoding="utf-8")
    return completion


def main():
    parser = argparse.ArgumentParser(description="產生 2026 年 AWFT 總覽匯入檔。")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data_2026")
    parser.add_argument("--initial-cash", type=float, default=1000000.0)
    parser.add_argument("--end")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    try:
        print("[1/3] 核對既有模型與 2026 行情…", flush=True)
        from account_simulator import load_market, load_policy, simulate
        data, manifest, report = load_market(args.data_dir)
        if report.get("year") != 2026 or not report["first_date"].startswith("2026-"):
            raise ValueError("請先執行 RUN_PREPARE_2026.bat，完成 2026 年資料準備。")
        if not re.fullmatch(r"20\d{2}-20\d{2}", manifest.get("train_period", "")) or int(manifest["train_period"][-4:]) >= 2026:
            raise ValueError("請核對模型訓練期間，必須結束於 2026 年以前。")
        end = args.end or report["last_date"]
        if not report["first_date"] <= end <= report["last_date"] or not end.startswith("2026-"):
            raise ValueError("結束日期必須在已準備的 2026 年資料範圍。")
        print(f"[2/3] 年度獨立模擬：US$ {args.initial_cash:,.2f}、零持股；{report['first_date']} 至 {end}", flush=True)
        result = simulate(data, manifest, args.initial_cash, report["first_date"], end, load_policy(manifest), progress=True)
        print("[3/3] 獨立核對現金、成交、持股與權重，再匯出 SQL…", flush=True)
        output = args.output_dir or ROOT / "overview_2026_output" / datetime.now().strftime("run_%Y%m%d_%H%M%S_%f")
        completed = write_outputs(result, report, manifest, output)
        print("\n========== 2026 總覽匯出成功 ==========", flush=True)
        print(f"期間：{completed['first_date']} 至 {completed['last_date']} / {completed['trading_days']} 個交易日")
        print(f"reinforce 資料：{completed['reinforce_records']} 筆；期末現金：US$ {completed['last_day']['cash']:,.2f}")
        print(f"匯入檔：{(output / '01_import_2026.sql').resolve()}")
        print("接著執行 INSTALL_OVERVIEW_2026.bat，再到 phpMyAdmin 選 us，匯入上述 SQL。", flush=True)
        return 0
    except Exception:
        traceback.print_exc()
        print("\n匯出未完成。請保留最後錯誤畫面。", file=sys.stderr, flush=True)
        return 1



# AWFT_NEXT_PLAN_2026_V1: preserve the original overview, additionally export pending plans.
_awft_plan_original_write_outputs = write_outputs
def write_outputs(result, data_report, manifest, output):
    completion = _awft_plan_original_write_outputs(result, data_report, manifest, output)
    from awft_next_plan import write_plan_export
    return write_plan_export(result, data_report, manifest, output, completion)


if __name__ == "__main__":
    raise SystemExit(main())

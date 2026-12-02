"""Publish the existing close policy's pending orders; never read future fills."""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

VERSION = "AWFT_NEXT_PLAN_2026_V1"
EXPORT_NAME = "next_plans_2026.json"


def encode(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")


def atomic(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".awft_plan_", suffix=".tmp", delete=False) as f:
        temporary = Path(f.name)
        f.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def finite(value, name, minimum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} 必須是有限數字。")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} 超出範圍。")
    return float(value)


def units(value, name, minimum=None):
    n = finite(value, name, minimum)
    if n != math.trunc(n):
        raise ValueError(f"{name} 必須是整數。")
    return int(n)


def utc(value=None):
    value = datetime.now(timezone.utc) if value is None else value
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("發布時間必須包含時區。")
    return value.astimezone(timezone.utc)


def market_calendar():
    import exchange_calendars as xcals
    # Include the following year to resolve the actual next session at year end.
    return xcals.get_calendar("XNYS", start="2025-12-01", end="2027-01-15")


def build_plans(result, report, manifest, *, generated_at=None, calendar=None):
    """Use only each decision day's closing account and whitelisted action fields.

    Execution fields in result['decisions'] may describe later actual fills.
    They are intentionally never consulted here, including in historical replay.
    """
    calendar = calendar if calendar is not None else market_calendar()
    generated = utc(generated_at)
    tickers = manifest["tickers"]
    if len(tickers) != 30 or len(set(tickers)) != 30 or tickers != result["tickers"]:
        raise ValueError("計畫需要模型固定的 30 檔股票。")
    if report.get("year") != 2026 or report["model_sha256"] != manifest["model_sha256"]:
        raise ValueError("計畫資料年份或模型檢查碼不一致。")
    if result["rules"]["execution"] != "next session adjusted open":
        raise ValueError("計畫需要收盤決策、下一交易日開盤成交規則。")
    fee = finite(result["rules"]["fee_rate_each_side"], "費用率", 0)
    hmax = units(result["rules"]["hmax"], "每檔上限", 1)
    if fee >= 1:
        raise ValueError("費用率必須小於 1。")
    grouped = {}
    for decision in result["decisions"]:
        key = (decision["decision_date"], decision["ticker"])
        if key in grouped:
            raise ValueError("同日股票決策重複。")
        grouped[key] = decision
    plans = []
    for day in result["daily"]:
        source = day["date"]
        if not source.startswith("2026-"):
            raise ValueError("此版只發布 2026 年年度帳戶的計畫。")
        target = calendar.next_session(source).strftime("%Y-%m-%d")
        if not target.startswith("2026-"):
            # Do not silently carry an annually-reset 2026 account into 2027.
            continue
        source_close = utc(calendar.session_close(source).to_pydatetime())
        target_open = utc(calendar.session_open(target).to_pydatetime())
        if generated < source_close:
            raise ValueError("資料日期尚未收盤，不能發布該日收盤計畫。")
        cash = finite(day["cash"], "決策現金", 0)
        prices = [finite(p, "參考收盤價", 1e-12) for p in day["prices"]]
        shares = [units(q, "決策持股", 0) for q in day["shares"]]
        if len(prices) != 30 or len(shares) != 30:
            raise ValueError("決策日的價格或持股不完整。")
        equity = cash + sum(q * p for q, p in zip(shares, prices))
        if not math.isclose(equity, finite(day["equity"], "決策總資產", 1e-12), abs_tol=1e-6, rel_tol=1e-10):
            raise ValueError("決策日總資產核對失敗。")
        rows = []
        for i, ticker in enumerate(tickers):
            decision = grouped[(source, ticker)]
            if decision["index"] != i or decision["units_at_decision"] != shares[i] or not math.isclose(decision["cash_at_decision"], cash, abs_tol=1e-6):
                raise ValueError("決策與當日收盤帳戶不一致。")
            action = finite(decision["model_action"], "模型 action")
            if abs(action) > 1.000001:
                raise ValueError("模型 action 超出範圍。")
            model_quantity = math.trunc(max(-1, min(1, action)) * hmax)
            risk = bool(decision["risk_override"])
            request = -shares[i] if risk else model_quantity
            if request != decision["requested_units"] or model_quantity != decision["model_requested_units"]:
                raise ValueError("模型股數或風控股數不一致。")
            rows.append({"stock": ticker, "model_action": action,
                         "model_requested_units": model_quantity, "requested_units": request,
                         "risk_override": risk, "reference_price": prices[i],
                         "holdings_before": shares[i], "estimated_units": 0,
                         "estimate_reason": "hold", "estimated_fee": 0.0})
        # Reproduce the account simulator's sell-first, requested-unit priority.
        sell_indices = sorted((i for i, r in enumerate(rows) if r["requested_units"] < 0), key=lambda i: (rows[i]["requested_units"], i))
        buy_indices = sorted((i for i, r in enumerate(rows) if r["requested_units"] > 0), key=lambda i: (-rows[i]["requested_units"], i))
        fees = 0.0
        for i in sell_indices + buy_indices:
            row = rows[i]
            request, price = row["requested_units"], prices[i]
            if request < 0:
                filled = -min(-request, shares[i])
                reason = "no_position" if filled == 0 else "partial_no_position" if filled != request else "estimated"
            else:
                affordable = max(0, math.floor(cash / (price * (1 + fee))))
                filled = min(request, affordable)
                reason = "insufficient_cash" if filled == 0 else "partial_insufficient_cash" if filled != request else "estimated"
            cost = abs(filled) * price * fee
            cash -= filled * price + cost
            if -1e-8 < cash < 0:
                cash = 0.0
            shares[i] += filled
            fees += cost
            row.update(estimated_units=filled, estimate_reason=reason, estimated_fee=cost)
        projected = cash + sum(q * p for q, p in zip(shares, prices))
        if cash < 0 or projected <= 0 or not math.isclose(projected, equity - fees, abs_tol=1e-6, rel_tol=1e-10):
            raise ValueError("預估現金或費用核對失敗。")
        for i, row in enumerate(rows):
            row.update(estimated_holdings=shares[i], estimated_market_value=shares[i] * prices[i],
                       estimated_weight=shares[i] * prices[i] / projected)
        candidates = sorted((r for r in rows if r["requested_units"] > 0), key=lambda r: (-r["model_action"], tickers.index(r["stock"])))
        plans.append({"schema_version": 1, "status": "ok", "kind": "next_session_plan",
                      "source_date": source, "target_date": target,
                      "source_close_utc": source_close.isoformat(), "target_open_utc": target_open.isoformat(),
                      "generated_at_utc": generated.isoformat(),
                      "record_type": "published_before_open" if generated < target_open else "historical_reconstruction",
                      "model": "AWFT", "model_sha256": manifest["model_sha256"],
                      "account_mode": "annual_reset_next_open", "currency": "USD",
                      "initial_cash": result["summary"]["initial_cash"],
                      "data_created_at_utc": report["created_at_utc"], "rows": rows,
                      "buy_candidates": [r["stock"] for r in candidates],
                      "summary": {"reference_equity": equity, "cash_before": day["cash"],
                                  "estimated_equity": projected, "estimated_cash": cash,
                                  "estimated_cash_weight": cash / projected, "estimated_fees": fees,
                                  "held_count": sum(q > 0 for q in shares),
                                  "buy_requests": len(buy_indices), "sell_requests": len(sell_indices),
                                  "estimated_buy_count": sum(r["estimated_units"] > 0 for r in rows)},
                      "rules": {"version": VERSION, "reference": "decision-day adjusted close",
                                "execution": "next session adjusted open", "fee_rate_each_side": fee,
                                "ranking": "positive risk-adjusted requested units; descending raw model action",
                                "quantities": "adjusted-price simulation units"}})
    return plans


def write_plan_export(result, report, manifest, output, completion):
    output = Path(output)
    plans = build_plans(result, report, manifest)
    content = encode({"schema_version": 1, "batch_id": completion["batch_id"],
                      "source_last_date": completion["last_date"], "plans": plans})
    atomic(output / EXPORT_NAME, content)
    completion["files"][EXPORT_NAME] = {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    atomic(output / "export_complete.json", encode(completion))
    print(f"已另行匯出 {len(plans)} 份下一交易日計畫（尚未成交；歷史資料標示為重建）。", flush=True)
    return completion


def publish_export(output, website):
    """Append immutable per-target records after the overview DB commit succeeds."""
    output, website = Path(output), Path(website)
    complete = json.loads((output / "export_complete.json").read_text(encoding="utf-8-sig"))
    raw = (output / EXPORT_NAME).read_bytes()
    entry = complete.get("files", {}).get(EXPORT_NAME, {})
    if entry.get("bytes") != len(raw) or entry.get("sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError("計畫匯出檔未通過完整性檢查。")
    data = json.loads(raw)
    if data["batch_id"] != complete["batch_id"] or data["source_last_date"] != complete["last_date"]:
        raise ValueError("計畫與已完成總覽的來源批次不一致。")
    directory = website / "awft_next_plans"
    directory.mkdir(exist_ok=True)
    created = 0
    targets = set()
    for plan in data["plans"]:
        date = plan["target_date"]
        if datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d") != date or not date.startswith("2026-") or date in targets:
            raise ValueError("計畫的目標交易日不合法或重複。")
        targets.add(date)
        path = directory / ("plan_" + date + ".json")
        if path.is_file():
            previous = json.loads(path.read_text(encoding="utf-8"))
            if previous.get("target_date") != date or previous.get("kind") != "next_session_plan":
                raise ValueError("已保存的計畫紀錄不完整，請保留檔案供檢查。")
            continue  # A later data vintage never rewrites an already published plan.
        atomic(path, encode(plan))
        created += 1
    print(f"下一交易日計畫已發布：新增 {created} 份，既有紀錄保留。", flush=True)
    return {"created": created, "latest_target_date": max(targets) if targets else None}

"""Prepare complete daily market features for the supplied 301-input AWFT model."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import sys
import tempfile
import time
from datetime import date as calendar_date, timedelta
from pathlib import Path

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import yfinance as yf
from stockstats import StockDataFrame

ROOT = Path(__file__).resolve().parent
INDICATORS = ["macd", "boll_ub", "boll_lb", "rsi_30", "cci_30", "dx_30", "close_30_sma", "close_60_sma"]
PRICE_COLUMNS = ["open", "high", "low", "close"]
DATA_COLUMNS = ["date", "tic", "close", "high", "low", "open", "volume", "day", *INDICATORS, "vix", "turbulence"]


def atomic_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def calendar_range(year: int, requested_end: str | None, now=None):
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if now.tzinfo is None:
        raise ValueError("時鐘必須包含時區。")
    now = now.tz_convert("UTC")
    market_today = now.tz_convert("America/New_York").strftime("%Y-%m-%d")
    if year < 2025 or year > int(market_today[:4]):
        raise ValueError("本模型以 2022–2024 訓練，請選擇 2025 年以後、已經有行情的年份。")
    calendar = xcals.get_calendar("XNYS", start="2022-01-01", end=market_today)
    close_column = "close" if "close" in calendar.schedule else "market_close"
    closes = calendar.schedule[close_column]
    if closes.dt.tz is None:
        closes = closes.dt.tz_localize("UTC")
    # Wait for the daily price provider to publish completed-session bars.
    completed = closes.loc[closes + pd.Timedelta(minutes=45) <= now]
    if completed.empty:
        raise ValueError("尚無已完成的交易日。")
    latest = completed.index[-1].strftime("%Y-%m-%d")
    limit = min(latest, f"{year}-12-31")
    if requested_end:
        parsed = pd.Timestamp(requested_end).strftime("%Y-%m-%d")
        if parsed != requested_end or not parsed.startswith(f"{year}-"):
            raise ValueError("結束日期須為所選年份的 YYYY-MM-DD。")
        if requested_end > latest:
            raise ValueError(f"結束日期尚未完成收盤資料發布；目前上限為 {latest}。")
        limit = requested_end
    all_sessions = calendar.sessions_in_range(calendar.first_session, limit).strftime("%Y-%m-%d").tolist()
    target = [date for date in all_sessions if date.startswith(f"{year}-")]
    if not target:
        raise ValueError("所選年份／期間沒有已完成的交易日。")
    return all_sessions, target, now


def normalize_download(frame: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if frame.empty:
        raise ValueError(f"Yahoo 未回傳 {ticker} 行情，可能是暫時限流或網路問題。")
    if isinstance(frame.columns, pd.MultiIndex):
        frame = frame.xs(ticker, axis=1, level=-1)
    required = ["Open", "High", "Low", "Close", "Volume"]
    if ticker != "^VIX":
        required.append("Adj Close")
    absent = [column for column in required if column not in frame]
    if absent:
        raise ValueError(f"{ticker} 缺少欄位：{', '.join(absent)}")
    frame = frame.copy()
    dates = pd.DatetimeIndex(frame.index)
    if dates.tz is not None:
        dates = dates.tz_convert("America/New_York").tz_localize(None)
    result = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "tic": ticker})
    for source, target in [("Open", "open"), ("High", "high"), ("Low", "low"), ("Close", "close")]:
        result["raw_" + target] = pd.to_numeric(frame[source], errors="coerce").to_numpy()
    raw_close = result["raw_close"]
    result["adj_close"] = (pd.to_numeric(frame["Adj Close"], errors="coerce").to_numpy()
                           if ticker != "^VIX" else raw_close)
    result["adjustment_factor"] = result["adj_close"] / raw_close
    for column in PRICE_COLUMNS:
        result[column] = result["raw_" + column] * result["adjustment_factor"]
    result["volume"] = pd.to_numeric(frame["Volume"], errors="coerce").to_numpy()
    result["day"] = dates.dayofweek
    return result.sort_values("date").reset_index(drop=True)


def validate_prices(frame: pd.DataFrame, ticker: str, expected: list[str]) -> None:
    needed = ["date", "tic", *PRICE_COLUMNS, "volume"]
    if any(column not in frame for column in needed):
        raise ValueError(f"{ticker} 的行情欄位不完整。")
    if frame.duplicated(["date", "tic"]).any() or set(frame["tic"]) != {ticker}:
        raise ValueError(f"{ticker} 的股票代號不一致或日期重複。")
    missing = sorted(set(expected) - set(frame["date"]))
    if missing:
        example = "、".join(missing[:8])
        raise ValueError(f"{ticker} 缺少 {len(missing)} 個交易日，例如 {example}。請稍後以重新下載模式執行。")
    values = frame.loc[frame["date"].isin(expected), [*PRICE_COLUMNS, "volume"]].to_numpy(dtype=float)
    if not np.isfinite(values).all() or np.any(values[:, :4] <= 0) or np.any(values[:, 4] < 0):
        raise ValueError(f"{ticker} 有缺值、無限值或無效價格。")
    opening, high, low, close = [values[:, index] for index in range(4)]
    if np.any(high < np.maximum(opening, close) * (1 - 1e-6)) or np.any(low > np.minimum(opening, close) * (1 + 1e-6)):
        raise ValueError(f"{ticker} 的開高低收關係不合法。")


def download_ticker(ticker: str, sessions: list[str], cache_dir: Path, refresh: bool) -> pd.DataFrame:
    token = ticker.replace("^", "INDEX_")
    path, meta_path = cache_dir / f"{token}.csv", cache_dir / f"{token}.json"
    if not refresh and path.is_file() and meta_path.is_file():
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        content = path.read_bytes()
        if metadata.get("sha256") == hashlib.sha256(content).hexdigest():
            frame = pd.read_csv(path, dtype={"date": str, "tic": str})
            validate_prices(frame, ticker, sessions)
            print(f"  使用已下載快取：{ticker}", flush=True)
            return frame
    finish = (calendar_date.fromisoformat(sessions[-1]) + timedelta(days=1)).isoformat()
    last_error = None
    for attempt in range(1, 4):
        try:
            raw = yf.download(ticker, start="2022-01-01", end=finish, auto_adjust=False,
                              progress=False, threads=False, repair=False,
                              multi_level_index=False, timeout=20)
            frame = normalize_download(raw, ticker)
            frame = frame.loc[frame["date"].isin(sessions)].copy().reset_index(drop=True)
            validate_prices(frame, ticker, sessions)
            content = frame.to_csv(index=False, lineterminator="\n").encode("utf-8-sig")
            atomic_bytes(path, content)
            atomic_bytes(meta_path, json_bytes({
                "ticker": ticker, "download_start": "2022-01-01", "end_exclusive": finish,
                "downloaded_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
                "sha256": hashlib.sha256(content).hexdigest(), "provider": "Yahoo Finance / yfinance",
            }))
            return frame
        except Exception as error:
            last_error = error
            print(f"  {ticker} 第 {attempt}/3 次未完成：{error}", flush=True)
            if attempt < 3:
                time.sleep(attempt * 2)
    raise RuntimeError(f"{ticker} 下載／檢查未完成：{last_error}。已完成的其他股票會保留快取，可稍後重跑。")


def technical_features(prices: pd.DataFrame, tickers: list[str]) -> pd.DataFrame:
    groups = []
    for ticker in tickers:
        group = prices.loc[prices["tic"] == ticker, ["date", "tic", *PRICE_COLUMNS, "volume", "day"]].sort_values("date").reset_index(drop=True)
        stock = StockDataFrame.retype(group.copy())
        for indicator in INDICATORS:
            group[indicator] = pd.to_numeric(stock[indicator], errors="coerce").to_numpy()
        groups.append(group)
    # Warm-up rows remain available for indicator calculation. No backward fill.
    return pd.concat(groups, ignore_index=True).sort_values(["date", "tic"]).reset_index(drop=True)


def turbulence_series(prices: pd.DataFrame) -> pd.DataFrame:
    pivot = prices.pivot(index="date", columns="tic", values="close").sort_index()
    returns = pivot.pct_change(fill_method=None)
    output = np.zeros(len(returns), dtype=float)
    positive_count = 0
    for index in range(252, len(returns)):
        history = returns.iloc[index - 252:index]
        history = history.iloc[int(history.isna().sum().min()):].dropna(axis=1)
        current = returns.iloc[index][history.columns] - history.mean(axis=0)
        delta = current.to_numpy(dtype=float)
        covariance = history.cov().to_numpy(dtype=float)
        value = float(delta @ np.linalg.pinv(covariance) @ delta.T)
        if value > 0:
            positive_count += 1
            if positive_count > 2:
                output[index] = value
    return pd.DataFrame({"date": pivot.index, "turbulence": output})


def validate_model_data(data: pd.DataFrame, tickers: list[str], sessions: list[str]) -> None:
    if set(data["date"]) != set(sessions) or data.duplicated(["date", "tic"]).any():
        raise ValueError("輸出的交易日清單不完整或含重複資料。")
    expected = [(date, ticker) for date in sessions for ticker in tickers]
    if list(zip(data["date"], data["tic"])) != expected:
        raise ValueError("資料須依交易日與原模型的 30 檔股票順序排列。")
    columns = [*PRICE_COLUMNS, "volume", *INDICATORS, "vix", "turbulence"]
    matrix = data[columns].to_numpy(dtype=float)
    if not np.isfinite(matrix).all():
        rows = data.loc[~np.isfinite(matrix).all(axis=1), ["date", "tic"]].head(5)
        raise ValueError(f"模型特徵有缺值，不能用 0 或未來值代填：{rows.to_dict('records')}")
    if len(tickers) != 30 or 1 + len(tickers) * (2 + len(INDICATORS)) != 301:
        raise ValueError("股票數量／指標數量與 301 維模型不相符。")


def probe_model(data: pd.DataFrame, manifest: dict) -> list[dict]:
    import torch
    from reinforce import ReinforceAgent

    model_path = ROOT / "models" / "agent_reinforce.pt"
    if hashlib.sha256(model_path.read_bytes()).hexdigest() != manifest["model_sha256"]:
        raise ValueError("模型檔與第一步檢查包不一致。")
    payload = torch.load(model_path, map_location="cpu", weights_only=True)
    if payload["state_dim"] != 301 or payload["action_dim"] != 30:
        raise ValueError("模型維度不相符。")
    agent = ReinforceAgent(state_dim=301, action_dim=30, hidden_dim=payload["hidden_dim"],
                           seed=payload["seed"], device="cpu")
    agent.policy.load_state_dict(payload["policy_state_dict"], strict=True)
    agent.policy.eval()
    dates = sorted(set(data["date"]))
    reports = []
    for date in sorted({dates[0], dates[-1]}):
        rows = data.loc[data["date"] == date]
        observation = ([10000.0] + rows["close"].tolist() + [0] * 30
                       + [float(value) for column in INDICATORS for value in rows[column]])
        obs = np.asarray(observation, dtype=np.float32)
        actions, _ = agent.predict(obs, deterministic=True)
        if obs.shape != (301,) or actions.shape != (1, 30) or not np.isfinite(actions).all() or np.any(np.abs(actions) > 1.000001):
            raise ValueError(f"{date} 的資料未通過模型輸入／輸出檢查。")
        reports.append({"date": date, "state_dim": 301, "action_dim": 30, "status": "passed"})
    return reports


def prepare(year: int, requested_end: str | None, refresh: bool, output_dir: Path | None = None) -> dict:
    if importlib.metadata.version("stockstats") != "0.6.5":
        raise ValueError("技術指標須使用已與原訓練資料核對的 stockstats 0.6.5，請由 RUN_PREPARE_2026.bat 執行。")
    manifest_path = ROOT / "manifest.json"
    if not manifest_path.is_file() or not (ROOT / "reinforce.py").is_file():
        raise ValueError("請把第二步工具放進第一步的 awft_model_check 資料夾，再執行。")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    tickers = manifest["tickers"]
    if len(tickers) != 30 or len(set(tickers)) != 30 or manifest["indicators"] != INDICATORS:
        raise ValueError("第一步的模型設定與資料工具不相符。")
    sessions, target_sessions, now = calendar_range(year, requested_end)
    output_dir = output_dir or ROOT / f"data_{year}"
    cache_dir = ROOT / "market_cache" / f"20220101_{sessions[-1].replace('-', '')}"
    print(f"\n準備期間：{target_sessions[0]} 至 {target_sessions[-1]}（{len(target_sessions)} 個交易日）", flush=True)
    print("另下載 2022 年起的歷史資料，供技術指標與風控暖機。", flush=True)
    downloaded = []
    for index, ticker in enumerate([*tickers, "^VIX"], start=1):
        print(f"[下載 {index}/31] {ticker}", flush=True)
        downloaded.append(download_ticker(ticker, sessions, cache_dir, refresh))
    prices = pd.concat(downloaded[:-1], ignore_index=True).sort_values(["date", "tic"])
    vix = downloaded[-1][["date", "close"]].rename(columns={"close": "vix"})
    print("[計算] 原模型的 8 項技術指標…", flush=True)
    features = technical_features(prices, tickers)
    print("[計算] VIX 與原專案的 turbulence…", flush=True)
    features = features.merge(vix, on="date", how="left", validate="many_to_one")
    features = features.merge(turbulence_series(prices), on="date", how="left", validate="many_to_one")
    data = features.loc[features["date"].isin(target_sessions), DATA_COLUMNS].sort_values(["date", "tic"]).reset_index(drop=True)
    validate_model_data(data, tickers, target_sessions)
    print("[驗證] 使用實際資料抽查第一天與最後一天的 301 維模型輸入…", flush=True)
    probes = probe_model(data, manifest)

    raw_snapshot = pd.concat(downloaded, ignore_index=True).sort_values(["date", "tic"])
    outputs = {
        "model_input.csv": data.to_csv(index=False, lineterminator="\n").encode("utf-8-sig"),
        "prices_snapshot.csv": raw_snapshot.to_csv(index=False, lineterminator="\n").encode("utf-8-sig"),
    }
    versions = {package: importlib.metadata.version(package) for package in ["numpy", "pandas", "yfinance", "stockstats", "exchange-calendars", "torch"]}
    report = {
        "status": "ready", "schema_version": 1, "year": year,
        "created_at_utc": pd.Timestamp.now(tz="UTC").isoformat(), "clock_at_start_utc": now.isoformat(),
        "first_date": target_sessions[0], "last_date": target_sessions[-1],
        "trading_days": len(target_sessions), "stocks": 30, "rows": len(data),
        "stock_order": tickers, "indicator_order": INDICATORS,
        "state_dim": 301, "action_dim": 30, "risk_indicator": "vix", "vix_threshold": 70,
        "warmup_start": sessions[0], "calendar": "XNYS", "publication_buffer_minutes": 45,
        "price_adjustment": "OHLC multiplied by Yahoo Adj Close / Close; original volume retained",
        "missing_value_policy": "fail in target period; no backward fill and no zero-filled prices",
        "snapshot_note": "Prices reflect the adjustment basis at download time; each raw cache includes its retrieval timestamp.",
        "model_sha256": manifest["model_sha256"], "model_source_commit": manifest["source_commit"],
        "model_probes": probes, "versions": versions,
        "files": {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)} for name, content in outputs.items()},
        "note": "資料與特徵準備完成，尚未進行逐日帳戶模擬或計算績效。",
    }
    # Publish the completion report last; downstream tools must verify its checksums.
    for name, content in outputs.items():
        atomic_bytes(output_dir / name, content)
    atomic_bytes(output_dir / "data_ready.json", json_bytes(report))
    print(f"\n========== {year} 資料準備成功 ==========", flush=True)
    print(f"期間：{report['first_date']} 至 {report['last_date']}", flush=True)
    print(f"股票：30 檔 / 交易日：{report['trading_days']} / 資料列：{report['rows']}", flush=True)
    print("每日股票順序、8 項指標、VIX、301 維輸入：檢查通過。", flush=True)
    print("首、末日的模型輸入與 30 個輸出動作：檢查通過。", flush=True)
    print(f"輸出資料夾：{output_dir.resolve()}", flush=True)
    print("這一步完成資料準備，下一步再進行買賣與帳戶模擬。", flush=True)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="準備 AWFT 模型的歷史行情與技術指標，預設為 2026 年。")
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--end", default=None, help="可選的結束日期 YYYY-MM-DD，含該日；仍僅使用已收盤交易日。")
    parser.add_argument("--refresh", action="store_true", help="重新下載，不使用本次區間的股票快取。")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    try:
        prepare(args.year, args.end, args.refresh, args.output_dir)
        return 0
    except Exception:
        import traceback
        print("\n資料準備未完成，請保留錯誤訊息：", file=sys.stderr, flush=True)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Check the supplied checkpoint against the project's original REINFORCE class."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import platform
import sys
from pathlib import Path


def check(cash: float, output_dir: Path) -> None:
    import numpy as np
    import pandas as pd
    import torch
    from reinforce import ReinforceAgent

    root = Path(__file__).resolve().parent
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    checkpoint = root / "models" / "agent_reinforce.pt"
    sample = root / "data" / "sample_market_day.csv"
    for path, key in [(checkpoint, "model_sha256"), (sample, "sample_sha256")]:
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest[key]:
            raise ValueError(f"檔案內容與檢查包不一致：{path.name}。請重新解壓縮完整檢查包。")

    # CPU loading also works for the original checkpoint saved from cuda:0.
    payload = torch.load(checkpoint, map_location="cpu", weights_only=True)
    if not isinstance(payload, dict) or "policy_state_dict" not in payload:
        raise ValueError("模型檔缺少 policy_state_dict。")
    for key in ["state_dim", "action_dim", "hidden_dim", "seed"]:
        if payload.get(key) != manifest[key]:
            raise ValueError(f"模型設定不符：{key}。")
    for key, tensor in payload["policy_state_dict"].items():
        if not isinstance(tensor, torch.Tensor) or not torch.isfinite(tensor).all().item():
            raise ValueError(f"模型參數含無效值：{key}")

    agent = ReinforceAgent(
        state_dim=payload["state_dim"], action_dim=payload["action_dim"],
        hidden_dim=payload["hidden_dim"], learning_rate=payload["learning_rate"],
        gamma=payload["gamma"], ent_coef=payload["ent_coef"],
        max_grad_norm=payload["max_grad_norm"],
        normalize_returns=payload["normalize_returns"],
        log_std_init=payload["log_std_init"], seed=payload["seed"], device="cpu",
    )
    agent.policy.load_state_dict(payload["policy_state_dict"], strict=True)
    agent.policy.eval()

    with sample.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    tickers, indicators = manifest["tickers"], manifest["indicators"]
    if [row["tic"] for row in rows] != tickers or len(set(tickers)) != 30:
        raise ValueError("範例股票順序或檔數不正確。")
    if {row["date"] for row in rows} != {manifest["sample_date"]}:
        raise ValueError("範例資料應只包含同一個交易日。")

    def observation(amount: float, holdings: list[int]) -> np.ndarray:
        values = ([amount] + [float(row["close"]) for row in rows] + holdings
                  + [float(row[name]) for name in indicators for row in rows])
        obs = np.asarray(values, dtype=np.float32)
        if obs.shape != (301,) or not np.isfinite(obs).all():
            raise ValueError("模型輸入必須是 301 維有效數值。")
        return obs

    cases = []
    alternate_cash = 1_000_000.0 if cash != 1_000_000.0 else 10_000.0
    for case_name, amount, holdings in [
        ("custom_cash", cash, [0] * 30),
        ("alternate_cash", alternate_cash, [0] * 30),
        ("custom_holdings", cash, [1] + [0] * 29),
    ]:
        obs = observation(amount, holdings)
        action, _ = agent.predict(obs, deterministic=True)
        repeated, _ = agent.predict(obs, deterministic=True)
        if action.shape != (1, 30) or not np.isfinite(action).all():
            raise ValueError("模型未輸出 30 個有效動作。")
        if np.any(np.abs(action) > 1.0 + 1e-6):
            raise ValueError("模型動作超出 [-1, 1]。")
        if not np.allclose(action, repeated, atol=1e-7, rtol=1e-7):
            raise ValueError("固定輸入的確定性推論結果不一致。")
        cases.append({"case": case_name, "cash": amount, "holdings": holdings,
                      "actions": [float(value) for value in action.reshape(-1)]})

    output_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "status": "passed", "check_type": "model_compatibility_only",
        "model_sha256": manifest["model_sha256"],
        "source_commit": manifest["source_commit"],
        "train_period": manifest["train_period"], "seed": manifest["seed"],
        "sample_date": manifest["sample_date"], "device": "cpu",
        "python": platform.python_version(), "torch": torch.__version__,
        "numpy": np.__version__, "pandas": pd.__version__,
        "state_dim": 301, "action_dim": 30, "tickers": tickers,
        "cases": cases,
        "note": "這是模型載入與輸入輸出的相容性檢查，沒有進行 2026 回測或實際交易。",
    }
    (output_dir / "model_check_result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (output_dir / "model_check_actions.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["sample_date", "stock", "raw_model_action"])
        for ticker, action in zip(tickers, cases[0]["actions"]):
            writer.writerow([manifest["sample_date"], ticker, action])

    print("\n========== 模型檢查成功 ==========")
    print(f"模型訓練期間：{manifest['train_period']}，第 3 次實驗，seed={manifest['seed']}")
    print(f"執行環境：Python {platform.python_version()} / PyTorch {torch.__version__} / CPU")
    print("模型載入：成功，權重與原始 REINFORCE 程式相符")
    print("輸入維度：301")
    print("輸出動作：30")
    print(f"自訂本金：US$ {cash:,.2f}，推論成功")
    print("其他本金與持股輸入：測試成功")
    print(f"範例資料：{manifest['sample_date']}（使用你們原本的測試資料）")
    print("本次只確認模型可以執行，尚未計算 2026 績效。")
    print(f"結果已寫入：{output_dir.resolve()}")


def main() -> int:
    parser = argparse.ArgumentParser(description="檢查 AWFT 模型能否載入並輸出 30 檔股票動作。")
    parser.add_argument("--cash", type=float, default=10000.0)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent / "output")
    args = parser.parse_args()
    if not math.isfinite(args.cash) or not 1 <= args.cash <= 1_000_000_000:
        parser.error("本金須為 1 至 1,000,000,000 美元。")
    try:
        check(args.cash, args.output_dir)
        return 0
    except Exception:
        import traceback
        print("\n模型檢查未完成，請保留以下錯誤訊息：", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

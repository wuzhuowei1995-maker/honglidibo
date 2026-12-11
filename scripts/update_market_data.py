#!/usr/bin/env python3
"""
512890.SS (红利低波ETF) 每日盘后行情与技术指标自动更新脚本
数据源: Yahoo Finance (海外/GitHub Actions 稳定直连，不依赖 akshare)
输出: data/market_data.json
"""
import json
import os
import time
from datetime import datetime, timezone, timedelta

import pandas as pd
import yfinance as yf

TICKER = "512890.SS"
OUTPUT_PATH = os.path.join("data", "market_data.json")


def fetch_history(ticker: str, retries: int = 3) -> pd.DataFrame:
    last_err = None
    for attempt in range(retries):
        try:
            hist = yf.Ticker(ticker).history(period="max", auto_adjust=True)
            if hist is not None and len(hist) >= 60:
                df = hist.reset_index()[["Date", "Open", "High", "Low", "Close", "Volume"]].copy()
                df.columns = ["date", "open", "high", "low", "close", "volume"]
                df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None)
                for col in ["open", "high", "low", "close", "volume"]:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
                df = df.dropna(subset=["open", "high", "low", "close"]).query("close > 0")
                df = df.drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
                if len(df) >= 60:
                    return df
        except Exception as exc:
            last_err = exc
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"无法拉取 {ticker} 历史数据: {last_err}")


def compute_metrics(df: pd.DataFrame) -> dict:
    c = df["close"]
    h = df["high"]
    l = df["low"]

    df["ma5"] = c.rolling(5).mean()
    df["ma20"] = c.rolling(20).mean()
    df["std20_d1"] = c.rolling(20).std(ddof=1)  # 样本标准差（对齐通达信/同花顺主流券商口径）
    df["std20_d0"] = c.rolling(20).std(ddof=0)  # 总体标准差

    df["upper_d1"] = df["ma20"] + 2.0 * df["std20_d1"]
    df["lower_d1"] = df["ma20"] - 2.0 * df["std20_d1"]
    df["upper_d0"] = df["ma20"] + 2.0 * df["std20_d0"]
    df["lower_d0"] = df["ma20"] - 2.0 * df["std20_d0"]

    prev_c = c.shift(1)
    amp60 = float(((h - l) / prev_c * 100.0).tail(60).mean())

    df["ma250"] = c.rolling(250).mean()
    df["bias250"] = (c - df["ma250"]) / df["ma250"]
    valid_bias = df["bias250"].dropna()
    latest = df.iloc[-1]
    prev_row = df.iloc[-2] if len(df) >= 2 else latest

    if pd.notna(latest["bias250"]) and len(valid_bias) > 0:
        bias250_val = float(latest["bias250"] * 100.0)
        bias250_pct = float((valid_bias <= latest["bias250"]).mean() * 100.0)
    else:
        bias250_val = None
        bias250_pct = None

    close_px = float(latest["close"])
    prev_close_px = float(prev_row["close"])
    daily_chg_pct = (close_px / prev_close_px - 1.0) * 100.0 if prev_close_px > 0 else 0.0

    def pack_boll(mid, up, lo):
        mid_f, up_f, lo_f = float(mid), float(up), float(lo)
        bw = ((up_f - lo_f) / mid_f * 100.0) if mid_f > 0 else 0.0
        pct_b = ((close_px - lo_f) / (up_f - lo_f) * 100.0) if (up_f - lo_f) > 0 else 50.0
        return {
            "mid": round(mid_f, 4),
            "upper": round(up_f, 3),
            "lower": round(lo_f, 3),
            "upper_raw": round(up_f, 4),
            "lower_raw": round(lo_f, 4),
            "bandwidth_pct": round(bw, 2),
            "pct_b": round(pct_b, 1),
        }

    recent_rows = []
    for _, r in df.tail(25).iterrows():
        recent_rows.append({
            "date": r["date"].strftime("%Y-%m-%d"),
            "open": round(float(r["open"]), 3),
            "high": round(float(r["high"]), 3),
            "low": round(float(r["low"]), 3),
            "close": round(float(r["close"]), 3),
            "ma20": round(float(r["ma20"]), 4) if pd.notna(r["ma20"]) else None,
            "upper_d1": round(float(r["upper_d1"]), 3) if pd.notna(r["upper_d1"]) else None,
            "lower_d1": round(float(r["lower_d1"]), 3) if pd.notna(r["lower_d1"]) else None,
            "upper_d0": round(float(r["upper_d0"]), 3) if pd.notna(r["upper_d0"]) else None,
            "lower_d0": round(float(r["lower_d0"]), 3) if pd.notna(r["lower_d0"]) else None,
        })

    tz_bj = timezone(timedelta(hours=8))
    return {
        "ticker": TICKER,
        "code": "512890",
        "name": "红利低波ETF",
        "is_placeholder": False,
        "updated_at_bjt": datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M:%S"),
        "latest_date": latest["date"].strftime("%Y-%m-%d"),
        "history_start": df["date"].iloc[0].strftime("%Y-%m-%d"),
        "history_days": int(len(df)),
        "close": round(close_px, 3),
        "daily_chg_pct": round(daily_chg_pct, 2),
        "ma5": round(float(latest["ma5"]), 3) if pd.notna(latest["ma5"]) else None,
        "ma20": round(float(latest["ma20"]), 3) if pd.notna(latest["ma20"]) else None,
        "ma250": round(float(latest["ma250"]), 3) if pd.notna(latest["ma250"]) else None,
        "amp60_pct": round(amp60, 2),
        "bias250_pct_val": round(bias250_val, 2) if bias250_val is not None else None,
        "bias250_rank": round(bias250_pct, 1) if bias250_pct is not None else None,
        "circuit_breaker": bool(bias250_pct is not None and bias250_pct >= 80.0),
        "boll_ddof1": pack_boll(latest["ma20"], latest["upper_d1"], latest["lower_d1"]),
        "boll_ddof0": pack_boll(latest["ma20"], latest["upper_d0"], latest["lower_d0"]),
        "recent_25": recent_rows,
    }


def main():
    df = fetch_history(TICKER)
    payload = compute_metrics(df)
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(
        f"[OK] {payload['code']} 最新交易日 {payload['latest_date']} | "
        f"收盘 {payload['close']:.3f} ({payload['daily_chg_pct']:+.2f}%) | "
        f"BOLL(ddof=1): [{payload['boll_ddof1']['lower']:.3f}, {payload['boll_ddof1']['upper']:.3f}] | "
        f"bias250分位: {payload['bias250_rank']}%"
    )


if __name__ == "__main__":
    main()

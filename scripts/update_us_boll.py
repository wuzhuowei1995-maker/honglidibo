#!/usr/bin/env python3
"""
美股宽基闲钱 BOLL 网格数据自动更新脚本 (SPY & QQQ · 全历史无未来函数)
========================================================================
独立输出至 data/us_boll_data.json，完全不触碰原有 A 股红利低波数据与逻辑。
"""
import bisect
import json
import os
import warnings
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd
import yfinance as yf

warnings.filterwarnings("ignore")

OUTPUT_PATH = os.path.join("data", "us_boll_data.json")
TZ_BJ = timezone(timedelta(hours=8))
MIN_HIST_DAYS = 250

US_TARGETS = [
    {
        "code": "SPY",
        "name": "标普500 ETF",
        "alt": "VOO / IVV",
        "default_drop": 2.0,
        "default_grids": 8,
        "zone_lo": 20,
        "zone_hi": 75,
        "caution": False,
        "note": "32年全历史验证：20-75%合理区上轨卖胜率93.4%，中轨MA20快钱90%交易1个月内出局；<20%停格转长仓",
    },
    {
        "code": "QQQ",
        "name": "纳指100 ETF",
        "alt": "QQQM",
        "default_drop": 3.0,
        "default_grids": 10,
        "zone_lo": 20,
        "zone_hi": 75,
        "caution": True,
        "note": "高波警示：近10年表现优异但全历史深熊回撤达-54.7%，仅宜极小闲钱+宽价差(≥3%)或中轨MA20快进快出",
    },
]


def expanding_rank_pct(series: pd.Series, min_periods: int = MIN_HIST_DAYS) -> pd.Series:
    """严格无未来函数的全历史扩张分位 (0~100%)"""
    vals = series.values.astype(float)
    out = np.full(len(vals), np.nan)
    sorted_hist = []
    for i, v in enumerate(vals):
        if np.isnan(v):
            continue
        bisect.insort_right(sorted_hist, v)
        m = len(sorted_hist)
        if m >= min_periods:
            out[i] = (bisect.bisect_right(sorted_hist, v) / m) * 100.0
    return pd.Series(out, index=series.index)


def fetch_us_max(ticker: str) -> pd.DataFrame:
    hist = yf.Ticker(ticker).history(period="max", auto_adjust=True)
    if hist is None or len(hist) < 300:
        raise RuntimeError(f"Yahoo Finance 拉取 {ticker} 失败或数据不足")
    df = hist[["Open", "High", "Low", "Close", "Volume"]].copy()
    df.columns = ["open", "high", "low", "close", "volume"]
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df.dropna(subset=["close"]).query("close > 0").sort_index()


def build_item(cfg: dict, df: pd.DataFrame) -> dict:
    c = df["close"]
    h = df["high"]
    l = df["low"]
    v = df["volume"]

    # BOLL(20, 2.0σ, ddof=1)
    ma20 = c.rolling(20).mean()
    std20 = c.rolling(20).std(ddof=1)
    bb_hi = ma20 + 2.0 * std20
    bb_lo = ma20 - 2.0 * std20
    pct_b = (c - bb_lo) / (bb_hi - bb_lo).replace(0, np.nan) * 100.0

    # ATR(14)
    prev_c = c.shift(1)
    tr = pd.concat([(h - l), (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    atr14 = tr.rolling(14).mean()
    atr_pct = atr14 / c * 100.0

    # bias250 & 全历史扩张分位
    ma250 = c.rolling(250).mean()
    bias250 = (c - ma250) / ma250 * 100.0
    bias_pct = expanding_rank_pct(bias250, min_periods=MIN_HIST_DAYS)

    # 5日/60日量比 & 距历史高点回撤
    vol_ratio = v.rolling(5).mean() / v.rolling(60).mean().replace(0, np.nan)
    dd_ath = (c / c.cummax() - 1.0) * 100.0

    last_c = float(c.iloc[-1])
    prev_close = float(c.iloc[-2]) if len(c) >= 2 else last_c
    chg_pct = (last_c / prev_close - 1.0) * 100.0 if prev_close > 0 else 0.0

    return {
        **cfg,
        "date": df.index[-1].strftime("%Y-%m-%d"),
        "start_ym": df.index[0].strftime("%Y-%m"),
        "years": round((df.index[-1] - df.index[0]).days / 365.25, 1),
        "close": round(last_c, 2),
        "chg_pct": round(chg_pct, 2),
        "ma20": round(float(ma20.iloc[-1]), 2) if pd.notna(ma20.iloc[-1]) else None,
        "bb_lo": round(float(bb_lo.iloc[-1]), 2) if pd.notna(bb_lo.iloc[-1]) else None,
        "bb_hi": round(float(bb_hi.iloc[-1]), 2) if pd.notna(bb_hi.iloc[-1]) else None,
        "pct_b": round(float(pct_b.iloc[-1]), 1) if pd.notna(pct_b.iloc[-1]) else None,
        "atr14": round(float(atr14.iloc[-1]), 2) if pd.notna(atr14.iloc[-1]) else None,
        "atr_pct": round(float(atr_pct.iloc[-1]), 2) if pd.notna(atr_pct.iloc[-1]) else None,
        "ma250": round(float(ma250.iloc[-1]), 2) if pd.notna(ma250.iloc[-1]) else None,
        "bias250": round(float(bias250.iloc[-1]), 2) if pd.notna(bias250.iloc[-1]) else None,
        "bias_pct": round(float(bias_pct.iloc[-1]), 1) if pd.notna(bias_pct.iloc[-1]) else None,
        "vol_ratio": round(float(vol_ratio.iloc[-1]), 2) if pd.notna(vol_ratio.iloc[-1]) else None,
        "dd_ath": round(float(dd_ath.iloc[-1]), 1) if pd.notna(dd_ath.iloc[-1]) else None,
    }


def main():
    items = []
    for cfg in US_TARGETS:
        df = fetch_us_max(cfg["code"])
        item = build_item(cfg, df)
        items.append(item)
        print(
            f"[OK] {item['code']} {item['name']} | {item['date']} 收 ${item['close']} | "
            f"全历史分位 {item['bias_pct']}% | 下轨 ${item['bb_lo']} / 中轨 ${item['ma20']} / 上轨 ${item['bb_hi']}"
        )

    payload = {
        "schema_version": 1,
        "updated_at_bjt": datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "us_date": max([x["date"] for x in items], default=""),
        "items": items,
    }
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[DONE] 已写入 {OUTPUT_PATH}")


if __name__ == "__main__":
    main()

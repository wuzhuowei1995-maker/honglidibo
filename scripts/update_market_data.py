#!/usr/bin/env python3
"""
双标的每日盘后行情与技术指标自动更新脚本：
  - 512890 (红利低波ETF, sh512890)
  - 515100 (红利低波100ETF, sh515100)
主数据源: 腾讯证券公开前复权日K (web.ifzq.gtimg.cn) + 实时收盘快照补齐 (qt.gtimg.cn)
备用数据源: Yahoo Finance (yfinance)，仅在腾讯接口异常时自动降级
计算指标: MA5 / MA20 / MA250 / BOLL(20, 2.0σ, ddof=1&0) / ATR(14) / 60日均振幅 / bias250历史分位
输出: data/market_data.json (schema_version = 2)
"""
import json
import os
import time
import urllib.request
from datetime import datetime, timezone, timedelta

import pandas as pd

TARGETS = [
    {"code": "512890", "tx_symbol": "sh512890", "yf_ticker": "512890.SS", "name": "红利低波ETF", "start_year": 2018},
    {"code": "515100", "tx_symbol": "sh515100", "yf_ticker": "515100.SS", "name": "红利低波100ETF", "start_year": 2020},
]

OUTPUT_PATH = os.path.join("data", "market_data.json")
TZ_BJ = timezone(timedelta(hours=8))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://gu.qq.com/",
}


def _http_get(url: str, encoding: str = "utf-8", timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return raw.decode(encoding, errors="ignore")


def fetch_tencent_quote(symbol: str) -> dict | None:
    """拉取腾讯实时行情快照，用于 15:05~15:30 补齐 fqkline 尚未归档的当日收盘K线"""
    url = f"https://qt.gtimg.cn/q={symbol}"
    try:
        text = _http_get(url, encoding="gbk", timeout=10)
        if '="' not in text:
            return None
        payload = text.split('="', 1)[1].rsplit('"', 1)[0]
        parts = payload.split("~")
        if len(parts) < 35:
            return None
        ts_str = parts[30].strip()
        if len(ts_str) < 12 or not ts_str[:8].isdigit():
            return None

        quote_date = f"{ts_str[:4]}-{ts_str[4:6]}-{ts_str[6:8]}"
        hhmm = ts_str[8:12]
        close_px = float(parts[3])
        open_px = float(parts[5])
        high_px = float(parts[33])
        low_px = float(parts[34])
        vol = float(parts[6]) if parts[6] else 0.0

        if close_px <= 0 or open_px <= 0:
            return None
        if high_px <= 0:
            high_px = max(open_px, close_px)
        if low_px <= 0:
            low_px = min(open_px, close_px)

        return {
            "date": quote_date,
            "hhmm": hhmm,
            "open": open_px,
            "high": high_px,
            "low": low_px,
            "close": close_px,
            "volume": vol,
        }
    except Exception as exc:
        print(f"[WARN] {symbol} 腾讯实时快照拉取失败: {exc}")
        return None


def fetch_tencent_history(symbol: str, start_year: int) -> tuple[pd.DataFrame, str]:
    now_bj = datetime.now(TZ_BJ)
    cur_year = now_bj.year
    rows = []

    y = start_year
    while y <= cur_year:
        y_end = min(y + 1, cur_year)
        start_str = f"{y}-01-01"
        end_str = f"{y_end}-12-31"
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            f"?param={symbol},day,{start_str},{end_str},640,qfq"
        )
        chunk_ok = False
        for attempt in range(3):
            try:
                text = _http_get(url, encoding="utf-8", timeout=15)
                obj = json.loads(text)
                node = obj.get("data", {}).get(symbol, {})
                klist = node.get("qfqday") or node.get("day") or []
                for item in klist:
                    if len(item) < 6:
                        continue
                    rows.append({
                        "date": item[0],
                        "open": float(item[1]),
                        "close": float(item[2]),
                        "high": float(item[3]),
                        "low": float(item[4]),
                        "volume": float(item[5]),
                    })
                chunk_ok = True
                break
            except Exception as exc:
                print(f"[WARN] {symbol} 日K分段 {start_str}~{end_str} 第 {attempt + 1} 次失败: {exc}")
                time.sleep(1.5 * (attempt + 1))
        if not chunk_ok:
            raise RuntimeError(f"{symbol} 腾讯日K分段 {start_str}~{end_str} 拉取失败")
        y += 2
        time.sleep(0.18)

    if len(rows) < 60:
        raise RuntimeError(f"{symbol} 腾讯日K返回条数过少: {len(rows)}")

    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    df = df.dropna(subset=["open", "high", "low", "close"]).query("close > 0")
    df = df.drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)

    source_tag = "tencent_qfq"
    quote = fetch_tencent_quote(symbol)
    if quote:
        q_dt = pd.to_datetime(quote["date"])
        last_dt = df["date"].iloc[-1]
        today_str = now_bj.strftime("%Y-%m-%d")
        is_closed = (quote["date"] < today_str) or (quote["hhmm"] >= "1459")
        if is_closed and q_dt >= last_dt:
            new_row = {
                "date": q_dt,
                "open": quote["open"],
                "high": quote["high"],
                "low": quote["low"],
                "close": quote["close"],
                "volume": quote["volume"],
            }
            if q_dt == last_dt:
                for col, val in new_row.items():
                    df.loc[df.index[-1], col] = val
            else:
                df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
                source_tag = "tencent_qfq+qt"

    return df, source_tag


def fetch_yfinance_fallback(ticker: str, retries: int = 2) -> tuple[pd.DataFrame, str]:
    import yfinance as yf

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
                    return df, "yfinance_fallback"
        except Exception as exc:
            last_err = exc
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"备用源 yfinance 拉取 {ticker} 失败: {last_err}")


def fetch_target(cfg: dict) -> tuple[pd.DataFrame, str]:
    try:
        return fetch_tencent_history(cfg["tx_symbol"], cfg["start_year"])
    except Exception as exc:
        print(f"[WARN] {cfg['code']} 腾讯主源失败，降级到 yfinance: {exc}")
        return fetch_yfinance_fallback(cfg["yf_ticker"])


def compute_metrics(df: pd.DataFrame, cfg: dict, data_source: str) -> dict:
    c = df["close"]
    h = df["high"]
    l = df["low"]
    prev_c = c.shift(1)

    df["ma5"] = c.rolling(5).mean()
    df["ma20"] = c.rolling(20).mean()
    df["std20_d1"] = c.rolling(20).std(ddof=1)  # 样本标准差（通达信/同花顺主流口径）
    df["std20_d0"] = c.rolling(20).std(ddof=0)  # 总体标准差

    df["upper_d1"] = df["ma20"] + 2.0 * df["std20_d1"]
    df["lower_d1"] = df["ma20"] - 2.0 * df["std20_d1"]
    df["upper_d0"] = df["ma20"] + 2.0 * df["std20_d0"]
    df["lower_d0"] = df["ma20"] - 2.0 * df["std20_d0"]

    # ATR(14): 真实波幅 (True Range) 的 14 日均值
    tr = pd.concat([
        (h - l),
        (h - prev_c).abs(),
        (l - prev_c).abs(),
    ], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()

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
    atr14_val = float(latest["atr14"]) if pd.notna(latest["atr14"]) else None
    atr14_pct = (atr14_val / close_px * 100.0) if (atr14_val is not None and close_px > 0) else None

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
            "atr14": round(float(r["atr14"]), 4) if pd.notna(r["atr14"]) else None,
            "upper_d1": round(float(r["upper_d1"]), 3) if pd.notna(r["upper_d1"]) else None,
            "lower_d1": round(float(r["lower_d1"]), 3) if pd.notna(r["lower_d1"]) else None,
            "upper_d0": round(float(r["upper_d0"]), 3) if pd.notna(r["upper_d0"]) else None,
            "lower_d0": round(float(r["lower_d0"]), 3) if pd.notna(r["lower_d0"]) else None,
        })

    return {
        "code": cfg["code"],
        "tx_symbol": cfg["tx_symbol"],
        "ticker": cfg["yf_ticker"],
        "name": cfg["name"],
        "data_source": data_source,
        "is_placeholder": False,
        "latest_date": latest["date"].strftime("%Y-%m-%d"),
        "history_start": df["date"].iloc[0].strftime("%Y-%m-%d"),
        "history_days": int(len(df)),
        "close": round(close_px, 3),
        "daily_chg_pct": round(daily_chg_pct, 2),
        "ma5": round(float(latest["ma5"]), 3) if pd.notna(latest["ma5"]) else None,
        "ma20": round(float(latest["ma20"]), 3) if pd.notna(latest["ma20"]) else None,
        "ma250": round(float(latest["ma250"]), 3) if pd.notna(latest["ma250"]) else None,
        "atr14": round(atr14_val, 4) if atr14_val is not None else None,
        "atr14_pct": round(atr14_pct, 2) if atr14_pct is not None else None,
        "amp60_pct": round(amp60, 2),
        "bias250_pct_val": round(bias250_val, 2) if bias250_val is not None else None,
        "bias250_rank": round(bias250_pct, 1) if bias250_pct is not None else None,
        "circuit_breaker": bool(bias250_pct is not None and bias250_pct >= 80.0),
        "boll_ddof1": pack_boll(latest["ma20"], latest["upper_d1"], latest["lower_d1"]),
        "boll_ddof0": pack_boll(latest["ma20"], latest["upper_d0"], latest["lower_d0"]),
        "recent_25": recent_rows,
    }


def main():
    symbols_payload = {}
    for cfg in TARGETS:
        df, src = fetch_target(cfg)
        m = compute_metrics(df, cfg, src)
        symbols_payload[cfg["code"]] = m
        print(
            f"[OK] ({src}) {m['code']} {m['name']} | {m['latest_date']} 收 {m['close']:.3f} ({m['daily_chg_pct']:+.2f}%) | "
            f"ATR14={m['atr14']:.4f} ({m['atr14_pct']}%) | "
            f"BOLL(ddof=1)=[{m['boll_ddof1']['lower']:.3f}, {m['boll_ddof1']['upper']:.3f}] | "
            f"bias250分位={m['bias250_rank']}%"
        )

    out = {
        "schema_version": 2,
        "is_placeholder": False,
        "updated_at_bjt": datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "symbols": symbols_payload,
    }
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()

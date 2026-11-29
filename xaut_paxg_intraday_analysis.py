#!/usr/bin/env python3
"""
XAUTUSD vs PAXGUSD intraday comparison for Delta Exchange India.
Downloads public 1-minute candles for the previous six calendar months,
aligns timestamps, and reports observed close-to-close crossovers and spreads.

Run:
    python xaut_paxg_intraday_analysis.py

Requires:
    pip install requests
Outputs:
    xaut_paxg_1m_aligned.csv
    xaut_paxg_6m_report.txt
"""
import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE_URL = "https://api.india.delta.exchange/v2/history/candles"
SYMBOLS = ("XAUTUSD", "PAXGUSD")
RESOLUTION = "1m"
SECONDS_PER_CANDLE = 60
MAX_CANDLES = 2000
OUT_CSV = Path("xaut_paxg_1m_aligned.csv")
OUT_REPORT = Path("xaut_paxg_6m_report.txt")


def parse_candles(payload):
    rows = payload.get("result", []) if isinstance(payload, dict) else []
    parsed = []
    for row in rows:
        if isinstance(row, dict):
            ts = row.get("time", row.get("timestamp", row.get("t")))
            close = row.get("close", row.get("c"))
            high = row.get("high", row.get("h"))
            low = row.get("low", row.get("l"))
            open_ = row.get("open", row.get("o"))
        elif isinstance(row, (list, tuple)) and len(row) >= 5:
            # Common OHLCV array order: time, open, high, low, close, volume
            ts, open_, high, low, close = row[:5]
        else:
            continue
        if ts is None or close is None:
            continue
        parsed.append({
            "time": int(float(ts)),
            "open": float(open_) if open_ is not None else None,
            "high": float(high) if high is not None else None,
            "low": float(low) if low is not None else None,
            "close": float(close),
        })
    return parsed


def fetch_symbol(session, symbol, start_ts, end_ts):
    all_rows = {}
    cursor = start_ts
    request_count = 0
    while cursor < end_ts:
        chunk_end = min(end_ts, cursor + MAX_CANDLES * SECONDS_PER_CANDLE)
        params = {
            "resolution": RESOLUTION,
            "symbol": symbol,
            "start": str(cursor),
            "end": str(chunk_end),
        }
        response = session.get(BASE_URL, params=params, timeout=30)
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("success") is False:
            raise RuntimeError(f"{symbol}: API error: {json.dumps(payload)[:500]}")
        rows = parse_candles(payload)
        for row in rows:
            if start_ts <= row["time"] < end_ts:
                all_rows[row["time"]] = row
        request_count += 1
        cursor = chunk_end
        print(f"{symbol}: request {request_count}, candles collected {len(all_rows)}")
        time.sleep(0.15)
    return [all_rows[k] for k in sorted(all_rows)]


def fmt(value):
    return "N/A" if value is None else f"${value:,.4f}"


def main():
    end_dt = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    # Six calendar months, preserving the UTC time of day.
    month = end_dt.month - 6
    year = end_dt.year
    while month <= 0:
        month += 12
        year -= 1
    import calendar
    day = min(end_dt.day, calendar.monthrange(year, month)[1])
    start_dt = end_dt.replace(year=year, month=month, day=day)
    start_ts, end_ts = int(start_dt.timestamp()), int(end_dt.timestamp())

    print("Period (UTC):", start_dt.isoformat(), "to", end_dt.isoformat())
    session = requests.Session()
    session.headers.update({"Accept": "application/json", "User-Agent": "XAUT-PAXG-intraday-analysis/1.0"})

    data = {}
    for symbol in SYMBOLS:
        data[symbol] = fetch_symbol(session, symbol, start_ts, end_ts)

    by_time = {
        symbol: {r["time"]: r for r in rows}
        for symbol, rows in data.items()
    }
    common = sorted(set(by_time[SYMBOLS[0]]) & set(by_time[SYMBOLS[1]]))
    if not common:
        raise RuntimeError("No matching timestamps found for the two symbols.")

    aligned = []
    for ts in common:
        x = by_time["XAUTUSD"][ts]
        p = by_time["PAXGUSD"][ts]
        spread = x["close"] - p["close"]
        overlap = (
            None if None in (x["low"], x["high"], p["low"], p["high"])
            else (x["low"] <= p["high"] and p["low"] <= x["high"])
        )
        aligned.append({
            "timestamp_utc": datetime.fromtimestamp(ts, timezone.utc).isoformat(),
            "timestamp_unix": ts,
            "xaut_close": x["close"],
            "paxg_close": p["close"],
            "spread_xaut_minus_paxg": spread,
            "absolute_spread": abs(spread),
            "xaut_low": x["low"],
            "xaut_high": x["high"],
            "paxg_low": p["low"],
            "paxg_high": p["high"],
            "minute_ranges_overlap": overlap,
        })

    # Ignore exact-zero observations when identifying sign changes.
    nonzero = [r for r in aligned if abs(r["spread_xaut_minus_paxg"]) > 1e-12]
    crossovers = []
    previous = None
    for row in nonzero:
        sign = 1 if row["spread_xaut_minus_paxg"] > 0 else -1
        if previous is not None and sign != previous[0]:
            crossovers.append((row["timestamp_utc"], previous[1], sign))
        previous = (sign, row["timestamp_utc"])

    n = len(aligned)
    xaut_above = sum(r["spread_xaut_minus_paxg"] > 0 for r in aligned)
    paxg_above = sum(r["spread_xaut_minus_paxg"] < 0 for r in aligned)
    equal = n - xaut_above - paxg_above
    spreads = [r["spread_xaut_minus_paxg"] for r in aligned]
    abs_spreads = sorted(abs(v) for v in spreads)
    mean_signed = sum(spreads) / n
    mean_abs = sum(abs_spreads) / n
    median_abs = abs_spreads[n // 2]
    max_abs_row = max(aligned, key=lambda r: r["absolute_spread"])
    min_abs_row = min(aligned, key=lambda r: r["absolute_spread"])
    overlap_count = sum(r["minute_ranges_overlap"] is True for r in aligned)
    overlap_known = sum(r["minute_ranges_overlap"] is not None for r in aligned)

    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(aligned[0].keys()))
        writer.writeheader()
        writer.writerows(aligned)

    lines = [
        "XAUTUSD vs PAXGUSD — 1-minute intraday comparison",
        f"Period UTC: {start_dt.isoformat()} to {end_dt.isoformat()}",
        f"XAUT candles downloaded: {len(data['XAUTUSD'])}",
        f"PAXG candles downloaded: {len(data['PAXGUSD'])}",
        f"Matching minute observations: {n}",
        "",
        "WHO WAS HIGHER (based on same-minute CLOSE prices):",
        f"XAUTUSD higher: {xaut_above} minutes ({xaut_above/n*100:.2f}%)",
        f"PAXGUSD higher: {paxg_above} minutes ({paxg_above/n*100:.2f}%)",
        f"Equal: {equal} minutes ({equal/n*100:.2f}%)",
        "",
        "CROSSOVERS (observed between consecutive matched 1-minute closes):",
        f"Number of sign changes: {len(crossovers)}",
        "A sign change means the higher-priced symbol switched between adjacent sampled minutes.",
        "",
        "PRICE DIFFERENCE (XAUTUSD close minus PAXGUSD close):",
        f"Average signed difference: {fmt(mean_signed)}",
        f"Average absolute gap: {fmt(mean_abs)}",
        f"Median absolute gap: {fmt(median_abs)}",
        f"Smallest absolute gap: {fmt(min_abs_row['absolute_spread'])} at {min_abs_row['timestamp_utc']}",
        f"Largest absolute gap: {fmt(max_abs_row['absolute_spread'])} at {max_abs_row['timestamp_utc']}",
        f"At largest gap XAUTUSD: {fmt(max_abs_row['xaut_close'])}; PAXGUSD: {fmt(max_abs_row['paxg_close'])}",
        "",
        "INTRA-MINUTE HIGH/LOW RANGE OVERLAP (rough indicator, not proof of exact crossing):",
        f"Overlapping minute ranges: {overlap_count}/{overlap_known} minutes",
        "",
        "CROSSOVER TIMES (UTC):",
    ]
    if crossovers:
        for timestamp, old_sign, new_sign in crossovers:
            direction = "PAXGUSD -> XAUTUSD" if new_sign > 0 else "XAUTUSD -> PAXGUSD"
            lines.append(f"{timestamp}: {direction} became higher")
    else:
        lines.append("No crossover observed in matched 1-minute closes.")

    lines += [
        "",
        "IMPORTANT:",
        "This report uses traded-price 1-minute OHLC candles and compares same-minute closes.",
        "A crossover occurring and reversing inside one minute may not be counted.",
        "Overlapping high/low ranges do not prove the exact order of trades within that minute.",
        "Missing/non-matching timestamps are excluded from the paired comparison.",
    ]
    OUT_REPORT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved: {OUT_CSV.resolve()}")
    print(f"Saved: {OUT_REPORT.resolve()}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Refresh BIST quotes from Yahoo Finance 15-minute intraday candles.

This is best-effort delayed intraday data, NOT exchange-grade real-time data.
Daily technical indicators remain sourced from the daily collector.
"""
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
MARKET = ROOT / "data" / "market.json"
BATCH_SIZE = 20


def frame_for(data, symbol):
    if data is None or data.empty:
        return None
    if isinstance(data.columns, pd.MultiIndex):
        l0 = data.columns.get_level_values(0)
        l1 = data.columns.get_level_values(1)
        if symbol in l0:
            frame = data[symbol].copy()
        elif symbol in l1:
            frame = data.xs(symbol, axis=1, level=1).copy()
        else:
            return None
    else:
        frame = data.copy()
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    needed = {"Close", "Volume"}
    if not needed.issubset(frame.columns):
        return None
    return frame.dropna(subset=["Close"]).sort_index()


def main():
    payload = json.loads(MARKET.read_text(encoding="utf-8"))
    records = payload.get("records", [])
    if len(records) < 200:
        raise RuntimeError(f"Market evreni eksik: {len(records)}")

    by_ticker = {x["ticker"]: x for x in records if x.get("ticker")}
    tickers = sorted(by_ticker)
    updated, errors = [], []

    for start in range(0, len(tickers), BATCH_SIZE):
        batch = tickers[start:start + BATCH_SIZE]
        symbols = [x + ".IS" for x in batch]
        try:
            raw = yf.download(
                tickers=symbols,
                period="5d",
                interval="15m",
                group_by="ticker",
                auto_adjust=True,
                actions=False,
                progress=False,
                threads=False,
                timeout=45,
                prepost=False,
            )
            for ticker, symbol in zip(batch, symbols):
                try:
                    frame = frame_for(raw, symbol)
                    if frame is None or len(frame) < 2:
                        errors.append(ticker)
                        continue
                    last_stamp = frame.index[-1]
                    last_date = last_stamp.date()
                    same_day = frame[frame.index.date == last_date]
                    prior_days = frame[frame.index.date < last_date]
                    if prior_days.empty:
                        errors.append(ticker)
                        continue

                    quote = by_ticker[ticker]
                    previous_close = float(prior_days["Close"].iloc[-1])
                    last_price = float(frame["Close"].iloc[-1])
                    if not (last_price > 0 and previous_close > 0):
                        errors.append(ticker)
                        continue

                    stamp = last_stamp.to_pydatetime()
                    if stamp.tzinfo is None:
                        stamp = stamp.replace(tzinfo=timezone.utc)
                    stamp_utc = stamp.astimezone(timezone.utc)
                    age_min = max(0, round((datetime.now(timezone.utc) - stamp_utc).total_seconds() / 60, 1))

                    quote.update({
                        "price": round(last_price, 4),
                        "previous_close": round(previous_close, 4),
                        "change_pct": round((last_price / previous_close - 1) * 100, 3),
                        "volume": int(pd.to_numeric(same_day["Volume"], errors="coerce").fillna(0).sum()),
                        "as_of": last_date.isoformat(),
                        "quote_time": stamp_utc.isoformat(),
                        "quote_age_minutes": age_min,
                        "quote_interval": "15m",
                        "quote_source": "Yahoo Finance / yfinance intraday",
                        "quote_status": "INTRADAY_DELAYED_PROVIDER_DEPENDENT",
                    })
                    updated.append(ticker)
                except Exception as exc:
                    print("Hisse hatası", ticker, str(exc)[:180])
                    errors.append(ticker)
        except Exception as exc:
            print("Toplu indirme hatası", start, str(exc)[:250])
            errors.extend(batch)

        print(f"15dk fiyat: {min(start + BATCH_SIZE, len(tickers))}/{len(tickers)}")
        time.sleep(1)

    if len(updated) < 200:
        raise RuntimeError(f"Yetersiz 15dk veri: {len(updated)} hisse. Eski dosya korunuyor.")

    now = datetime.now(timezone.utc)
    payload.update({
        "generated_at": now.isoformat(),
        "quote_generated_at": now.isoformat(),
        "quote_interval": "15m",
        "quote_source": "Yahoo Finance / yfinance intraday",
        "quote_status": "PARTIAL_INTRADAY" if errors else "INTRADAY_DELAYED_PROVIDER_DEPENDENT",
        "quote_updated_count": len(updated),
        "quote_missing_count": len(tickers) - len(updated),
        "quote_missing_tickers": sorted(set(errors)),
        "market_data_status": "15_MINUTE_INTRADAY_BEST_EFFORT",
    })

    tmp = MARKET.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(MARKET)
    print(f"15dk fiyat güncellemesi tamamlandı: {len(updated)}/{len(tickers)}; eksik {len(tickers)-len(updated)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("15DK FİYAT GÜNCELLEME BAŞARISIZ:", exc)
        sys.exit(1)

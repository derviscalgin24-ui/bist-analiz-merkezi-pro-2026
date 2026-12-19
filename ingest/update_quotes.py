
#!/usr/bin/env python3
"""BIST multi-provider quote collector.

Priority:
1. Yahoo Finance via yfinance (15-minute candles)
2. Yahoo Finance Chart HTTP (same provider, alternate transport)
3. Stooq (independent provider, daily fallback only)
4. Preserve last known quote and explicitly mark it stale.

Never label delayed or stale data as live.
"""

import csv
import io
import json
import math
import sys
import time

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf


ROOT = Path(__file__).resolve().parents[1]
MARKET = ROOT / "data" / "market.json"

BATCH_SIZE = 20
MAX_WORKERS = 12
REQUEST_TIMEOUT = 10

# Stooq için ayrı, kısa zaman aşımı.
STOOQ_TIMEOUT = 5
STOOQ_WORKERS = 4
STOOQ_BATCH_SIZE = 4

ISTANBUL = ZoneInfo("Europe/Istanbul")

HEADERS = {
    "User-Agent": "Mozilla/5.0 BIST-Research/2.0",
    "Accept": "application/json,text/csv,*/*",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def to_utc(value):
    stamp = pd.Timestamp(value)

    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")

    return stamp.tz_convert("UTC").to_pydatetime()


def quote_age(stamp, now):
    seconds = (now - stamp).total_seconds()
    return max(0.0, round(seconds / 60, 1))


def valid_price(value):
    try:
        value = float(value)
        return math.isfinite(value) and 0 < value < 1_000_000
    except (TypeError, ValueError, OverflowError):
        return False


def bist_session_open(now):
    local = now.astimezone(ISTANBUL)

    return (
        local.weekday() < 5
        and (local.hour, local.minute) >= (10, 0)
        and (local.hour, local.minute) < (18, 10)
    )


def intraday_bar_is_usable(stamp, now):
    seconds = (now - stamp).total_seconds()

    if seconds < -60:
        return False

    age = quote_age(stamp, now)
    local_now = now.astimezone(ISTANBUL)
    local_stamp = stamp.astimezone(ISTANBUL)

    if bist_session_open(now):
        if age > 45:
            return False

        if local_stamp.date() != local_now.date():
            return False

        return True

    if age > 20 * 60:
        return False

    if local_stamp.weekday() >= 5:
        return False

    return True


def localize_index(index):
    local_index = pd.DatetimeIndex(index)

    if local_index.tz is None:
        local_index = local_index.tz_localize("UTC")

    return local_index.tz_convert(ISTANBUL)


def frame_for(data, symbol):
    if data is None or data.empty:
        return None

    if isinstance(data.columns, pd.MultiIndex):
        level0 = data.columns.get_level_values(0)
        level1 = data.columns.get_level_values(1)

        if symbol in level0:
            frame = data[symbol].copy()
        elif symbol in level1:
            frame = data.xs(symbol, axis=1, level=1).copy()
        else:
            return None
    else:
        frame = data.copy()

    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)

    if "Close" not in frame.columns:
        return None

    return frame.dropna(subset=["Close"]).sort_index()


def accept_intraday(record, frame, now):
    if frame is None or len(frame) < 2:
        return False

    try:
        local_index = localize_index(frame.index)
    except Exception:
        return False

    stamp = to_utc(frame.index[-1])
    age = quote_age(stamp, now)
    price = float(frame["Close"].iloc[-1])

    if not valid_price(price):
        return False

    if not intraday_bar_is_usable(stamp, now):
        return False

    last_day = local_index[-1].date()

    today_mask = local_index.date == last_day
    previous_mask = local_index.date < last_day

    today = frame.loc[today_mask]
    previous_days = frame.loc[previous_mask]

    if today.empty or previous_days.empty:
        return False

    previous_close = float(previous_days["Close"].iloc[-1])

    if not valid_price(previous_close):
        return False

    if "Volume" in today.columns:
        volume_data = pd.to_numeric(
            today["Volume"], errors="coerce"
        ).fillna(0)
    else:
        volume_data = pd.Series(0, index=today.index)

    volume = int(volume_data.sum())

    record.update({
        "price": round(price, 4),
        "previous_close": round(previous_close, 4),
        "change_pct": round(
            (price / previous_close - 1) * 100, 3
        ),
        "volume": volume,
        "as_of": last_day.isoformat(),
        "quote_time": stamp.isoformat(),
        "quote_age_minutes": age,
        "quote_interval": "15m",
        "quote_source": "Yahoo Finance / yfinance 15m",
        "quote_provider": "Yahoo Finance",
        "quote_transport": "yfinance",
        "quote_status": "DELAYED_INTRADAY",
        "quote_fallback_level": 0,
        "_quote_refreshed": True,
    })

    return True


def yahoo_chart_fallback(ticker, record, now):
    url = (
        "https://query1.finance.yahoo.com/"
        f"v8/finance/chart/{ticker}.IS"
    )

    response = SESSION.get(
        url,
        params={
            "range": "5d",
            "interval": "15m",
            "events": "div,splits",
        },
        timeout=REQUEST_TIMEOUT,
    )

    response.raise_for_status()
    payload = response.json()

    result = payload.get("chart", {}).get("result") or []

    if not result:
        return False

    item = result[0]
    timestamps = item.get("timestamp") or []

    quote_data = (
        item.get("indicators", {}).get("quote") or [{}]
    )[0]

    closes = quote_data.get("close") or []
    volumes = quote_data.get("volume") or []

    valid_indices = [
        i for i, value in enumerate(closes)
        if i < len(timestamps) and valid_price(value)
    ]

    if len(valid_indices) < 2:
        return False

    index = valid_indices[-1]
    stamp = datetime.fromtimestamp(
        timestamps[index], timezone.utc
    )

    if not intraday_bar_is_usable(stamp, now):
        return False

    local_day = stamp.astimezone(ISTANBUL).date()

    previous_indices = [
        i for i in valid_indices
        if datetime.fromtimestamp(
            timestamps[i], timezone.utc
        ).astimezone(ISTANBUL).date() < local_day
    ]

    if not previous_indices:
        return False

    previous_index = previous_indices[-1]

    price = float(closes[index])
    previous_close = float(closes[previous_index])

    if not valid_price(previous_close):
        return False

    day_volume = 0

    for i, value in enumerate(volumes):
        if i >= len(timestamps):
            break

        bar_day = datetime.fromtimestamp(
            timestamps[i], timezone.utc
        ).astimezone(ISTANBUL).date()

        if bar_day == local_day:
            try:
                day_volume += max(0, int(value or 0))
            except (TypeError, ValueError, OverflowError):
                pass

    record.update({
        "price": round(price, 4),
        "previous_close": round(previous_close, 4),
        "change_pct": round(
            (price / previous_close - 1) * 100, 3
        ),
        "volume": day_volume,
        "as_of": local_day.isoformat(),
        "quote_time": stamp.isoformat(),
        "quote_age_minutes": quote_age(stamp, now),
        "quote_interval": "15m",
        "quote_source": "Yahoo Finance Chart HTTP 15m",
        "quote_provider": "Yahoo Finance",
        "quote_transport": "chart_http_fallback",
        "quote_status": "DELAYED_INTRADAY",
        "quote_fallback_level": 1,
        "_quote_refreshed": True,
    })

    return True


def stooq_daily_fallback(ticker, record, now):
    """Stooq daily fallback. Never presented as intraday."""

    symbol = ticker.lower() + ".tr"
    url = "https://stooq.com/q/d/l/"

    response = SESSION.get(
        url,
        params={"s": symbol, "i": "d"},
        timeout=STOOQ_TIMEOUT,
    )

    response.raise_for_status()

    rows = list(csv.DictReader(io.StringIO(response.text)))

    rows = [
        row for row in rows
        if row.get("Date") and valid_price(row.get("Close"))
    ]

    if len(rows) < 2:
        return False

    row = rows[-1]
    previous_row = rows[-2]

    stamp = datetime.strptime(
        row["Date"], "%Y-%m-%d"
    ).replace(tzinfo=timezone.utc)

    price = float(row["Close"])
    previous_close = float(previous_row["Close"])

    if not valid_price(previous_close):
        return False

    try:
        volume = max(0, int(float(row.get("Volume") or 0)))
    except (TypeError, ValueError, OverflowError):
        volume = 0

    record.update({
        "price": round(price, 4),
        "previous_close": round(previous_close, 4),
        "change_pct": round(
            (price / previous_close - 1) * 100, 3
        ),
        "volume": volume,
        "as_of": row["Date"],
        "quote_time": stamp.isoformat(),
        "quote_age_minutes": quote_age(stamp, now),
        "quote_interval": "1d",
        "quote_source": "Stooq daily CSV fallback",
        "quote_provider": "Stooq",
        "quote_transport": "csv",
        "quote_status": "DELAYED_EOD_FALLBACK",
        "quote_fallback_level": 2,
        "_quote_refreshed": True,
    })

    return True


def run_fallback(function, ticker, records, now):
    try:
        success = bool(
            function(ticker, records[ticker], now)
        )
        return ticker, success, None
    except Exception as exc:
        return ticker, False, str(exc)[:160]


def preserve_stale_quote(record, now):
    record["quote_status"] = "STALE_LAST_KNOWN"

    record["quote_source"] = (
        record.get("quote_source")
        or "Önceki kayıt (yenilenemedi)"
    )

    try:
        if record.get("quote_time"):
            stamp = to_utc(record["quote_time"])
            record["quote_age_minutes"] = quote_age(stamp, now)
        else:
            record["quote_age_minutes"] = None
    except (TypeError, ValueError, OverflowError):
        record["quote_age_minutes"] = None

    return record


def run_stooq_with_circuit_breaker(missing, by, now, counts):
    """Stooq is stopped for the run after its first request error."""

    stopped = False
    errors = 0

    for start in range(0, len(missing), STOOQ_BATCH_SIZE):
        if stopped:
            break

        batch = missing[start:start + STOOQ_BATCH_SIZE]

        with ThreadPoolExecutor(
            max_workers=STOOQ_WORKERS
        ) as pool:
            futures = [
                pool.submit(
                    run_fallback,
                    stooq_daily_fallback,
                    ticker,
                    by,
                    now,
                )
                for ticker in batch
            ]

            batch_results = [
                future.result()
                for future in as_completed(futures)
            ]

        # Sonuçları işle; tek bir bağlantı hatası devre kesiciyi açar.
        for ticker, success, error in batch_results:
            if success:
                counts["stooq_1d"] += 1
            elif error:
                errors += 1
                print("Stooq fallback:", ticker, error)

        if errors:
            stopped = True
            counts["stooq_circuit_breaker"] = 1
            print(
                "STOOQ DEVRE KESİCİ: Bağlantı hatası görüldü. "
                "Kalan Stooq istekleri durduruldu."
            )

    if not stopped:
        counts["stooq_circuit_breaker"] = 0

    counts["stooq_errors"] = errors
    counts["stooq_skipped"] = (
        max(0, len(missing) - counts["stooq_1d"] - errors)
        if stopped else 0
    )


def main():
    if not MARKET.exists():
        raise FileNotFoundError(
            f"Piyasa dosyası bulunamadı: {MARKET}"
        )

    payload = json.loads(
        MARKET.read_text(encoding="utf-8")
    )

    records = payload.get("records", [])

    if not isinstance(records, list) or len(records) < 200:
        raise RuntimeError(
            f"Market evreni eksik veya hatalı: {len(records)}"
        )

    by = {
        item["ticker"]: item
        for item in records
        if isinstance(item, dict) and item.get("ticker")
    }

    if len(by) < 200:
        raise RuntimeError(
            f"Geçerli hisse kaydı yetersiz: {len(by)}"
        )

    for record in by.values():
        record["_quote_refreshed"] = False

    tickers = sorted(by)
    now = datetime.now(timezone.utc)

    counts = {
        "yfinance_15m": 0,
        "yahoo_http_15m": 0,
        "stooq_1d": 0,
        "stooq_errors": 0,
        "stooq_skipped": 0,
        "stooq_circuit_breaker": 0,
        "stale_preserved": 0,
    }

    errors = []

    # 1. Yahoo Finance primary source.
    for start in range(0, len(tickers), BATCH_SIZE):
        batch = tickers[start:start + BATCH_SIZE]
        symbols = [ticker + ".IS" for ticker in batch]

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

                    if accept_intraday(by[ticker], frame, now):
                        counts["yfinance_15m"] += 1

                except Exception as exc:
                    print(
                        "Primary ticker error:",
                        ticker,
                        str(exc)[:120],
                    )

        except Exception as exc:
            print(
                "Primary batch error:",
                start,
                str(exc)[:180],
            )

        time.sleep(0.5)

    # 2. Yahoo alternate transport.
    missing = [
        ticker for ticker in tickers
        if not by[ticker].get("_quote_refreshed")
    ]

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [
            pool.submit(
                run_fallback,
                yahoo_chart_fallback,
                ticker,
                by,
                now,
            )
            for ticker in missing
        ]

        for future in as_completed(futures):
            ticker, success, error = future.result()

            if success:
                counts["yahoo_http_15m"] += 1
            elif error:
                print("Yahoo HTTP fallback:", ticker, error)

    # 3. Stooq daily fallback with circuit breaker.
    missing = [
        ticker for ticker in tickers
        if not by[ticker].get("_quote_refreshed")
    ]

    run_stooq_with_circuit_breaker(
        missing, by, now, counts
    )

    # 4. Preserve missing quotes as stale.
    for ticker in tickers:
        record = by[ticker]

        if record.get("_quote_refreshed"):
            continue

        counts["stale_preserved"] += 1
        preserve_stale_quote(record, now)
        errors.append(ticker)

    updated = (
        counts["yfinance_15m"]
        + counts["yahoo_http_15m"]
        + counts["stooq_1d"]
    )

    for record in records:
        record.pop("_quote_refreshed", None)

    completed_at = datetime.now(timezone.utc).isoformat()

    payload.update({
        "generated_at": completed_at,
        "quote_generated_at": completed_at,
        "quote_interval": "mixed",
        "quote_source": (
            "Yahoo Finance 15m + Stooq daily fallback"
        ),
        "quote_provider_counts": counts,
        "quote_updated_count": updated,
        "quote_missing_count": counts["stale_preserved"],
        "quote_missing_tickers": errors,
        "market_data_status": "MULTI_PROVIDER_DELAYED",
        "quote_status": (
            "MULTI_PROVIDER_PARTIAL"
            if counts["stale_preserved"]
            else "MULTI_PROVIDER_OK"
        ),
        "quote_note": (
            "Her hisse kendi quote_source, quote_interval, "
            "quote_time ve quote_age_minutes alanlarıyla "
            "değerlendirilmelidir. Yahoo HTTP rotası aynı "
            "veri sağlayıcısının alternatif erişim yoludur. "
            "Stooq bağımsız günlük yedektir. Stale kayıtlar "
            "güncel fiyat olarak kabul edilmez. Stooq quote_time "
            "alanı gerçek işlem saati değil, günlük tarih işaretidir. "
            "Stooq bağlantı hatasında devre kesici kalan istekleri "
            "durdurur."
        ),
    })

    temporary_file = MARKET.with_suffix(".tmp")

    temporary_file.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )

    temporary_file.replace(MARKET)

    print(json.dumps({
        "generated_at": completed_at,
        "records": len(records),
        "updated": updated,
        "counts": counts,
        "stale": len(errors),
    }, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            "MULTI PROVIDER QUOTE UPDATE FAILED:",
            str(exc)[:500],
        )
        sys.exit(1)

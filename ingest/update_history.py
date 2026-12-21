
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIST ANALIZ MERKEZI PRO - TARIHI MUM VERISI

- Yahoo Chart HTTP: 2 yillik gunluk OHLCV
- Yahoo basarisizsa Stooq gunluk CSV yedegi
- Son mum tarihi kontrol edilir
- Eski veri yeni veri olarak kabul edilmez
- Iki kaynak da basarisizsa onceki mumlar korunur
- history.json records semasi korunur
"""

import csv
import io
import json
import math
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timezone
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
MARKET_FILE = DATA_DIR / "market.json"
OUTPUT_FILE = DATA_DIR / "history.json"

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}.IS"
STOOQ_URL = "https://stooq.com/q/d/l/"

PERIOD = "2y"
MAX_CANDLES = 520
MIN_HISTORY_DAYS = 30
MIN_FRESH_TICKERS = 100
MAX_CANDLE_AGE_DAYS = 10

WORKERS = 8
TIMEOUT = (15, 45)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/csv,text/plain,*/*",
    "Referer": "https://finance.yahoo.com/",
}

_thread_local = threading.local()


def make_session():
    session = requests.Session()

    retry = Retry(
        total=3,
        connect=3,
        read=2,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
    )

    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=2,
        pool_maxsize=2,
    )

    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(HEADERS)

    return session


def get_session():
    if not hasattr(_thread_local, "session"):
        _thread_local.session = make_session()
    return _thread_local.session


def valid_positive(value):
    try:
        number = float(value)
        return math.isfinite(number) and 0 < number < 1_000_000_000
    except (TypeError, ValueError, OverflowError):
        return False


def valid_volume(value):
    if value is None:
        return None

    try:
        number = float(value)

        if not math.isfinite(number) or number < 0:
            return None

        return int(number)

    except (TypeError, ValueError, OverflowError):
        return None


def normalize_ticker(value):
    ticker = str(value or "").strip().upper()
    ticker = ticker.removesuffix(".IS")

    if re.fullmatch(r"[A-Z0-9]{3,8}", ticker):
        return ticker

    return None


def get_tickers():
    if not MARKET_FILE.exists():
        raise FileNotFoundError(
            f"Market dosyasi bulunamadi: {MARKET_FILE}"
        )

    market = json.loads(
        MARKET_FILE.read_text(encoding="utf-8")
    )

    rows = market.get("records", []) if isinstance(market, dict) else []

    tickers = sorted({
        ticker
        for row in rows
        if isinstance(row, dict)
        for ticker in [normalize_ticker(row.get("ticker"))]
        if ticker
    })

    if len(tickers) < 100:
        raise RuntimeError(
            f"Market evreni eksik veya hatali: {len(tickers)} hisse."
        )

    return tickers


def to_timestamp(date_text):
    parsed = date.fromisoformat(str(date_text)[:10])

    stamp = datetime.combine(
        parsed,
        time.min,
        tzinfo=timezone.utc,
    )

    return int(stamp.timestamp())


def candle_date(timestamp):
    return datetime.fromtimestamp(
        int(timestamp),
        timezone.utc,
    ).date()


def validate_freshness(candles, provider):
    if not candles:
        raise RuntimeError(f"{provider}: mum verisi bos")

    last_day = candle_date(candles[-1][0])
    today = datetime.now(timezone.utc).date()
    age = (today - last_day).days

    if age < 0:
        raise RuntimeError(
            f"{provider}: gelecekte tarihli mum bulundu"
        )

    if age > MAX_CANDLE_AGE_DAYS:
        raise RuntimeError(
            f"{provider}: son mum {age} gun eski ({last_day})"
        )

    return candles


def clean_rows(rows):
    cleaned = []
    seen = set()

    for row in rows:
        try:
            day = str(row.get("Date") or "")[:10]

            if not day:
                continue

            timestamp = to_timestamp(day)

            op = (
                float(row["Open"])
                if valid_positive(row.get("Open"))
                else None
            )

            hi = (
                float(row["High"])
                if valid_positive(row.get("High"))
                else None
            )

            lo = (
                float(row["Low"])
                if valid_positive(row.get("Low"))
                else None
            )

            cl = (
                float(row["Close"])
                if valid_positive(row.get("Close"))
                else None
            )

            if None in (op, hi, lo, cl):
                continue

            # Mum fiyatlarinin matematiksel tutarliligi.
            if hi < max(op, cl, lo):
                continue

            if lo > min(op, cl, hi):
                continue

            if timestamp in seen:
                continue

            volume = valid_volume(row.get("Volume"))

            cleaned.append([
                timestamp,
                round(op, 4),
                round(hi, 4),
                round(lo, 4),
                round(cl, 4),
                volume,
            ])

            seen.add(timestamp)

        except (
            TypeError,
            ValueError,
            KeyError,
            OverflowError,
        ):
            continue

    cleaned.sort(key=lambda candle: candle[0])

    return cleaned[-MAX_CANDLES:]


def fetch_yahoo(ticker):
    response = get_session().get(
        YAHOO_URL.format(ticker),
        params={
            "range": PERIOD,
            "interval": "1d",
            "events": "div,splits",
        },
        timeout=TIMEOUT,
    )

    response.raise_for_status()

    payload = response.json()
    chart = payload.get("chart") or {}
    results = chart.get("result") or []

    if not results:
        raise RuntimeError(
            str(
                chart.get("error")
                or "Yahoo Chart veri donmedi"
            )[:180]
        )

    item = results[0]
    timestamps = item.get("timestamp") or []

    quote_groups = (
        (item.get("indicators") or {}).get("quote") or [{}]
    )

    quote = quote_groups[0] if quote_groups else {}

    arrays = {
        "Open": quote.get("open") or [],
        "High": quote.get("high") or [],
        "Low": quote.get("low") or [],
        "Close": quote.get("close") or [],
        "Volume": quote.get("volume") or [],
    }

    rows = []

    for index, stamp in enumerate(timestamps):
        try:
            day = datetime.fromtimestamp(
                int(stamp),
                timezone.utc,
            ).date().isoformat()

        except (
            TypeError,
            ValueError,
            OverflowError,
            OSError,
        ):
            continue

        row = {"Date": day}

        for key, values in arrays.items():
            row[key] = (
                values[index]
                if index < len(values)
                else None
            )

        rows.append(row)

    candles = clean_rows(rows)

    if len(candles) < MIN_HISTORY_DAYS:
        raise RuntimeError(
            f"Yahoo gecmis mum sayisi yetersiz: {len(candles)}"
        )

    validate_freshness(candles, "Yahoo")

    return candles, "Yahoo Finance Chart HTTP"


def fetch_stooq(ticker):
    response = get_session().get(
        STOOQ_URL,
        params={
            "s": ticker.lower() + ".tr",
            "i": "d",
        },
        timeout=TIMEOUT,
    )

    response.raise_for_status()

    content = response.text.strip()

    if not content or "No data" in content:
        raise RuntimeError(
            "Stooq sembol icin veri donmedi"
        )

    rows = []

    for row in csv.DictReader(io.StringIO(content)):
        rows.append({
            "Date": row.get("Date"),
            "Open": row.get("Open"),
            "High": row.get("High"),
            "Low": row.get("Low"),
            "Close": row.get("Close"),
            "Volume": row.get("Volume"),
        })

    candles = clean_rows(rows)

    if len(candles) < MIN_HISTORY_DAYS:
        raise RuntimeError(
            f"Stooq gecmis mum sayisi yetersiz: {len(candles)}"
        )

    validate_freshness(candles, "Stooq")

    return candles, "Stooq daily CSV"


def fetch_one(ticker):
    failures = []

    for provider in (fetch_yahoo, fetch_stooq):
        try:
            candles, source = provider(ticker)

            return (
                ticker,
                candles,
                source,
                None,
            )

        except Exception as exc:
            failures.append(
                f"{provider.__name__}: {str(exc)[:150]}"
            )

    return (
        ticker,
        None,
        None,
        " | ".join(failures),
    )


def load_previous():
    if not OUTPUT_FILE.exists():
        return {}, {}

    try:
        payload = json.loads(
            OUTPUT_FILE.read_text(encoding="utf-8")
        )

        records = payload.get("records", {})
        sources = payload.get("sources", {})

        if not isinstance(records, dict):
            return {}, {}

        if not isinstance(sources, dict):
            sources = {}

        return records, sources

    except Exception as exc:
        raise RuntimeError(
            "Mevcut history.json okunamadi; dosya korunuyor: "
            f"{exc}"
        ) from exc


def valid_old_candles(value):
    if not isinstance(value, list):
        return False

    valid = []
    seen = set()

    for candle in value:
        if not isinstance(candle, list) or len(candle) < 6:
            continue

        try:
            timestamp = int(candle[0])

            if timestamp in seen:
                continue

            if not all(
                valid_positive(number)
                for number in candle[1:5]
            ):
                continue

            op, hi, lo, cl = map(float, candle[1:5])

            if hi < max(op, cl, lo):
                continue

            if lo > min(op, cl, hi):
                continue

            volume = valid_volume(candle[5])

            valid.append([
                timestamp,
                round(op, 4),
                round(hi, 4),
                round(lo, 4),
                round(cl, 4),
                volume,
            ])

            seen.add(timestamp)

        except (
            TypeError,
            ValueError,
            OverflowError,
        ):
            continue

    valid.sort(key=lambda item: item[0])

    return valid[-MAX_CANDLES:] if len(valid) >= MIN_HISTORY_DAYS else None


def main():
    tickers = get_tickers()
    old_records, old_sources = load_previous()

    print("Hisse:", len(tickers))
    print("Onceki tarihsel kayit:", len(old_records))

    records = {}
    sources = {}
    errors = {}

    fresh_count = 0

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {
            pool.submit(fetch_one, ticker): ticker
            for ticker in tickers
        }

        for number, future in enumerate(
            as_completed(futures),
            1,
        ):
            ticker = futures[future]

            try:
                result_ticker, candles, source, error = future.result()

            except Exception as exc:
                result_ticker = ticker
                candles = None
                source = None
                error = str(exc)[:200]

            if candles:
                records[result_ticker] = candles
                sources[result_ticker] = source
                fresh_count += 1

            else:
                errors[result_ticker] = error or "Bilinmeyen hata"

                previous = valid_old_candles(
                    old_records.get(result_ticker)
                )

                if previous:
                    records[result_ticker] = previous

                    previous_source = old_sources.get(
                        result_ticker,
                        "Onceki kayit",
                    )

                    sources[result_ticker] = (
                        previous_source
                        + " (yenilenemedi; eski veri korundu)"
                    )

            if number % 50 == 0 or number == len(tickers):
                print(
                    f"Ilerleme: {number}/{len(tickers)} | "
                    f"yeni: {fresh_count} | "
                    f"toplam kayit: {len(records)}"
                )

    stale_count = len(records) - fresh_count
    missing_count = len(tickers) - len(records)

    # Yeterli sayida yeni veri yoksa eski dosyayi koru.
    if fresh_count < MIN_FRESH_TICKERS:
        raise RuntimeError(
            f"Yeni tarihsel veri {fresh_count} hisse. "
            f"Guvenli alt sinir {MIN_FRESH_TICKERS}. "
            "history.json degistirilmedi."
        )

    generated_at = datetime.now(
        timezone.utc
    ).isoformat()

    output = {
        "schema_version": 2,
        "generated_at": generated_at,
        "source": (
            "Yahoo Finance Chart HTTP; "
            "Stooq daily CSV fallback"
        ),
        "period": PERIOD,
        "interval": "1d",
        "candle_format": [
            "timestamp_utc",
            "open",
            "high",
            "low",
            "close",
            "volume",
        ],
        "count": len(records),
        "fresh_count": fresh_count,
        "stale_count": stale_count,
        "missing_count": missing_count,
        "sources": sources,
        "errors": errors,
        "records": records,
        "note": (
            "Gunluk OHLCV mumlaridir; canli veri degildir. "
            "Yahoo ham OHLC verisi kullanilir; Stooq gunluk yedektir. "
            "Son mum tarihi hisse bazinda kontrol edilir. "
            "Veri alinamayan hisselerde eski mumlar korunur. "
            "Eski veriler yeni veri olarak gosterilmemelidir."
        ),
    }

    DATA_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary = OUTPUT_FILE.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(
            output,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )

    temporary.replace(OUTPUT_FILE)

    print(
        "TAMAMLANDI | "
        f"evren: {len(tickers)} | "
        f"yeni: {fresh_count} | "
        f"eski kayit: {stale_count} | "
        f"kayitsiz: {missing_count}"
    )


if __name__ == "__main__":
    try:
        main()

    except Exception as exc:
        print(
            "TARIHSEL VERI GUNCELLEME BASARISIZ:",
            str(exc)[:500],
        )
        sys.exit(1)

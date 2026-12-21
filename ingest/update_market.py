
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""BIST PRO - Günlük piyasa verisi motoru.
Yahoo Chart HTTP -> Stooq günlük yedek -> eski kaydı koru.
Canlı fiyat iddiasında bulunmaz.
"""

import csv
import io
import json
import math
import re
import sys
import threading

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, date
from pathlib import Path

import pandas as pd
import requests

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
OUTPUT = DATA_DIR / "market.json"

KAP_URL = "https://www.kap.org.tr/tr/api/company/items/IGS/A"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}.IS"
STOOQ_URL = "https://stooq.com/q/d/l/"

WORKERS = 8
MIN_VALID_RECORDS = 200
PERIOD = "2y"
MAX_PRICE_AGE_DAYS = 10

THREAD_LOCAL = threading.local()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
    ),
    "Accept": "application/json,text/csv,*/*",
    "Referer": "https://www.kap.org.tr/",
}


def get_session():
    s = getattr(THREAD_LOCAL, "session", None)

    if s is None:
        s = requests.Session()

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
            pool_connections=WORKERS,
            pool_maxsize=WORKERS,
        )

        s.mount("https://", adapter)
        s.mount("http://", adapter)
        s.headers.update(HEADERS)

        THREAD_LOCAL.session = s

    return s


def stock_codes(value):
    out = set()

    keys = {
        "stockcode",
        "stock",
        "ticker",
        "symbol",
        "code",
    }

    if isinstance(value, dict):
        for key, item in value.items():
            normalized = (
                str(key)
                .lower()
                .replace("_", "")
                .replace("-", "")
            )

            if normalized in keys and isinstance(item, str):
                code = item.strip().upper()

                if re.fullmatch(r"[A-Z0-9]{3,8}", code):
                    out.add(code)

            out.update(stock_codes(item))

    elif isinstance(value, list):
        for item in value:
            out.update(stock_codes(item))

    return out


def universe():
    response = get_session().get(
        KAP_URL,
        timeout=(15, 45),
    )

    response.raise_for_status()

    codes = sorted(stock_codes(response.json()))

    if len(codes) < 300:
        raise RuntimeError(
            f"KAP hisse evreni doğrulanamadı: {len(codes)} kod"
        )

    return codes


def good(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def frame_from(rows):
    if not rows:
        return None

    frame = pd.DataFrame(rows)

    required = ["Date", "High", "Low", "Close"]

    if any(column not in frame.columns for column in required):
        return None

    for column in ("Open", "High", "Low", "Close", "Volume"):
        if column in frame:
            frame[column] = pd.to_numeric(
                frame[column],
                errors="coerce",
            )

    frame["Date"] = pd.to_datetime(
        frame["Date"],
        errors="coerce",
    )

    frame = frame.dropna(
        subset=["Date", "High", "Low", "Close"]
    )

    frame = frame[
        (frame["Close"] > 0)
        & (frame["High"] > 0)
        & (frame["Low"] > 0)
        & (frame["High"] >= frame["Low"])
        & (frame["Close"] <= frame["High"] * 1.001)
        & (frame["Close"] >= frame["Low"] * 0.999)
    ]

    if "Volume" in frame:
        frame.loc[frame["Volume"] < 0, "Volume"] = None

    frame = (
        frame.sort_values("Date")
        .drop_duplicates("Date", keep="last")
        .reset_index(drop=True)
    )

    if len(frame) < 30:
        return None

    latest = frame["Date"].iloc[-1].date()
    today = datetime.now(timezone.utc).date()
    age = (today - latest).days

    if age < 0:
        raise RuntimeError("Gelecek tarihli fiyat verisi reddedildi.")

    if age > MAX_PRICE_AGE_DAYS:
        raise RuntimeError(
            f"Fiyat verisi eski: {latest}, yaş={age} gün"
        )

    return frame


def yahoo(ticker):
    response = get_session().get(
        YAHOO_URL.format(ticker),
        params={
            "range": PERIOD,
            "interval": "1d",
            "events": "div,splits",
        },
        timeout=(15, 40),
    )

    response.raise_for_status()

    payload = response.json()
    chart = payload.get("chart") or {}
    items = chart.get("result") or []

    if not items:
        raise RuntimeError(
            str(chart.get("error") or "Yahoo veri döndürmedi")[:160]
        )

    item = items[0]
    stamps = item.get("timestamp") or []

    quote = (
        (item.get("indicators") or {}).get("quote") or [{}]
    )[0]

    arrays = {
        key: quote.get(key) or []
        for key in ("open", "high", "low", "close", "volume")
    }

    rows = []

    for index, stamp in enumerate(stamps):
        row = {
            "Date": datetime.fromtimestamp(
                stamp,
                timezone.utc,
            ).date().isoformat(),
        }

        for key, values in arrays.items():
            row[key.capitalize()] = (
                values[index]
                if index < len(values)
                else None
            )

        if good(row.get("Close")):
            rows.append(row)

    frame = frame_from(rows)

    if frame is None:
        raise RuntimeError("Yahoo günlük geçmiş verisi yetersiz.")

    return frame, "Yahoo Finance Chart HTTP", "2y/1d"


def stooq(ticker):
    response = get_session().get(
        STOOQ_URL,
        params={
            "s": ticker.lower() + ".tr",
            "i": "d",
        },
        timeout=(15, 40),
    )

    response.raise_for_status()

    if "No data" in response.text:
        raise RuntimeError("Stooq veri bulunamadı.")

    rows = []

    for item in csv.DictReader(io.StringIO(response.text)):
        rows.append({
            "Date": item.get("Date"),
            "Open": item.get("Open"),
            "High": item.get("High"),
            "Low": item.get("Low"),
            "Close": item.get("Close"),
            "Volume": item.get("Volume"),
        })

    frame = frame_from(rows)

    if frame is None:
        raise RuntimeError("Stooq geçerli günlük veri döndürmedi.")

    return frame, "Stooq daily CSV", "daily"


def calculate(frame):
    close = frame["Close"].astype(float).reset_index(drop=True)
    high_series = frame["High"].astype(float).reset_index(drop=True)
    low_series = frame["Low"].astype(float).reset_index(drop=True)

    if "Volume" in frame:
        volume = pd.to_numeric(
            frame["Volume"],
            errors="coerce",
        ).reset_index(drop=True)
    else:
        volume = pd.Series(
            [float("nan")] * len(close)
        )

    price = float(close.iloc[-1])
    previous = float(close.iloc[-2])

    delta = close.diff()

    average_gain = delta.clip(lower=0).ewm(
        alpha=1 / 14,
        min_periods=14,
        adjust=False,
    ).mean()

    average_loss = (-delta.clip(upper=0)).ewm(
        alpha=1 / 14,
        min_periods=14,
        adjust=False,
    ).mean()

    rsi = None

    if (
        pd.notna(average_gain.iloc[-1])
        and pd.notna(average_loss.iloc[-1])
    ):
        gain = float(average_gain.iloc[-1])
        loss = float(average_loss.iloc[-1])

        if loss == 0 and gain > 0:
            rsi = 100.0
        elif loss == 0:
            rsi = 50.0
        elif gain == 0:
            rsi = 0.0
        else:
            rsi = 100 - 100 / (1 + gain / loss)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()

    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(
        span=9,
        adjust=False,
    ).mean()

    previous_close = close.shift(1)

    true_range = pd.concat(
        [
            high_series - low_series,
            (high_series - previous_close).abs(),
            (low_series - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    atr_series = true_range.ewm(
        alpha=1 / 14,
        min_periods=14,
        adjust=False,
    ).mean()

    atr_value = atr_series.iloc[-1]

    atr = (
        float(atr_value)
        if pd.notna(atr_value)
        and math.isfinite(float(atr_value))
        else None
    )

    middle = close.rolling(20).mean()
    standard_deviation = close.rolling(20).std(ddof=0)

    returns = close.pct_change()

    def last(series):
        value = series.iloc[-1]

        if pd.notna(value) and math.isfinite(float(value)):
            return round(float(value), 4)

        return None

    def performance(days):
        if len(close) <= days:
            return None

        base = float(close.iloc[-days - 1])

        if base <= 0:
            return None

        return round((price / base - 1) * 100, 2)

    recent_returns = returns.tail(20)

    volatility = (
        recent_returns.std() * math.sqrt(252) * 100
        if recent_returns.count() >= 20
        else None
    )

    valid_volume = volume.dropna()
    recent_volume = valid_volume.tail(20)

    high252 = float(high_series.tail(252).max())
    low252 = float(low_series.tail(252).min())

    latest_date = frame["Date"].iloc[-1].date()

    return {
        "price": round(price, 4),
        "previous_close": round(previous, 4),

        "change_pct": (
            round((price / previous - 1) * 100, 3)
            if previous > 0 else None
        ),

        "rsi": round(rsi, 2) if rsi is not None else None,

        "macd": last(macd_line) if len(close) >= 26 else None,

        "macd_signal": (
            last(signal_line) if len(close) >= 35 else None
        ),

        "macd_histogram": (
            round(float(macd_line.iloc[-1] - signal_line.iloc[-1]), 4)
            if len(close) >= 35 else None
        ),

        "ma20": (
            round(float(close.tail(20).mean()), 4)
            if len(close) >= 20 else None
        ),

        "ma50": (
            round(float(close.tail(50).mean()), 4)
            if len(close) >= 50 else None
        ),

        "ma100": (
            round(float(close.tail(100).mean()), 4)
            if len(close) >= 100 else None
        ),

        "ma200": (
            round(float(close.tail(200).mean()), 4)
            if len(close) >= 200 else None
        ),

        "atr14": round(atr, 4) if atr is not None else None,

        "atr_pct": (
            round(atr / price * 100, 3)
            if atr is not None and price > 0 else None
        ),

        "bb_upper": last(middle + 2 * standard_deviation),
        "bb_middle": last(middle),
        "bb_lower": last(middle - 2 * standard_deviation),

        "return_20d_pct": performance(20),
        "return_60d_pct": performance(60),
        "return_120d_pct": performance(120),

        "volatility20_annualized_pct": (
            round(float(volatility), 2)
            if volatility is not None and pd.notna(volatility)
            else None
        ),

        "volume": (
            int(volume.iloc[-1])
            if len(volume)
            and pd.notna(volume.iloc[-1])
            and volume.iloc[-1] >= 0
            else None
        ),

        "avg_volume20": (
            int(recent_volume.mean())
            if len(recent_volume) >= 15
            else None
        ),

        "high252": round(high252, 4),
        "low252": round(low252, 4),

        "drawdown252_pct": (
            round((price / high252 - 1) * 100, 2)
            if high252 > 0 else None
        ),

        "history_days": len(close),
        "as_of": latest_date.isoformat(),
    }


def fetch(ticker):
    errors = []

    for provider in (yahoo, stooq):
        try:
            frame, source, period = provider(ticker)

            result = calculate(frame)

            result.update({
                "ticker": ticker,
                "currency": "TRY",
                "source": source,
                "price_source": source,
                "period": "1d",
                "history_period": period,
                "delay": "Günlük/gecikmeli; canlı fiyat değildir.",
                "price_adjustment": (
                    "Ham kapanış; düzeltilmiş fiyat değildir."
                ),
                "refresh_status": "GUNCEL_GUNLUK_GECMIS",
                "price_timestamp": (
                    result["as_of"] + " günlük kapanış"
                ),
            })

            return ticker, result, None

        except Exception as exc:
            errors.append(
                provider.__name__ + ": " + str(exc)[:160]
            )

    return ticker, None, " | ".join(errors)


def old_records():
    if not OUTPUT.exists():
        return {}

    try:
        payload = json.loads(
            OUTPUT.read_text(encoding="utf-8")
        )

        records = (
            payload.get("records", [])
            if isinstance(payload, dict)
            else []
        )

        return {
            item["ticker"]: item
            for item in records
            if isinstance(item, dict) and item.get("ticker")
        }

    except Exception:
        return {}


def atomic_write(path, payload):
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temp = path.with_suffix(path.suffix + ".tmp")

    temp.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    temp.replace(path)


def main():
    print("KAP hisse evreni alınıyor...", flush=True)

    codes = universe()
    old = old_records()

    print(
        "KAP:",
        len(codes),
        "önceki kayıt:",
        len(old),
        flush=True,
    )

    output = {}
    errors = {}

    with ThreadPoolExecutor(
        max_workers=WORKERS
    ) as pool:

        futures = {
            pool.submit(fetch, ticker): ticker
            for ticker in codes
        }

        for number, future in enumerate(
            as_completed(futures),
            1,
        ):
            ticker = futures[future]

            try:
                _, record, error = future.result()
            except Exception as exc:
                record = None
                error = str(exc)[:200]

            if record is not None:
                output[ticker] = record

            else:
                errors[ticker] = error or "Bilinmeyen veri hatası"

                if ticker in old:
                    stale = dict(old[ticker])

                    stale["refresh_status"] = (
                        "YENILENEMEDI_ESKI_KAYIT"
                    )

                    stale["refresh_error"] = errors[ticker]
                    stale["is_stale"] = True

                    output[ticker] = stale

            if number % 50 == 0:
                print(
                    f"İlerleme {number}/{len(codes)} "
                    f"| kayıt {len(output)}",
                    flush=True,
                )

    fresh = sum(
        1
        for record in output.values()
        if record.get("refresh_status")
        == "GUNCEL_GUNLUK_GECMIS"
    )

    stale_count = sum(
        1
        for record in output.values()
        if record.get("refresh_status")
        == "YENILENEMEDI_ESKI_KAYIT"
    )

    if fresh < MIN_VALID_RECORDS:
        raise RuntimeError(
            f"Yeni veri {fresh}; güvenli eşik "
            f"{MIN_VALID_RECORDS}. market.json korunuyor."
        )

    records = [
        output[ticker]
        for ticker in sorted(output)
    ]

    now = datetime.now(timezone.utc).isoformat()

    payload = {
        "schema_version": 4,
        "generated_at": now,
        "market_data_status": "DELAYED_OR_END_OF_DAY",
        "universe_source": "KAP public company endpoint",
        "price_source": (
            "Yahoo Chart HTTP; Stooq daily fallback"
        ),
        "history_period": PERIOD,
        "price_adjustment": (
            "Ham kapanış; düzeltilmiş fiyat değildir."
        ),
        "universe_count": len(codes),
        "received_count": len(records),
        "fresh_count": fresh,
        "stale_count": stale_count,
        "missing_count": len(codes) - len(records),
        "records": records,
        "errors": sorted(errors),
        "error_details": errors,
        "data_note": (
            "Günlük/gecikmeli kapanış verisidir; canlı veya "
            "15 dakikalık veri değildir. Her kayıtta source, "
            "as_of ve refresh_status alanlarını kontrol edin. "
            "Eski kayıtlar güncel fiyat olarak değerlendirilmemelidir. "
            "Eksik veri sıfır değildir."
        ),
    }

    atomic_write(OUTPUT, payload)

    print(
        f"Bitti | evren {len(codes)} "
        f"| yeni {fresh} "
        f"| eski kayıt {stale_count} "
        f"| kayıtsız {len(codes) - len(records)}",
        flush=True,
    )


if __name__ == "__main__":
    try:
        main()

    except Exception as exc:
        print(
            "VERİ GÜNCELLEME BAŞARISIZ:",
            str(exc)[:500],
        )
        sys.exit(1)

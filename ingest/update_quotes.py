
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
BIST ANALIZ MERKEZI PRO - FIYAT TOPLAMA MOTORU

Kaynak sirasi:
1. Yahoo Finance yfinance - 15 dakikalik
2. Yahoo Finance Chart HTTP - 15 dakikalik
3. Stooq - gunluk yedek

Kurallar:
- Seans icinde 45 dakikadan eski mum kabul edilmez.
- Seans disinda son islem gununun mumu 72 saate kadar korunur.
- Hafta sonu cuma kapanis verisi kullanilabilir.
- Eski fiyat guncel fiyat diye etiketlenmez.
- Kaynak hatalari raporlanir.
- Eksik fiyat sifir yapilmaz.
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
REQUEST_TIMEOUT = 15

STOOQ_TIMEOUT = 8
STOOQ_WORKERS = 6
STOOQ_BATCH_SIZE = 12

ISTANBUL = ZoneInfo("Europe/Istanbul")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
    ),
    "Accept": "application/json,text/csv,*/*",
    "Connection": "keep-alive",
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
        return math.isfinite(value) and 0 < value < 1000000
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
    """
    Seans icinde guncel mum kontrolu.
    Seans disinda son islem gunu mumunu koruma kontrolu.
    """

    seconds = (now - stamp).total_seconds()

    if seconds < -60:
        return False

    age = quote_age(stamp, now)

    local_now = now.astimezone(ISTANBUL)
    local_stamp = stamp.astimezone(ISTANBUL)

    # SEANS ICINDE:
    # Yalnizca bugunun son 45 dakikalik mumu kabul edilir.
    if bist_session_open(now):
        if age > 45:
            return False

        if local_stamp.date() != local_now.date():
            return False

        if local_stamp.weekday() >= 5:
            return False

        return True

    # SEANS DISINDA:
    # Hafta sonu ve kapanis sonrasi son islem gununun
    # 15 dakikalik mumunu reddetme.
    if local_stamp.weekday() >= 5:
        return False

    # Mum BIST seans saatleri icinde olusmus olmali.
    local_time = (local_stamp.hour, local_stamp.minute)

    if local_time < (10, 0) or local_time > (18, 10):
        return False

    # Son islem gunu verisi en fazla 72 saat korunur.
    # Daha eski veri guncel kabul edilmez.
    if age > 72 * 60:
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
            frame = data.xs(
                symbol,
                axis=1,
                level=1
            ).copy()

        else:
            return None

    else:
        frame = data.copy()

    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)

    if "Close" not in frame.columns:
        return None

    return frame.dropna(
        subset=["Close"]
    ).sort_index()


def accept_intraday(record, frame, now):
    if frame is None or len(frame) < 2:
        return False

    try:
        local_index = localize_index(frame.index)
        stamp = to_utc(frame.index[-1])

        price = float(frame["Close"].iloc[-1])

    except Exception:
        return False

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

    try:
        previous_close = float(
            previous_days["Close"].iloc[-1]
        )
    except (TypeError, ValueError, IndexError):
        return False

    if not valid_price(previous_close):
        return False

    if "Volume" in today.columns:
        volume_data = pd.to_numeric(
            today["Volume"],
            errors="coerce"
        ).fillna(0)
    else:
        volume_data = pd.Series(
            0,
            index=today.index
        )

    volume = int(volume_data.sum())

    age = quote_age(stamp, now)

    record.update({
        "price": round(price, 4),
        "previous_close": round(previous_close, 4),
        "change_pct": round(
            (price / previous_close - 1) * 100,
            3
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

    chart = payload.get("chart", {})
    result = chart.get("result") or []

    if not result:
        error = chart.get("error")
        raise RuntimeError(str(error or "Yahoo veri yok"))

    item = result[0]

    timestamps = item.get("timestamp") or []

    quote_data = (
        item.get("indicators", {}).get("quote") or [{}]
    )[0]

    closes = quote_data.get("close") or []
    volumes = quote_data.get("volume") or []

    valid_indices = [
        i
        for i, value in enumerate(closes)
        if i < len(timestamps) and valid_price(value)
    ]

    if len(valid_indices) < 2:
        return False

    index = valid_indices[-1]

    stamp = datetime.fromtimestamp(
        timestamps[index],
        timezone.utc
    )

    if not intraday_bar_is_usable(stamp, now):
        return False

    local_day = stamp.astimezone(ISTANBUL).date()

    previous_indices = [
        i
        for i in valid_indices
        if datetime.fromtimestamp(
            timestamps[i],
            timezone.utc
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
            timestamps[i],
            timezone.utc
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
            (price / previous_close - 1) * 100,
            3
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
    """
    Stooq gunluk yedek.
    Gunluk veri 15 dakikalik veya canli diye sunulmaz.
    """

    symbol = ticker.lower() + ".tr"
    url = "https://stooq.com/q/d/l/"

    response = SESSION.get(
        url,
        params={
            "s": symbol,
            "i": "d",
        },
        timeout=STOOQ_TIMEOUT,
    )

    response.raise_for_status()

    rows = list(
        csv.DictReader(
            io.StringIO(response.text)
        )
    )

    rows = [
        row
        for row in rows
        if row.get("Date")
        and valid_price(row.get("Close"))
    ]

    if len(rows) < 2:
        return False

    row = rows[-1]
    previous_row = rows[-2]

    stamp = datetime.strptime(
        row["Date"],
        "%Y-%m-%d"
    ).replace(tzinfo=ISTANBUL).astimezone(timezone.utc)

    price = float(row["Close"])
    previous_close = float(previous_row["Close"])

    if not valid_price(previous_close):
        return False

    age = quote_age(stamp, now)

    # Stooq gunluk verisi de 72 saatten eskiyse kullanilmaz.
    if age > 72 * 60:
        return False

    try:
        volume = max(
            0,
            int(float(row.get("Volume") or 0))
        )
    except (TypeError, ValueError, OverflowError):
        volume = 0

    record.update({
        "price": round(price, 4),
        "previous_close": round(previous_close, 4),
        "change_pct": round(
            (price / previous_close - 1) * 100,
            3
        ),
        "volume": volume,
        "as_of": row["Date"],
        "quote_time": stamp.isoformat(),
        "quote_age_minutes": age,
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
            function(
                ticker,
                records[ticker],
                now
            )
        )

        return ticker, success, None

    except Exception as exc:
        return ticker, False, str(exc)[:200]


def preserve_stale_quote(record, now):
    record["quote_status"] = "STALE_LAST_KNOWN"

    record["quote_source"] = (
        record.get("quote_source")
        or "Onceki kayit (yenilenemedi)"
    )

    try:
        if record.get("quote_time"):
            stamp = to_utc(record["quote_time"])
            record["quote_age_minutes"] = quote_age(
                stamp,
                now
            )
        else:
            record["quote_age_minutes"] = None

    except (
        TypeError,
        ValueError,
        OverflowError
    ):
        record["quote_age_minutes"] = None

    return record


def run_stooq_fallback(missing, records, now, counts):
    """
    Stooq isteklerini tum hisseler icin dener.
    Tek bir baglanti hatasi diger hisseleri durdurmaz.
    """

    if not missing:
        counts["stooq_errors"] = 0
        counts["stooq_skipped"] = 0
        return

    errors = 0

    for start in range(
        0,
        len(missing),
        STOOQ_BATCH_SIZE
    ):
        batch = missing[
            start:start + STOOQ_BATCH_SIZE
        ]

        with ThreadPoolExecutor(
            max_workers=STOOQ_WORKERS
        ) as pool:

            futures = [
                pool.submit(
                    run_fallback,
                    stooq_daily_fallback,
                    ticker,
                    records,
                    now,
                )
                for ticker in batch
            ]

            for future in as_completed(futures):
                ticker, success, error = future.result()

                if success:
                    counts["stooq_1d"] += 1

                elif error:
                    errors += 1

                    print(
                        "STOOQ HATA:",
                        ticker,
                        error
                    )

        print(
            "STOOQ ilerleme:",
            min(start + len(batch), len(missing)),
            "/",
            len(missing)
        )

    counts["stooq_errors"] = errors
    counts["stooq_skipped"] = 0
    counts["stooq_circuit_breaker"] = 0


def main():
    if not MARKET.exists():
        raise FileNotFoundError(
            f"Piyasa dosyasi bulunamadi: {MARKET}"
        )

    payload = json.loads(
        MARKET.read_text(encoding="utf-8")
    )

    records = payload.get("records", [])

    if not isinstance(records, list) or len(records) < 200:
        raise RuntimeError(
            f"Market evreni eksik veya hatali: {len(records)}"
        )

    by = {
        item["ticker"]: item
        for item in records
        if isinstance(item, dict)
        and item.get("ticker")
    }

    if len(by) < 200:
        raise RuntimeError(
            f"Gecerli hisse kaydi yetersiz: {len(by)}"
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

    print("BIST fiyat guncelleme basladi.")
    print("Hisse sayisi:", len(tickers))
    print("Zaman:", now.isoformat())
    print("Seans acik:", bist_session_open(now))

    # -------------------------------------------------
    # 1. YAHOO YFINANCE TOPLU 15 DAKIKALIK VERI
    # -------------------------------------------------

    print("\n1/3 Yahoo yfinance basladi.")

    for start in range(
        0,
        len(tickers),
        BATCH_SIZE
    ):
        batch = tickers[
            start:start + BATCH_SIZE
        ]

        symbols = [
            ticker + ".IS"
            for ticker in batch
        ]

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

                    if accept_intraday(
                        by[ticker],
                        frame,
                        now
                    ):
                        counts["yfinance_15m"] += 1

                except Exception as exc:
                    print(
                        "YFINANCE HISSE HATASI:",
                        ticker,
                        str(exc)[:150]
                    )

        except Exception as exc:
            print(
                "YFINANCE GRUP HATASI:",
                start,
                str(exc)[:200]
            )

        print(
            "Yahoo ilerleme:",
            min(start + len(batch), len(tickers)),
            "/",
            len(tickers)
        )

        time.sleep(0.5)

    # -------------------------------------------------
    # 2. YAHOO CHART HTTP ALTERNATIF ERISIM
    # -------------------------------------------------

    missing = [
        ticker
        for ticker in tickers
        if not by[ticker].get("_quote_refreshed")
    ]

    print(
        "\n2/3 Yahoo HTTP yedek basladi:",
        len(missing)
    )

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as pool:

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

        completed = 0

        for future in as_completed(futures):
            ticker, success, error = future.result()

            if success:
                counts["yahoo_http_15m"] += 1

            elif error:
                print(
                    "YAHOO HTTP HATA:",
                    ticker,
                    error
                )

            completed += 1

            if completed % 50 == 0:
                print(
                    "Yahoo HTTP ilerleme:",
                    completed,
                    "/",
                    len(missing)
                )

    # -------------------------------------------------
    # 3. STOOQ GUNLUK YEDEK
    # -------------------------------------------------

    missing = [
        ticker
        for ticker in tickers
        if not by[ticker].get("_quote_refreshed")
    ]

    print(
        "\n3/3 Stooq gunluk yedek basladi:",
        len(missing)
    )

    run_stooq_fallback(
        missing,
        by,
        now,
        counts
    )

    # -------------------------------------------------
    # 4. ESKI FIYATLARI ACIKCA ISARETLE
    # -------------------------------------------------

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

    completed_at = datetime.now(
        timezone.utc
    ).isoformat()

    if counts["yfinance_15m"] or counts["yahoo_http_15m"]:
        market_status = "15_MINUTE_INTRADAY_BEST_EFFORT"

    elif counts["stooq_1d"]:
        market_status = "DELAYED_OR_END_OF_DAY"

    else:
        market_status = "ALL_QUOTES_STALE"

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

        "market_data_status": market_status,

        "quote_status": (
            "MULTI_PROVIDER_PARTIAL"
            if counts["stale_preserved"]
            else "MULTI_PROVIDER_OK"
        ),

        "quote_note": (
            "Hisse bazinda quote_source, quote_interval, "
            "quote_time ve quote_age_minutes alanlari "
            "esas alinmalidir. Yahoo HTTP ayni saglayicinin "
            "alternatif erisim yoludur. Stooq bagimsiz "
            "gunluk yedektir. Seans disinda son islem "
            "gununun 15 dakikalik mumu 72 saate kadar "
            "korunabilir. Eski fiyatlar guncel fiyat olarak "
            "kabul edilmez. Stooq verisi canli veya 15 "
            "dakikalik veri degildir."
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

    report = {
        "generated_at": completed_at,
        "records": len(records),
        "updated": updated,
        "counts": counts,
        "stale": len(errors),
        "market_data_status": market_status,
    }

    print("\n===== FIYAT GUNCELLEME RAPORU =====")

    print(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2
        )
    )

    if updated == 0:
        print(
            "UYARI: Hicbir saglayicidan yeni fiyat alinmadi."
        )


if __name__ == "__main__":
    try:
        main()

    except Exception as exc:
        print(
            "FIYAT GUNCELLEME BASARISIZ:",
            str(exc)[:500]
        )
        sys.exit(1)

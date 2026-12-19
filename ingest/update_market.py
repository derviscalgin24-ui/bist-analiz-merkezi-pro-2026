
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""BIST PRO gunluk veri motoru: Yahoo Chart HTTP -> Stooq -> eski kaydi koru."""

import csv
import io
import json
import math
import re
import sys

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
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

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    "Accept": "application/json,text/csv,*/*",
    "Referer": "https://www.kap.org.tr/"
}


def session():
    s = requests.Session()

    retry = Retry(
        total=3,
        connect=3,
        read=2,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"])
    )

    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=WORKERS,
        pool_maxsize=WORKERS
    )

    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update(HEADERS)

    return s


S = session()


def stock_codes(x):
    out = set()

    keys = {
        "stockcode",
        "stock",
        "ticker",
        "symbol",
        "code"
    }

    if isinstance(x, dict):
        for k, v in x.items():

            normalized = str(k).lower().replace("_", "").replace("-", "")

            if normalized in keys and isinstance(v, str):
                c = v.strip().upper()

                if re.fullmatch(r"[A-Z0-9]{3,8}", c):
                    out.add(c)

            out |= stock_codes(v)

    elif isinstance(x, list):
        for v in x:
            out |= stock_codes(v)

    return out


def universe():
    r = S.get(KAP_URL, timeout=(15, 45))
    r.raise_for_status()

    codes = sorted(stock_codes(r.json()))

    if len(codes) < 300:
        raise RuntimeError(
            f"KAP evreni dogrulanamadi: {len(codes)} kod"
        )

    return codes


def good(v):
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def frame_from(rows):
    if not rows:
        return None

    d = pd.DataFrame(rows)

    for c in ("Open", "High", "Low", "Close", "Volume"):
        if c in d:
            d[c] = pd.to_numeric(d[c], errors="coerce")

    d = d.dropna(subset=["High", "Low", "Close"])

    d = d[
        (d.Close > 0) &
        (d.High > 0) &
        (d.Low > 0)
    ]

    d = d.sort_values("Date").drop_duplicates(
        "Date",
        keep="last"
    )

    return d if len(d) >= 30 else None


def yahoo(ticker):
    r = S.get(
        YAHOO_URL.format(ticker),
        params={
            "range": PERIOD,
            "interval": "1d",
            "events": "div,splits"
        },
        timeout=(15, 40)
    )

    r.raise_for_status()

    chart = r.json().get("chart") or {}
    items = chart.get("result") or []

    if not items:
        raise RuntimeError(
            str(chart.get("error") or "Yahoo veri donmedi")[:160]
        )

    item = items[0]
    stamps = item.get("timestamp") or []

    q = (
        (item.get("indicators") or {}).get("quote") or [{}]
    )[0]

    arrays = {
        k: q.get(k) or []
        for k in ("open", "high", "low", "close", "volume")
    }

    rows = []

    for i, t in enumerate(stamps):

        row = {
            "Date": datetime.fromtimestamp(
                t,
                timezone.utc
            ).date().isoformat()
        }

        for k, a in arrays.items():
            row[k.capitalize()] = (
                a[i] if i < len(a) else None
            )

        if good(row["Close"]):
            rows.append(row)

    d = frame_from(rows)

    if d is None:
        raise RuntimeError(
            "Yahoo gecerli gunluk gecmis yetersiz"
        )

    return d, "Yahoo Finance Chart HTTP", "2y/1d"


def stooq(ticker):
    r = S.get(
        STOOQ_URL,
        params={
            "s": ticker.lower() + ".tr",
            "i": "d"
        },
        timeout=(15, 40)
    )

    r.raise_for_status()

    rows = []

    for x in csv.DictReader(io.StringIO(r.text)):
        rows.append({
            "Date": x.get("Date"),
            "Open": x.get("Open"),
            "High": x.get("High"),
            "Low": x.get("Low"),
            "Close": x.get("Close"),
            "Volume": x.get("Volume")
        })

    d = frame_from(rows)

    if d is None:
        raise RuntimeError(
            "Stooq gecerli gunluk veri donmedi"
        )

    return d, "Stooq daily CSV", "gunluk"


def calc(d):

    c = d.Close.astype(float).reset_index(drop=True)
    h = d.High.astype(float).reset_index(drop=True)
    l = d.Low.astype(float).reset_index(drop=True)

    if "Volume" in d:
        vol = pd.to_numeric(
            d.Volume,
            errors="coerce"
        ).reset_index(drop=True)
    else:
        vol = pd.Series(
            [float("nan")] * len(c)
        )

    p = float(c.iloc[-1])
    prev = float(c.iloc[-2])

    delta = c.diff()

    ag = delta.clip(lower=0).ewm(
        alpha=1/14,
        min_periods=14,
        adjust=False
    ).mean()

    al = (-delta.clip(upper=0)).ewm(
        alpha=1/14,
        min_periods=14,
        adjust=False
    ).mean()

    rsi = None

    if pd.notna(ag.iloc[-1]) and pd.notna(al.iloc[-1]):

        g = float(ag.iloc[-1])
        z = float(al.iloc[-1])

        if z == 0 and g > 0:
            rsi = 100.0
        elif z == 0:
            rsi = 50.0
        elif g == 0:
            rsi = 0.0
        else:
            rsi = 100 - 100 / (1 + g / z)

    e12 = c.ewm(span=12, adjust=False).mean()
    e26 = c.ewm(span=26, adjust=False).mean()

    ml = e12 - e26
    sig = ml.ewm(span=9, adjust=False).mean()

    # ATR 14 HESAPLAMASI - DUZELTILDI

    pc = c.shift(1)

    tr = pd.concat(
        [
            h - l,
            (h - pc).abs(),
            (l - pc).abs()
        ],
        axis=1
    ).max(axis=1)

    atr_series = tr.ewm(
        alpha=1/14,
        min_periods=14,
        adjust=False
    ).mean()

    atr_value = atr_series.iloc[-1]

    atr = (
        float(atr_value)
        if pd.notna(atr_value)
        and math.isfinite(float(atr_value))
        else None
    )

    # BOLLINGER BANTLARI

    mid = c.rolling(20).mean()
    sd = c.rolling(20).std(ddof=0)

    ret = c.pct_change()

    def last(s):
        v = s.iloc[-1]

        if pd.notna(v) and math.isfinite(float(v)):
            return round(float(v), 4)

        return None

    def perf(n):
        if len(c) <= n:
            return None

        b = float(c.iloc[-n-1])

        return round((p / b - 1) * 100, 2) if b else None

    vv = (
        ret.tail(20).std() * math.sqrt(252) * 100
        if ret.tail(20).count() >= 20
        else None
    )

    vclean = vol.dropna()

    high = float(h.tail(252).max())
    low = float(l.tail(252).min())

    return {

        "price": round(p, 4),

        "previous_close": round(prev, 4),

        "change_pct": (
            round((p / prev - 1) * 100, 3)
            if prev else None
        ),

        "rsi": (
            round(rsi, 2)
            if rsi is not None else None
        ),

        "macd": last(ml) if len(c) >= 26 else None,

        "macd_signal": (
            last(sig) if len(c) >= 35 else None
        ),

        "macd_histogram": (
            round(float(ml.iloc[-1] - sig.iloc[-1]), 4)
            if len(c) >= 35 else None
        ),

        "ma20": (
            round(float(c.tail(20).mean()), 4)
            if len(c) >= 20 else None
        ),

        "ma50": (
            round(float(c.tail(50).mean()), 4)
            if len(c) >= 50 else None
        ),

        "ma100": (
            round(float(c.tail(100).mean()), 4)
            if len(c) >= 100 else None
        ),

        "ma200": (
            round(float(c.tail(200).mean()), 4)
            if len(c) >= 200 else None
        ),

        "atr14": (
            round(atr, 4)
            if atr is not None else None
        ),

        "atr_pct": (
            round(atr / p * 100, 3)
            if atr is not None and p else None
        ),

        "bb_upper": last(mid + 2 * sd),

        "bb_middle": last(mid),

        "bb_lower": last(mid - 2 * sd),

        "return_20d_pct": perf(20),

        "return_60d_pct": perf(60),

        "return_120d_pct": perf(120),

        "volatility20_annualized_pct": (
            round(float(vv), 2)
            if vv is not None and pd.notna(vv)
            else None
        ),

        "volume": (
            int(vol.iloc[-1])
            if len(vol)
            and pd.notna(vol.iloc[-1])
            and vol.iloc[-1] >= 0
            else None
        ),

        "avg_volume20": (
            int(vclean.tail(20).mean())
            if len(vclean.tail(20)) >= 15
            else None
        ),

        "high252": round(high, 4),

        "low252": round(low, 4),

        "drawdown252_pct": (
            round((p / high - 1) * 100, 2)
            if high else None
        ),

        "history_days": len(c),

        "as_of": str(d.Date.iloc[-1])
    }


def fetch(t):
    errors = []

    for fn in (yahoo, stooq):

        try:
            d, src, period = fn(t)

            x = calc(d)

            x.update({
                "ticker": t,
                "currency": "TRY",
                "source": src,
                "price_source": src,
                "period": "1d",
                "history_period": period,
                "delay": "Gunluk/gecikmeli; canli fiyat degildir",
                "price_adjustment": "ham kapanis; duzeltilmis fiyat degildir",
                "refresh_status": "GUNCEL_GUNLUK_GECMIS"
            })

            return t, x, None

        except Exception as e:
            errors.append(
                fn.__name__ + ": " + str(e)[:140]
            )

    return t, None, " | ".join(errors)


def old_records():

    if not OUTPUT.exists():
        return {}

    try:
        p = json.loads(
            OUTPUT.read_text(encoding="utf-8")
        )

        a = (
            p.get("records", [])
            if isinstance(p, dict)
            else []
        )

        return {
            x["ticker"]: x
            for x in a
            if isinstance(x, dict) and x.get("ticker")
        }

    except Exception:
        return {}


def main():

    print("KAP hisse evreni aliniyor...")

    codes = universe()
    old = old_records()

    print(
        "KAP:",
        len(codes),
        "onceki kayit:",
        len(old)
    )

    out = {}
    errors = {}

    with ThreadPoolExecutor(
        max_workers=WORKERS
    ) as pool:

        fs = [
            pool.submit(fetch, t)
            for t in codes
        ]

        for n, f in enumerate(
            as_completed(fs),
            1
        ):

            t, x, e = f.result()

            if x:
                out[t] = x

            else:
                errors[t] = e

                if t in old:
                    stale = dict(old[t])

                    stale["refresh_status"] = (
                        "YENILENEMEDI_ESKI_KAYIT"
                    )

                    stale["refresh_error"] = e

                    out[t] = stale

            if n % 50 == 0:
                print(
                    "Ilerleme",
                    n,
                    "/",
                    len(codes),
                    "kayit",
                    len(out)
                )

    fresh = sum(
        1
        for x in out.values()
        if x.get("refresh_status")
        != "YENILENEMEDI_ESKI_KAYIT"
    )

    if fresh < MIN_VALID_RECORDS:
        raise RuntimeError(
            f"Yeni veri {fresh}; guvenli esik "
            f"{MIN_VALID_RECORDS}. market.json korunuyor."
        )

    records = [
        out[t]
        for t in sorted(out)
    ]

    now = datetime.now(timezone.utc).isoformat()

    payload = {
        "schema_version": 3,
        "generated_at": now,
        "market_data_status": "DELAYED_OR_END_OF_DAY",
        "universe_source": "KAP public company endpoint",
        "price_source": "Yahoo Chart HTTP; Stooq daily fallback",
        "history_period": PERIOD,
        "price_adjustment": "ham kapanis; duzeltilmis fiyat degildir",
        "universe_count": len(codes),
        "received_count": len(records),
        "fresh_count": fresh,
        "stale_count": len(records) - fresh,
        "missing_count": len(codes) - len(records),
        "records": records,
        "errors": sorted(errors),
        "error_details": errors,
        "data_note": (
            "Gunluk/gecikmeli kapanis verisi; canli veya "
            "15 dakikalik veri degildir. Her kayitta source, "
            "as_of ve refresh_status alanlarini kontrol edin. "
            "Eksik veri sifir degildir."
        )
    }

    DATA_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    tmp = OUTPUT.with_suffix(".tmp")

    tmp.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":")
        ),
        encoding="utf-8"
    )

    tmp.replace(OUTPUT)

    print(
        "Bitti | evren",
        len(codes),
        "| yeni",
        fresh,
        "| eski kayit",
        len(records) - fresh,
        "| kayitsiz",
        len(codes) - len(records)
    )


if __name__ == "__main__":

    try:
        main()

    except Exception as e:
        print(
            "VERI GUNCELLEME BASARISIZ:",
            str(e)[:500]
        )

        sys.exit(1)

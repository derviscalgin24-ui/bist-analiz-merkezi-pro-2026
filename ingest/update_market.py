#!/usr/bin/env python3
# BIST Analiz Merkezi PRO - Günlük veri toplama

import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "market.json"

# KAP aktif BIST şirketleri listesi (IGS = BIST şirketleri, A = aktif)
KAP_URL = "https://www.kap.org.tr/tr/api/company/items/IGS/A"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.kap.org.tr/tr/",
}


def get_stock_codes(data):
    codes = set()

    accepted_keys = {
        "stockcode",
        "stock",
        "ticker",
        "symbol",
        "code",
    }

    if isinstance(data, dict):
        for key, value in data.items():
            normalized = (
                str(key).lower().replace("_", "").replace("-", "")
            )

            if normalized in accepted_keys and isinstance(value, str):
                code = value.strip().upper()

                if re.fullmatch(r"[A-Z0-9]{3,8}", code):
                    codes.add(code)

            codes.update(get_stock_codes(value))

    elif isinstance(data, list):
        for item in data:
            codes.update(get_stock_codes(item))

    return codes


def get_universe():
    session = requests.Session()
    session.headers.update(HEADERS)

    response = session.get(KAP_URL, timeout=40)
    response.raise_for_status()

    try:
        data = response.json()
    except ValueError as error:
        raise RuntimeError(
            "KAP yanıtı JSON değil. KAP erişimi veya sayfa yanıtı değişmiş olabilir."
        ) from error

    codes = sorted(get_stock_codes(data))

    if len(codes) < 300:
        raise RuntimeError(
            f"KAP hisse listesi doğrulanamadı. Bulunan kod: {len(codes)}. "
            "Mevcut veri dosyası korunacak."
        )

    return codes


def calculate_indicators(df):
    close = df["Close"].dropna().astype(float)

    if len(close) < 2:
        return None

    price = float(close.iloc[-1])
    previous = float(close.iloc[-2])

    delta = close.diff()
    gains = delta.clip(lower=0).rolling(14).mean()
    losses = (-delta.clip(upper=0)).rolling(14).mean()

    rsi = None

    if len(close) >= 15:
        gain = gains.iloc[-1]
        loss = losses.iloc[-1]

        if pd.notna(gain) and pd.notna(loss):
            if loss == 0:
                rsi = 100.0
            else:
                rsi = float(100 - 100 / (1 + gain / loss))

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26

    macd = (
        float(macd_line.iloc[-1])
        if len(close) >= 26 else None
    )

    macd_signal = (
        float(macd_line.ewm(span=9, adjust=False).mean().iloc[-1])
        if len(close) >= 35 else None
    )

    def average(period):
        if len(close) < period:
            return None
        return round(float(close.tail(period).mean()), 4)

    return {
        "price": round(price, 4),
        "change_pct": round((price / previous - 1) * 100, 3),
        "rsi": round(rsi, 2) if rsi is not None else None,
        "macd": round(macd, 4) if macd is not None else None,
        "macd_signal": (
            round(macd_signal, 4)
            if macd_signal is not None else None
        ),
        "ma20": average(20),
        "ma50": average(50),
        "ma200": average(200),
        "volume": (
            int(df["Volume"].iloc[-1])
            if "Volume" in df.columns
            and pd.notna(df["Volume"].iloc[-1])
            else None
        ),
        "as_of": close.index[-1].strftime("%Y-%m-%d"),
    }


def main():
    print("KAP şirket listesi alınıyor...")

    codes = get_universe()
    print("Bulunan şirket sayısı:", len(codes))

    records = []
    errors = []
    symbols = [code + ".IS" for code in codes]

    for start in range(0, len(symbols), 30):
        batch = symbols[start:start + 30]

        print(
            "Fiyatlar alınıyor:",
            start + 1,
            "-",
            min(start + 30, len(symbols)),
        )

        try:
            data = yf.download(
                tickers=batch,
                period="9mo",
                interval="1d",
                group_by="ticker",
                auto_adjust=True,
                actions=False,
                progress=False,
                threads=False,
                timeout=40,
            )

            for symbol in batch:
                try:
                    if isinstance(data.columns, pd.MultiIndex):
                        if symbol not in data.columns.get_level_values(0):
                            errors.append(symbol)
                            continue
                        df = data[symbol].copy()
                    else:
                        df = data.copy()

                    if "Close" not in df.columns:
                        errors.append(symbol)
                        continue

                    df = df.dropna(subset=["Close"])
                    result = calculate_indicators(df)

                    if result is None:
                        errors.append(symbol)
                        continue

                    result.update({
                        "ticker": symbol[:-3],
                        "currency": "TRY",
                        "source": "Yahoo Finance / yfinance",
                        "period": "1d",
                        "delay": "Gecikmeli veya gün sonu verisi",
                    })

                    records.append(result)

                except Exception as error:
                    print(symbol, error)
                    errors.append(symbol)

        except Exception as error:
            print("Veri grubu hatası:", error)
            errors.extend(batch)

        time.sleep(1)

    if len(records) < 250:
        raise RuntimeError(
            f"Yeterli veri alınamadı. Başarılı: {len(records)}. "
            "Eski veri dosyası değiştirilmeyecek."
        )

    records.sort(key=lambda item: item["ticker"])

    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "market_data_status": "DELAYED_OR_END_OF_DAY",
        "universe_source": "KAP public company endpoint",
        "price_source": "Yahoo Finance via yfinance",
        "universe_count": len(codes),
        "received_count": len(records),
        "missing_count": len(codes) - len(records),
        "records": records,
        "errors": sorted(set(
            item.replace(".IS", "") for item in errors
        )),
    }

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    temporary.replace(OUTPUT)

    print("Tamamlandı:", len(records), "/", len(codes))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("VERİ GÜNCELLEME BAŞARISIZ:", error)
        sys.exit(1)

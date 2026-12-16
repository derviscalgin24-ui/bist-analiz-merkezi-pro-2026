
#!/usr/bin/env python3
# BIST Analiz Merkezi PRO - Gelişmiş teknik veri motoru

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
KAP_URL = "https://www.kap.org.tr/tr/api/company/items/IGS/A"

HEADERS = {
    "User-Agent": "Mozilla/5.0 Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.kap.org.tr/tr/",
}

PERIOD = "2y"
BATCH_SIZE = 20
MIN_RECORDS = 250


def get_stock_codes(data):
    codes = set()
    keys = {"stockcode", "stock", "ticker", "symbol", "code"}

    if isinstance(data, dict):
        for key, value in data.items():
            normalized = str(key).lower().replace("_", "").replace("-", "")
            if normalized in keys and isinstance(value, str):
                code = value.strip().upper()
                if re.fullmatch(r"[A-Z0-9]{3,8}", code):
                    codes.add(code)
            codes.update(get_stock_codes(value))

    elif isinstance(data, list):
        for item in data:
            codes.update(get_stock_codes(item))

    return codes


def get_universe():
    response = requests.get(KAP_URL, headers=HEADERS, timeout=40)
    response.raise_for_status()

    try:
        data = response.json()
    except ValueError as error:
        raise RuntimeError("KAP yanıtı JSON değil.") from error

    codes = sorted(get_stock_codes(data))

    if len(codes) < 300:
        raise RuntimeError(
            f"KAP listesi doğrulanamadı: {len(codes)} kod."
        )

    return codes


def safe_value(series, digits=4):
    try:
        value = float(series.iloc[-1])
        return round(value, digits) if pd.notna(value) else None
    except (IndexError, TypeError, ValueError):
        return None


def calculate_indicators(df):
    required = {"Close", "High", "Low"}
    if not required.issubset(df.columns):
        return None

    df = df.copy()

    for col in ("Close", "High", "Low", "Volume"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=["Close", "High", "Low"]).sort_index()

    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)

    if len(close) < 2:
        return None

    price = float(close.iloc[-1])
    previous = float(close.iloc[-2])

    # Wilder RSI 14
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1/14, min_periods=14, adjust=False
    ).mean()

    avg_loss = loss.ewm(
        alpha=1/14, min_periods=14, adjust=False
    ).mean()

    rsi = None
    if pd.notna(avg_gain.iloc[-1]) and pd.notna(avg_loss.iloc[-1]):
        g = float(avg_gain.iloc[-1])
        l = float(avg_loss.iloc[-1])

        if l == 0:
            rsi = 100.0 if g > 0 else 50.0
        elif g == 0:
            rsi = 0.0
        else:
            rsi = 100 - 100 / (1 + g / l)

    # MACD 12-26-9
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(span=9, adjust=False).mean()

    macd = safe_value(macd_line) if len(close) >= 26 else None
    macd_signal = safe_value(signal_line) if len(close) >= 35 else None
    macd_hist = (
        round(float(macd_line.iloc[-1] - signal_line.iloc[-1]), 4)
        if len(close) >= 35 else None
    )

    # Hareketli ortalamalar
    averages = {}
    for period in (20, 50, 100, 200):
        averages[f"ma{period}"] = (
            round(float(close.tail(period).mean()), 4)
            if len(close) >= period else None
        )

    # ATR 14 - Wilder
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs()
    ], axis=1).max(axis=1)

    atr_series = tr.ewm(
        alpha=1/14, min_periods=14, adjust=False
    ).mean()

    atr = safe_value(atr_series)
    atr_pct = round(atr / price * 100, 3) if atr and price else None

    # Bollinger bantları 20, 2
    middle = close.rolling(20).mean()
    deviation = close.rolling(20).std(ddof=0)

    upper = middle + 2 * deviation
    lower_band = middle - 2 * deviation

    # Performans
    def performance(days):
        if len(close) <= days:
            return None
        base = float(close.iloc[-days-1])
        return round((price / base - 1) * 100, 2) if base else None

    # Yıllıklandırılmış 20 günlük volatilite
    returns = close.pct_change()
    volatility = None

    if returns.dropna().tail(20).count() >= 20:
        volatility = round(
            float(returns.tail(20).std() * (252 ** 0.5) * 100), 2
        )

    # Hacim
    volume = df["Volume"] if "Volume" in df.columns else None

    current_volume = None
    average_volume = None

    if volume is not None:
        if pd.notna(volume.iloc[-1]):
            current_volume = int(volume.iloc[-1])

        if volume.tail(20).notna().sum() >= 15:
            average_volume = int(volume.tail(20).mean())

    high252 = round(float(high.tail(252).max()), 4)
    low252 = round(float(low.tail(252).min()), 4)

    return {
        "price": round(price, 4),
        "change_pct": round((price / previous - 1) * 100, 3),
        "rsi": round(rsi, 2) if rsi is not None else None,
        "macd": macd,
        "macd_signal": macd_signal,
        "macd_histogram": macd_hist,
        **averages,
        "atr14": atr,
        "atr_pct": atr_pct,
        "bb_upper": safe_value(upper),
        "bb_middle": safe_value(middle),
        "bb_lower": safe_value(lower_band),
        "return_20d_pct": performance(20),
        "return_60d_pct": performance(60),
        "return_120d_pct": performance(120),
        "volatility20_annualized_pct": volatility,
        "volume": current_volume,
        "avg_volume20": average_volume,
        "high252": high252,
        "low252": low252,
        "drawdown252_pct": round((price / high252 - 1) * 100, 2),
        "history_days": len(close),
        "as_of": close.index[-1].strftime("%Y-%m-%d"),
    }


def extract_frame(data, symbol):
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

    return frame


def download_batch(symbols):
    data = yf.download(
        tickers=symbols,
        period=PERIOD,
        interval="1d",
        group_by="ticker",
        auto_adjust=True,
        actions=False,
        progress=False,
        threads=False,
        timeout=45,
    )

    results = {}

    for symbol in symbols:
        try:
            frame = extract_frame(data, symbol)
            result = calculate_indicators(frame) if frame is not None else None

            if result:
                results[symbol] = result

        except Exception as error:
            print(symbol, error)

    return results


def download_one(symbol):
    data = yf.download(
        tickers=symbol,
        period=PERIOD,
        interval="1d",
        auto_adjust=True,
        actions=False,
        progress=False,
        threads=False,
        timeout=45,
    )

    frame = extract_frame(data, symbol)
    return calculate_indicators(frame) if frame is not None else None


def main():
    print("KAP şirket listesi alınıyor...")
    codes = get_universe()
    symbols = [code + ".IS" for code in codes]

    print("KAP evreni:", len(codes))

    results = {}
    errors = {}

    # Önce toplu indirme
    for start in range(0, len(symbols), BATCH_SIZE):
        batch = symbols[start:start + BATCH_SIZE]

        print(
            "Toplu veri:",
            start + 1,
            "-",
            min(start + BATCH_SIZE, len(symbols))
        )

        try:
            results.update(download_batch(batch))
        except Exception as error:
            print("Grup hatası:", error)

        time.sleep(1)

    # Başarısız hisseleri tek tek dene
    missing = [s for s in symbols if s not in results]
    print("Tekrar denenecek:", len(missing))

    for number, symbol in enumerate(missing, 1):
        try:
            result = download_one(symbol)

            if result:
                results[symbol] = result
            else:
                errors[symbol] = "Yahoo verisi yok veya OHLC eksik"

        except Exception as error:
            errors[symbol] = str(error)[:200]

        if number % 20 == 0:
            print("Tekil deneme:", number, "/", len(missing))

        time.sleep(0.25)

    records = []

    for symbol, result in results.items():
        result.update({
            "ticker": symbol[:-3],
            "currency": "TRY",
            "source": "Yahoo Finance / yfinance",
            "period": "1d",
            "delay": "Gecikmeli veya gün sonu; canlı veri değildir",
            "price_adjustment": "auto_adjust=true",
        })
        records.append(result)

    if len(records) < MIN_RECORDS:
        raise RuntimeError(
            f"Yetersiz veri: {len(records)}. Eski market.json korunacak."
        )

    records.sort(key=lambda item: item["ticker"])

    error_codes = sorted(
        symbol.replace(".IS", "") for symbol in errors
    )

    payload = {
        "schema_version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "market_data_status": "DELAYED_OR_END_OF_DAY",
        "universe_source": "KAP public company endpoint",
        "price_source": "Yahoo Finance via yfinance",
        "history_period": PERIOD,
        "price_adjustment": "auto_adjust=true",
        "universe_count": len(codes),
        "received_count": len(records),
        "missing_count": len(codes) - len(records),
        "records": records,
        "errors": error_codes,
        "error_details": {
            symbol.replace(".IS", ""): reason
            for symbol, reason in errors.items()
        },
    }

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    temporary.replace(OUTPUT)

    print("Tamamlandı:", len(records), "/", len(codes))
    print("Eksik:", len(codes) - len(records))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("VERİ GÜNCELLEME BAŞARISIZ:", error)
        sys.exit(1)

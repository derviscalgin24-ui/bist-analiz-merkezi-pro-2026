
#!/usr/bin/env python3
"""BIST hisseleri icin 2 yillik gunluk OHLCV verisi."""
import json
import time
from pathlib import Path

import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
MARKET_FILE = ROOT / "data" / "market.json"
OUTPUT_FILE = ROOT / "data" / "history.json"

def main():
    market = json.loads(MARKET_FILE.read_text(encoding="utf-8"))
    records = market.get("records", [])
    tickers = sorted({
        str(x.get("ticker", "")).strip().upper()
        for x in records if x.get("ticker")
    })

    if len(tickers) < 200:
        raise RuntimeError(f"Hisse evreni eksik: {len(tickers)}")

    result = {}
    errors = []

    for start in range(0, len(tickers), 15):
        batch = tickers[start:start + 15]
        symbols = [x + ".IS" for x in batch]

        try:
            data = yf.download(
                symbols,
                period="2y",
                interval="1d",
                group_by="ticker",
                auto_adjust=True,
                progress=False,
                threads=True,
                timeout=30
            )

            for ticker, symbol in zip(batch, symbols):
                try:
                    frame = data[symbol] if len(batch) > 1 else data
                    frame = frame.dropna(subset=["Open", "High", "Low", "Close"])
                    candles = []

                    for stamp, row in frame.iterrows():
                        candles.append([
                            int(stamp.timestamp()),
                            round(float(row["Open"]), 4),
                            round(float(row["High"]), 4),
                            round(float(row["Low"]), 4),
                            round(float(row["Close"]), 4),
                            int(row["Volume"]) if row["Volume"] == row["Volume"] else 0
                        ])

                    if len(candles) >= 30:
                        result[ticker] = candles[-520:]
                    else:
                        errors.append(ticker)

                except Exception:
                    errors.append(ticker)

        except Exception:
            errors.extend(batch)

        print(f"Islenen: {min(start + 15, len(tickers))}/{len(tickers)}")
        time.sleep(1)

    if len(result) < 200:
        raise RuntimeError(
            f"Yetersiz gecmis veri: {len(result)} hisse. Eski dosya korunuyor."
        )

    output = {
        "generated_at": market.get("generated_at"),
        "source": "Yahoo Finance / yfinance",
        "period": "2y",
        "interval": "1d",
        "count": len(result),
        "missing_count": len(errors),
        "records": result
    }

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT_FILE.with_suffix(".tmp")
    temp.write_text(
        json.dumps(output, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8"
    )
    temp.replace(OUTPUT_FILE)

    print(f"Tamamlandi: {len(result)} hisse")
    print(f"Eksik: {len(errors)}")

if __name__ == "__main__":
    main()

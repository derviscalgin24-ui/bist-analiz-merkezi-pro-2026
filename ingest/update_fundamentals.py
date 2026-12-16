

#!/usr/bin/env python3
"""KAP browser-session diagnostic. Does not write financial data."""
import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright


KAP_HOME = "https://www.kap.org.tr/tr/"
KAP_LIST = "https://www.kap.org.tr/tr/api/disclosure/list/main"


def find_disclosures(obj):
    """Find disclosure records without assuming one fixed response wrapper."""
    found = []

    def walk(value):
        if isinstance(value, dict):
            if "disclosureIndex" in value:
                found.append(value)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(obj)
    unique = {}
    for item in found:
        unique[str(item.get("disclosureIndex"))] = item
    return list(unique.values())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--output", default="data/fundamentals.json")
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--diagnose", action="store_true")
    args = parser.parse_args()

    if not args.diagnose:
        print("GUVENLIK: Bu test surumu yalnizca --diagnose modunda calisir.")
        sys.exit(2)

    market_path = Path(args.market)
    if not market_path.exists():
        print(f"HATA: Piyasa dosyasi bulunamadi: {market_path}")
        sys.exit(1)

    market = json.loads(market_path.read_text(encoding="utf-8"))
    tickers = []
    for row in market.get("records", []):
        ticker = str(row.get("ticker", "")).strip().upper()
        if ticker and ticker not in tickers:
            tickers.append(ticker)
        if len(tickers) >= max(1, args.limit):
            break

    if not tickers:
        print("HATA: market.json icinde hisse kodu bulunamadi.")
        sys.exit(1)

    today = date.today()
    payload_base = {
        "fromDate": (today - timedelta(days=730)).strftime("%d.%m.%Y"),
        "toDate": today.strftime("%d.%m.%Y"),
        "memberTypes": ["IGS", "DDK"],
    }

    print("KAP TARAMA TESTI")
    print("Hisseler:", ", ".join(tickers))
    print("Tarih araligi:", payload_base["fromDate"], "-", payload_base["toDate"])

    success = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(locale="tr-TR")
        try:
            response = page.goto(KAP_HOME, wait_until="domcontentloaded", timeout=60000)
            print("KAP ana sayfa HTTP:", response.status if response else "yanit yok")
            page.wait_for_timeout(2000)

            for ticker in tickers:
                payload = dict(payload_base)
                payload["stockCodes"] = ticker

                result = page.evaluate(
                    """async ({url, payload}) => {
                        try {
                          const r = await fetch(url, {
                            method: "POST",
                            credentials: "include",
                            headers: {
                              "Content-Type": "application/json",
                              "Accept": "application/json, text/plain, */*"
                            },
                            body: JSON.stringify(payload)
                          });
                          return {status: r.status, text: await r.text()};
                        } catch (e) {
                          return {status: 0, error: String(e)};
                        }
                    }""",
                    {"url": KAP_LIST, "payload": payload},
                )

                print(f"\n--- {ticker} ---")
                print("Bildirim servisi HTTP:", result.get("status"))

                if result.get("status") != 200:
                    print("HATA:", result.get("error") or result.get("text", "")[:500])
                    continue

                try:
                    data = json.loads(result.get("text", ""))
                except json.JSONDecodeError:
                    print("HATA: Servis JSON dondurmedi.")
                    print(result.get("text", "")[:500])
                    continue

                records = find_disclosures(data)
                print("Bulunan bildirim kaydi:", len(records))
                if not records:
                    print("Yanitin ilk 1200 karakteri:")
                    print(json.dumps(data, ensure_ascii=False)[:1200])
                    continue

                # Finansal rapor olma ihtimali yuksek en yeni kaydi sec.
                records.sort(
                    key=lambda x: str(
                        x.get("publishDate") or x.get("disclosureDate") or ""
                    ),
                    reverse=True,
                )
                chosen = None
                for item in records:
                    detail = item.get("disclosureDetail") or {}
                    basic = item.get("disclosureBasic") or {}
                    searchable = json.dumps(
                        [item, detail, basic], ensure_ascii=False
                    ).lower()
                    if any(word in searchable for word in (
                        "finansal rapor", "finansal tablo", "financial report"
                    )):
                        chosen = item
                        break

                if chosen is None:
                    chosen = records[0]

                idx = chosen.get("disclosureIndex")
                print("Secilen bildirim numarasi:", idx)
                print("Bildirim alanlari:", ", ".join(chosen.keys()))

                if not idx:
                    print("HATA: Bildirim numarasi bulunamadi.")
                    continue

                report_url = f"https://www.kap.org.tr/tr/Bildirim/{idx}"
                report_response = page.goto(
                    report_url, wait_until="domcontentloaded", timeout=60000
                )
                page.wait_for_timeout(2500)
                print("Bildirim sayfasi HTTP:",
                      report_response.status if report_response else "yanit yok")
                body = page.locator("body").inner_text(timeout=15000)
                print("Sayfa metni (ilk 2500 karakter):")
                print(body[:2500].replace("\n\n\n", "\n\n"))
                success += 1

            print("\nTEST SONUCU")
            print(f"Bildirim sayfasi acilabilen sirket: {success}/{len(tickers)}")
            print("Bu test fundamentals.json dosyasina veri yazmadi.")
            if success == 0:
                sys.exit(1)
        finally:
            browser.close()


if __name__ == "__main__":
    main()

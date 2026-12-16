
#!/usr/bin/env python3
"""KAP ve Is Yatirim finansal kaynak erisim testi."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]

KAP = "https://www.kap.org.tr"
KAP_LIST = f"{KAP}/tr/bist-sirketler"
KAP_SUMMARY = "/sirket-bilgileri/ozet/"
KAP_FINANCIAL = "/sirket-finansal-bilgileri/"

ISY_URL = (
    "https://www.isyatirim.com.tr/_Layouts/15/"
    "IsYatirim.Website/Common/Data.aspx/MaliTablo"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/json,text/plain,*/*",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8",
}


def norm(value):
    value = str(value or "").replace("ı", "i").replace("İ", "i").lower()
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", value).strip()


def kap_directory(html):
    soup = BeautifulSoup(html, "html.parser")
    result = {}

    for row in soup.find_all("tr"):
        cells = row.find_all("td", recursive=False)
        if not cells:
            continue

        anchor = cells[0].find("a", href=True)
        if anchor is None:
            continue

        href = str(anchor.get("href") or "")
        if KAP_SUMMARY not in href:
            continue

        parts = [
            div.get_text(" ", strip=True)
            for div in anchor.find_all("div")
        ]
        if not parts:
            parts = [anchor.get_text(" ", strip=True)]

        entry = {
            "url": urljoin(
                KAP,
                href.replace(KAP_SUMMARY, KAP_FINANCIAL),
            ),
            "title": (
                cells[1].get_text(" ", strip=True)
                if len(cells) > 1 else ""
            ),
        }

        for part in parts:
            for code in re.split(r"[\s,;/]+", part.upper()):
                if re.fullmatch(r"[A-Z0-9]{2,8}", code):
                    result.setdefault(code, entry)

    return result


def kap_financial_check(html):
    soup = BeautifulSoup(html, "html.parser")
    rows = [
        [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        for table in soup.find_all("table")
        for tr in table.find_all("tr")
    ]

    labels = [norm(row[0]) if row else "" for row in rows]

    balance_i = next(
        (i for i, x in enumerate(labels)
         if x == "finansal durum tablosu"),
        None,
    )
    income_i = next(
        (i for i, x in enumerate(labels)
         if x.startswith(
             "kar veya zarar ve diger kapsamli gelir tablosu"
         )),
        None,
    )

    if balance_i is None or income_i is None:
        raise ValueError("KAP finansal tablo basliklari bulunamadi")

    def read_section(start, end):
        block = rows[start:end]
        header = block[0] if block else []

        periods = [
            x.strip() for x in header[1:]
            if re.fullmatch(r"20\d{2}/\d{2}", x.strip())
        ]

        items = []
        for row in block[1:]:
            if not row or not row[0].strip():
                continue
            if norm(row[0]) in (
                "sunum para birimi",
                "finansal tablo niteligi",
            ):
                continue
            items.append(row[0].strip())

        return {
            "periods": periods,
            "item_count": len(items),
            "sample_items": items[:8],
        }

    if balance_i < income_i:
        balance = read_section(balance_i, income_i)
        income = read_section(income_i, len(rows))
    else:
        income = read_section(income_i, balance_i)
        balance = read_section(balance_i, len(rows))

    if not balance["periods"] or not income["periods"]:
        raise ValueError("KAP donem bilgileri okunamadi")

    return {
        "balance_sheet": balance,
        "income_statement": income,
    }


def isyatirim_check(session, ticker):
    today = date.today()
    periods = [
        (today.year, 9),
        (today.year, 6),
        (today.year, 3),
        (today.year - 1, 12),
    ]

    last_error = None

    for group in ("XI_29", "UFRS"):
        params = {
            "companyCode": ticker,
            "exchange": "TRY",
            "financialGroup": group,
        }

        for i, (year, month) in enumerate(periods, 1):
            params[f"year{i}"] = year
            params[f"period{i}"] = month

        try:
            response = session.get(
                ISY_URL,
                params=params,
                headers={
                    "Accept": "application/json, text/plain, */*",
                    "Referer": "https://www.isyatirim.com.tr/",
                },
                timeout=(8, 25),
            )
            response.raise_for_status()

            payload = response.json()
            items = payload.get("value") if isinstance(payload, dict) else None

            if not isinstance(items, list):
                raise ValueError("JSON value listesi bulunamadi")

            if not items:
                last_error = f"{group}: bos veri"
                continue

            samples = [
                str(x.get("itemDescTr") or x.get("itemDescEng") or "")
                for x in items[:8] if isinstance(x, dict)
            ]

            return {
                "status": "OK",
                "http": response.status_code,
                "group": group,
                "periods_requested": [
                    f"{y}/{m:02d}" for y, m in periods
                ],
                "item_count": len(items),
                "sample_items": samples,
                "url": response.url,
            }

        except Exception as exc:
            last_error = f"{group}: {type(exc).__name__}: {exc}"

    raise RuntimeError(last_error or "Is Yatirim verisi alinamadi")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument(
        "--output", default="data/fundamentals.json"
    )
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--diagnose", action="store_true")
    args = parser.parse_args()

    if not args.diagnose:
        print("Kaynak testi icin --diagnose kullanin.")
        return 2

    market_path = ROOT / args.market
    if not market_path.exists():
        print("HATA: market.json bulunamadi")
        return 1

    market = json.loads(market_path.read_text(encoding="utf-8"))

    tickers = list(dict.fromkeys(
        str(row.get("ticker", "")).strip().upper()
        for row in market.get("records", [])
        if isinstance(row, dict) and row.get("ticker")
    ))[:max(1, args.limit)]

    if not tickers:
        print("HATA: Hisse kodu bulunamadi")
        return 1

    session = requests.Session()
    session.headers.update(HEADERS)

    report = {
        "checked_at": date.today().isoformat(),
        "mode": "SOURCE_DIAGNOSTICS_ONLY",
        "financial_data_written": False,
        "kap_directory": {},
        "companies": {},
    }

    print("KAP sirket listesi test ediliyor...")

    try:
        response = session.get(KAP_LIST, timeout=(10, 35))
        response.raise_for_status()
        directory = kap_directory(response.text)

        if len(directory) < 100:
            raise ValueError(
                f"Sirket listesi eksik: {len(directory)} kod"
            )

        report["kap_directory"] = {
            "status": "OK",
            "http": response.status_code,
            "company_count": len(directory),
        }
        print("KAP sirket listesi OK:", len(directory))

    except Exception as exc:
        directory = {}
        report["kap_directory"] = {
            "status": "ERROR",
            "error": f"{type(exc).__name__}: {exc}",
        }
        print("KAP liste HATA:", type(exc).__name__, str(exc))

    kap_ok = 0
    isy_ok = 0

    for ticker in tickers:
        print(f"\n--- {ticker} ---")
        company = {}

        entry = directory.get(ticker)

        if entry:
            try:
                time.sleep(1.5)
                response = session.get(
                    entry["url"],
                    headers={"Referer": KAP_LIST},
                    timeout=(10, 35),
                )
                response.raise_for_status()

                parsed = kap_financial_check(response.text)

                company["kap_financials"] = {
                    "status": "OK",
                    "http": response.status_code,
                    "title": entry["title"],
                    "url": entry["url"],
                    **parsed,
                }
                kap_ok += 1
                print(
                    "KAP finansal tablo OK:",
                    parsed["balance_sheet"]["periods"],
                    parsed["income_statement"]["periods"],
                )

            except Exception as exc:
                company["kap_financials"] = {
                    "status": "ERROR",
                    "error": f"{type(exc).__name__}: {exc}",
                }
                print("KAP finansal HATA:", type(exc).__name__, str(exc))

        else:
            company["kap_financials"] = {
                "status": "NOT_FOUND",
                "error": "KAP sirket eslesmesi bulunamadi",
            }
            print("KAP sirket eslesmesi yok")

        try:
            data = isyatirim_check(session, ticker)
            company["isyatirim_malitablo"] = data
            isy_ok += 1
            print(
                "Is Yatirim OK:",
                data["group"],
                "kalem:",
                data["item_count"],
            )

        except Exception as exc:
            company["isyatirim_malitablo"] = {
                "status": "ERROR",
                "error": f"{type(exc).__name__}: {exc}",
            }
            print("Is Yatirim HATA:", type(exc).__name__, str(exc))

        report["companies"][ticker] = company

    report["summary"] = {
        "tested": len(tickers),
        "kap_success": kap_ok,
        "isyatirim_success": isy_ok,
        "financial_data_written": False,
    }

    output = ROOT / "data/source_diagnostics.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Eski motorun eksik veriyle yanlis karar vermesini engelle.
    fundamentals = {
        "as_of": None,
        "source": "NOT_CONNECTED_YET",
        "companies": {},
    }
    fundamentals_path = ROOT / args.output
    fundamentals_path.parent.mkdir(parents=True, exist_ok=True)
    fundamentals_path.write_text(
        json.dumps(fundamentals, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\nTEST SONUCU")
    print(json.dumps(report["summary"], ensure_ascii=False))
    print("Rapor:", output)
    return 0


if __name__ == "__main__":
    sys.exit(main())


#!/usr/bin/env python3
"""BIST finansal veri toplayici - Is Yatirim public MaliTablo API."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]

CARD_URL = (
    "https://www.isyatirim.com.tr/tr-tr/analiz/hisse/"
    "Sayfalar/sirket-karti.aspx"
)
API_URL = (
    "https://www.isyatirim.com.tr/_Layouts/15/"
    "IsYatirim.Website/Common/Data.aspx/MaliTablo"
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://www.isyatirim.com.tr/",
}


def norm(value):
    value = str(value or "").replace("İ", "i").replace("ı", "i")
    value = unicodedata.normalize("NFKD", value).lower()
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", value).strip()


def number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)

    s = str(value).strip()
    if not s or s in ("-", "--", "—", "None", "null"):
        return None

    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(" ", "").replace("%", "")

    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")

    try:
        result = float(s)
        return -result if negative else result
    except ValueError:
        return None


def period_key(value):
    match = re.search(r"(20\d{2})\s*[/.-]\s*(\d{1,2})", str(value))
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    if month not in (3, 6, 9, 12):
        return None
    return f"{year}/{month:02d}"


def company_periods(session, ticker):
    response = session.get(
        CARD_URL,
        params={"hisse": ticker},
        timeout=(10, 30),
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")

    period_select = soup.find("select", id="ddlMaliTabloFirst")
    group_select = soup.find("select", id="ddlMaliTabloGroup")

    if period_select is None:
        raise RuntimeError("Mali tablo dönem listesi bulunamadı")
    if group_select is None:
        raise RuntimeError("Finansal tablo grup bilgisi bulunamadı")

    periods = []
    for option in period_select.find_all("option"):
        key = period_key(option.get("value")) or period_key(
            option.get_text(" ", strip=True)
        )
        if key and key not in periods:
            periods.append(key)

    selected = group_select.find("option", selected=True)
    if selected is None:
        selected = group_select.find("option")

    group = selected.get("value") if selected else None
    if not group:
        raise RuntimeError("Finansal tablo grubu okunamadı")

    if not periods:
        raise RuntimeError("Finansal tablo dönemleri okunamadı")

    return periods, group


def fetch_period_chunk(session, ticker, group, periods):
    params = {
        "companyCode": ticker,
        "exchange": "TRY",
        "financialGroup": group,
    }

    for i, period in enumerate(periods, 1):
        year, month = period.split("/")
        params[f"year{i}"] = int(year)
        params[f"period{i}"] = int(month)

    response = session.get(
        API_URL,
        params=params,
        timeout=(10, 40),
    )
    response.raise_for_status()

    payload = response.json()
    rows = payload.get("value") if isinstance(payload, dict) else None

    if not isinstance(rows, list):
        raise RuntimeError("Mali tablo API yanıtı beklenen biçimde değil")

    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue

        code = str(row.get("itemCode") or "").strip()
        label = str(
            row.get("itemDescTr") or row.get("itemDescEng") or ""
        ).strip()

        if not label:
            continue

        key = code or norm(label)
        item = result.setdefault(
            key,
            {"code": code, "label": label, "values": {}},
        )

        for i, period in enumerate(periods, 1):
            item["values"][period] = number(row.get(f"value{i}"))

    return result


def fetch_all_rows(session, ticker, group, periods):
    combined = {}

    # API tek çağrıda en fazla dört dönem alır.
    for start in range(0, min(len(periods), 12), 4):
        chunk = periods[start:start + 4]
        if not chunk:
            continue

        rows = fetch_period_chunk(session, ticker, group, chunk)

        for key, item in rows.items():
            target = combined.setdefault(
                key,
                {"code": item["code"], "label": item["label"], "values": {}},
            )
            target["values"].update(item["values"])

        time.sleep(0.25)

    return combined


def find_item(rows, patterns):
    normalized = [norm(p) for p in patterns]

    for item in rows.values():
        label = norm(item["label"])
        if label in normalized:
            return item

    for item in rows.values():
        label = norm(item["label"])
        if any(label.startswith(p) for p in normalized):
            return item

    return None


def period_value(item, period):
    if not item:
        return None
    return number(item.get("values", {}).get(period))


def ttm_value(item, periods):
    """Kümülatif finansal tablo değerlerinden son 12 ayı hesaplar."""
    if not item or not periods:
        return None

    available = sorted(
        (p for p in periods if period_value(item, p) is not None),
        key=lambda p: (int(p[:4]), int(p[-2:])),
    )
    if not available:
        return None

    latest = available[-1]
    year, month = int(latest[:4]), int(latest[-2:])
    current = period_value(item, latest)

    if month == 12:
        return current

    previous_full = f"{year - 1}/12"
    previous_same = f"{year - 1}/{month:02d}"

    old_year = period_value(item, previous_full)
    old_same = period_value(item, previous_same)

    if old_year is None or old_same is None:
        return None

    return current + old_year - old_same


def extract_company(ticker, rows, periods, group):
    latest = sorted(
        periods,
        key=lambda p: (int(p[:4]), int(p[-2:])),
    )[-1]

    assets = find_item(rows, [
        "TOPLAM VARLIKLAR",
        "TOPLAM AKTİFLER",
    ])
    equity = find_item(rows, [
        "TOPLAM ÖZKAYNAKLAR",
        "ÖZKAYNAKLAR",
    ])
    cash = find_item(rows, [
        "NAKİT VE NAKİT BENZERLERİ",
        "NAKİT VE NAKİT BENZERLERİ (NET)",
    ])
    short_debt = find_item(rows, [
        "KISA VADELİ BORÇLANMALAR",
        "KISA VADELİ FİNANSAL BORÇLAR",
    ])
    long_debt = find_item(rows, [
        "UZUN VADELİ BORÇLANMALAR",
        "UZUN VADELİ FİNANSAL BORÇLAR",
    ])
    net_income = find_item(rows, [
        "DÖNEM NET KARI (ZARARI)",
        "NET DÖNEM KARI (ZARARI)",
        "DÖNEM NET KÂRI (ZARARI)",
    ])
    operating_cash = find_item(rows, [
        "İŞLETME FAALİYETLERİNDEN NAKİT AKIŞLARI",
    ])
    capex_items = [
        find_item(rows, ["MADDİ DURAN VARLIK ALIMLARI"]),
        find_item(rows, ["MADDİ OLMAYAN DURAN VARLIK ALIMLARI"]),
    ]
    capital = find_item(rows, [
        "ÖDENMİŞ SERMAYE",
        "SERMAYE",
    ])
    eps_item = find_item(rows, [
        "HİSSE BAŞINA KAZANÇ",
        "HİSSE BAŞINA KÂR",
    ])

    capex_values = [
        period_value(item, latest)
        for item in capex_items if item is not None
    ]
    capex = sum(capex_values) if capex_values else None

    ni_ttm = ttm_value(net_income, periods)
    ocf_ttm = ttm_value(operating_cash, periods)

    paid_capital = period_value(capital, latest)
    eps = ttm_value(eps_item, periods)

    # Doğrudan HBK yoksa sermaye üzerinden yaklaşık hesap.
    # Bu hesap ayrı yöntem etiketiyle işaretlenir.
    eps_method = "KAP_TABLOSU"
    if eps is None and ni_ttm is not None and paid_capital:
        eps = ni_ttm / paid_capital
        eps_method = "NET_KAR / ODENMIS_SERMAYE_TAHMINI"

    equity_value = period_value(equity, latest)
    book_value_per_share = (
        equity_value / paid_capital
        if equity_value is not None and paid_capital
        else None
    )

    result = {
        "ticker": ticker,
        "period": latest,
        "source": "Is Yatirim public MaliTablo API",
        "source_url": API_URL,
        "currency": "TRY",
        "financial_group": group,
        "net_income": ni_ttm,
        "equity": equity_value,
        "total_assets": period_value(assets, latest),
        "operating_cash_flow": ocf_ttm,
        "capex": capex,
        "short_term_debt": period_value(short_debt, latest),
        "long_term_debt": period_value(long_debt, latest),
        "cash": period_value(cash, latest),
        "eps": eps,
        "eps_method": eps_method if eps is not None else None,
        "book_value_per_share": book_value_per_share,
        "paid_in_capital": paid_capital,
        "raw_item_count": len(rows),
    }

    required = [
        "net_income", "equity", "total_assets",
        "operating_cash_flow", "capex",
        "short_term_debt", "long_term_debt", "cash",
    ]
    result["missing_fields"] = [
        key for key in required if result[key] is None
    ]
    result["data_status"] = (
        "COMPLETE" if not result["missing_fields"] else "PARTIAL"
    )

    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--output", default="data/fundamentals.json")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--diagnose", action="store_true")
    args = parser.parse_args()

    market_path = ROOT / args.market
    output_path = ROOT / args.output

    if not market_path.exists():
        print("HATA: market.json bulunamadı")
        return 1

    market = json.loads(market_path.read_text(encoding="utf-8"))
    tickers = list(dict.fromkeys(
        str(row.get("ticker", "")).strip().upper()
        for row in market.get("records", [])
        if isinstance(row, dict) and row.get("ticker")
    ))

    if args.limit > 0:
        tickers = tickers[:args.limit]

    session = requests.Session()
    session.headers.update(HEADERS)

    output = {
        "as_of": date.today().isoformat(),
        "source": "IS_YATIRIM_PUBLIC_MALITABLO_API",
        "companies": {},
        "summary": {
            "requested": len(tickers),
            "success": 0,
            "partial": 0,
            "failed": 0,
        },
    }

    for index, ticker in enumerate(tickers, 1):
        print(f"[{index}/{len(tickers)}] {ticker}", flush=True)

        try:
            periods, group = company_periods(session, ticker)
            rows = fetch_all_rows(session, ticker, group, periods)

            if not rows:
                raise RuntimeError("Finansal tablo satırı gelmedi")

            company = extract_company(ticker, rows, periods, group)
            output["companies"][ticker] = company

            if company["data_status"] == "COMPLETE":
                output["summary"]["success"] += 1
            else:
                output["summary"]["partial"] += 1

            print(
                company["data_status"],
                "dönem:", company["period"],
                "eksik:", company["missing_fields"],
                flush=True,
            )

        except Exception as exc:
            output["companies"][ticker] = {
                "ticker": ticker,
                "data_status": "ERROR",
                "error": f"{type(exc).__name__}: {exc}",
            }
            output["summary"]["failed"] += 1
            print("HATA:", ticker, str(exc), flush=True)

        time.sleep(0.35)

        # Her 25 hissede bir ara kayıt: işlem kesilirse veri kaybolmasın.
        if index % 25 == 0:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(output, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\nTOPLAM SONUÇ")
    print(json.dumps(output["summary"], ensure_ascii=False, indent=2))
    print("Dosya:", output_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

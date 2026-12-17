#!/usr/bin/env python3
"""Is Yatirim public MaliTablo collector: verified row-code mapping + TTM."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
CARD_URL = "https://www.isyatirim.com.tr/tr-tr/analiz/hisse/Sayfalar/sirket-karti.aspx"
API_URL = "https://www.isyatirim.com.tr/_Layouts/15/IsYatirim.Website/Common/Data.aspx/MaliTablo"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://www.isyatirim.com.tr/",
}

# Row codes confirmed from raw responses for the BIST financial statement format.
CODES = {
    "cash": "1AA",
    "total_assets": "1BL",
    "short_term_debt": "2AA",
    "long_term_debt": "2BA",
    "equity": "2O",
    "paid_in_capital": "2OA",
    "net_income": "3Z",
    "operating_cash_flow": "4C",
    "capex": "4CAI",
}
FLOW_CODES = {"net_income", "operating_cash_flow", "capex"}


def to_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        s = str(value).strip().replace("\u00a0", "").replace(" ", "")
        if not s or s.lower() in {"nan", "none", "null", "-"}:
            return None
        # API values are normally plain numeric strings; tolerate decimal commas.
        if "," in s and "." not in s:
            s = s.replace(",", ".")
        return float(s)
    except (TypeError, ValueError):
        return None


def period_parts(value: str) -> tuple[int, int] | None:
    m = re.search(r"(20\d{2})\s*[/.-]\s*(\d{1,2})", str(value))
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if month not in (3, 6, 9, 12):
        return None
    return year, month


def get_periods(session: requests.Session, ticker: str):
    response = session.get(CARD_URL, params={"hisse": ticker}, timeout=30)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    period_select = soup.find("select", id="ddlMaliTabloFirst")
    group_select = soup.find("select", id="ddlMaliTabloGroup")
    if period_select is None or group_select is None:
        raise RuntimeError("Sirket kartinda mali tablo donem/grup secenegi bulunamadi")

    periods = []
    for option in period_select.find_all("option"):
        raw = option.get("value", "") or option.get_text(" ", strip=True)
        parsed = period_parts(raw)
        if parsed:
            label = f"{parsed[0]}/{parsed[1]:02d}"
            if label not in periods:
                periods.append(label)

    groups = [
        {"value": o.get("value"), "text": o.get_text(" ", strip=True)}
        for o in group_select.find_all("option")
        if o.get("value")
    ]
    selected = group_select.find("option", selected=True)
    group = selected.get("value") if selected else (groups[0]["value"] if groups else None)
    if not periods or not group:
        raise RuntimeError("Gecerli mali tablo donemi veya finansal grup bulunamadi")
    return periods, group, groups


def fetch_rows(session: requests.Session, ticker: str, group: str, periods: list[str]):
    params = {
        "companyCode": ticker,
        "exchange": "TRY",
        "financialGroup": group,
    }

    # API dört dönem parametresi zorunlu tutuyor.
    requested = list(periods[:3])
    if not requested:
        raise RuntimeError("Finansal dönem bulunamadi")

    while len(requested) < 4:
        requested.append(requested[-1])

    for i, label in enumerate(requested, 1):
        year, month = label.split("/")
        params[f"year{i}"] = int(year)
        params[f"period{i}"] = int(month)

    response = session.get(API_URL, params=params, timeout=40)
    response.raise_for_status()
    payload = response.json()
    rows = payload.get("value") if isinstance(payload, dict) else None

    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"MaliTablo satirlari bos: {str(payload)[:500]}")

    mapped = {}
    for row in rows:
        if isinstance(row, dict) and row.get("itemCode"):
            mapped[str(row["itemCode"]).strip()] = row

    return mapped, response.url



def row_value(rows: dict, code: str, index: int = 1) -> float | None:
    row = rows.get(code)
    return to_number(row.get(f"value{index}")) if row else None


def ttm_value(rows: dict, code: str, latest_month: int) -> float | None:
    """For cumulative Q1/Q2/Q3: current YTD + prior FY - prior-year same YTD."""
    current = row_value(rows, code, 1)
    if current is None:
        return None
    if latest_month == 12:
        return current
    prior_fy = row_value(rows, code, 2)
    prior_comparable = row_value(rows, code, 3)
    if prior_fy is None or prior_comparable is None:
        return None
    return current + prior_fy - prior_comparable


def collect_one(session: requests.Session, ticker: str, keep_raw: bool = False):
    periods, group, groups = get_periods(session, ticker)
    latest = periods[0]
    year, month = map(int, latest.split("/"))

    # Request latest balance sheet, prior full year, and prior-year comparable YTD.
    prior_year_end = f"{year - 1}/12"
    comparable = f"{year - 1}/{month:02d}"
    requested = [latest, prior_year_end, comparable]
    if month == 12:
        requested = [latest, f"{year - 1}/12", f"{year - 1}/12"]

    rows, source_url = fetch_rows(session, ticker, group, requested)
    latest_date = f"{year:04d}-{month:02d}-{(31 if month == 12 else 30 if month in (6, 9) else 31):02d}"

    data = {}
    # Balance-sheet values are point-in-time: latest period, first API column.
    for field in ("cash", "total_assets", "short_term_debt", "long_term_debt", "equity", "paid_in_capital"):
        data[field] = row_value(rows, CODES[field], 1)

    # Income and cash-flow values are cumulative; convert to trailing twelve months.
    for field in ("net_income", "operating_cash_flow", "capex"):
        data[field] = ttm_value(rows, CODES[field], month)

    # API reports capex as a negative cash outflow. Engine expects a positive expense.
    if data["capex"] is not None:
        data["capex"] = abs(data["capex"])

    capital = data.get("paid_in_capital")
    equity = data.get("equity")
    net_income = data.get("net_income")
    if capital is not None and capital > 0 and net_income is not None:
        data["eps"] = net_income / capital
    else:
        data["eps"] = None
    if capital is not None and capital > 0 and equity is not None:
        data["book_value_per_share"] = equity / capital
    else:
        data["book_value_per_share"] = None

    missing = [key for key in CODES if data.get(key) is None]
    result = {
        "ticker": ticker,
        **data,
        "period": latest_date,
        "period_label": latest,
        "source": "Is Yatirim MaliTablo",
        "source_url": source_url,
        "financial_group": group,
        "missing_fields": missing,
    }
    if keep_raw:
        result["raw_rows"] = {
            code: rows[code] for code in set(CODES.values()) if code in rows
        }
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--output", default="data/fundamentals.json")
    parser.add_argument("--limit", type=int, default=0, help="0 = all tickers")
    parser.add_argument("--diagnose", action="store_true")
    args = parser.parse_args()

    market_path = ROOT / args.market
    if not market_path.exists():
        print(f"HATA: market dosyasi bulunamadi: {market_path}")
        return 1
    market = json.loads(market_path.read_text(encoding="utf-8"))
    tickers = list(dict.fromkeys(
        str(item.get("ticker", "")).strip().upper()
        for item in market.get("records", [])
        if isinstance(item, dict) and item.get("ticker")
    ))
    if args.limit > 0:
        tickers = tickers[:args.limit]

    session = requests.Session()
    session.headers.update(HEADERS)
    companies = {}
    diagnostics = []
    for ticker in tickers:
        print(f"Finansal veri: {ticker}", flush=True)
        try:
            item = collect_one(session, ticker, keep_raw=args.diagnose)
            companies[ticker] = {
                key: value for key, value in item.items() if key != "ticker" and key != "raw_rows"
            }
            diagnostics.append(item)
            print(
                f"  donem={item['period_label']} eksik={item['missing_fields'] or 'yok'} "
                f"HBK={item.get('eps')}",
                flush=True,
            )
        except Exception as exc:
            diagnostics.append({"ticker": ticker, "error": f"{type(exc).__name__}: {exc}"})
            print(f"  HATA: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(0.7)

    output = {
        "as_of": date.today().isoformat(),
        "source": "Is Yatirim public MaliTablo API",
        "record_count": len(companies),
        "companies": companies,
    }
    output_path = ROOT / args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.diagnose:
        diag_path = ROOT / "data/source_diagnostics.json"
        diag_path.write_text(json.dumps({
            "as_of": date.today().isoformat(),
            "source": "IS_YATIRIM_MALITABLO_MAPPED_DIAGNOSTIC",
            "requested": len(tickers),
            "successful": len(companies),
            "results": diagnostics,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "requested": len(tickers),
        "successful": len(companies),
        "failed": len(tickers) - len(companies),
        "fundamentals_output": str(output_path),
    }, ensure_ascii=False))
    return 0 if companies else 1


if __name__ == "__main__":
    sys.exit(main())

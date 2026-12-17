
#!/usr/bin/env python3
"""Is Yatirim MaliTablo API - ham veri teshisi."""
import argparse
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
CARD_URL = "https://www.isyatirim.com.tr/tr-tr/analiz/hisse/Sayfalar/sirket-karti.aspx"
API_URL = "https://www.isyatirim.com.tr/_Layouts/15/IsYatirim.Website/Common/Data.aspx/MaliTablo"

HEADERS = {
    "User-Agent": "Mozilla/5.0 Chrome/131.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://www.isyatirim.com.tr/",
}


def get_periods(session, ticker):
    r = session.get(CARD_URL, params={"hisse": ticker}, timeout=30)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    ps = soup.find("select", id="ddlMaliTabloFirst")
    gs = soup.find("select", id="ddlMaliTabloGroup")

    if ps is None or gs is None:
        raise RuntimeError("Donem veya finansal grup secenegi bulunamadi")

    periods = []
    for op in ps.find_all("option"):
        value = op.get("value", "") or op.get_text(strip=True)
        m = re.search(r"(20\d{2})\s*[/.-]\s*(\d{1,2})", value)
        if m:
            p = f"{m.group(1)}/{int(m.group(2)):02d}"
            if p not in periods:
                periods.append(p)

    groups = [
        {"value": op.get("value"), "text": op.get_text(strip=True)}
        for op in gs.find_all("option")
    ]
    selected = gs.find("option", selected=True)
    group = selected.get("value") if selected else (
        groups[0]["value"] if groups else None
    )

    if not periods or not group:
        raise RuntimeError("Donem veya grup bilgisi bos")

    return periods, group, groups


def inspect_ticker(session, ticker):
    result = {"ticker": ticker}

    periods, group, groups = get_periods(session, ticker)
    result["periods"] = periods[:12]
    result["selected_group"] = group
    result["available_groups"] = groups

    selected_periods = periods[:4]
    params = {
        "companyCode": ticker,
        "exchange": "TRY",
        "financialGroup": group,
    }

    for i, p in enumerate(selected_periods, 1):
        year, month = p.split("/")
        params[f"year{i}"] = year
        params[f"period{i}"] = month

    response = session.get(API_URL, params=params, timeout=40)
    result["http_status"] = response.status_code
    result["content_type"] = response.headers.get("Content-Type")
    result["request_url"] = response.url
    response.raise_for_status()

    try:
        payload = response.json()
    except Exception:
        result["json_error"] = True
        result["response_start"] = response.text[:3000]
        return result

    result["payload_type"] = type(payload).__name__

    if isinstance(payload, dict):
        result["payload_keys"] = list(payload.keys())
        rows = payload.get("value")
    else:
        rows = None

    if not isinstance(rows, list):
        result["value_type"] = type(rows).__name__
        result["payload_sample"] = str(payload)[:3000]
        return result

    result["row_count"] = len(rows)
    result["rows"] = []

    for row in rows[:250]:
        if not isinstance(row, dict):
            continue
        result["rows"].append({
            "itemCode": row.get("itemCode"),
            "itemDescTr": row.get("itemDescTr"),
            "itemDescEng": row.get("itemDescEng"),
            "value1": row.get("value1"),
            "value2": row.get("value2"),
            "value3": row.get("value3"),
            "value4": row.get("value4"),
        })

    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--output", default="data/fundamentals.json")
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--diagnose", action="store_true")
    args = parser.parse_args()

    market_path = ROOT / args.market
    if not market_path.exists():
        print("HATA: market.json bulunamadi")
        return 1

    market = json.loads(market_path.read_text(encoding="utf-8"))
    tickers = list(dict.fromkeys(
        str(x.get("ticker", "")).strip().upper()
        for x in market.get("records", [])
        if isinstance(x, dict) and x.get("ticker")
    ))

    if args.limit > 0:
        tickers = tickers[:args.limit]

    session = requests.Session()
    session.headers.update(HEADERS)

    report = {
        "as_of": date.today().isoformat(),
        "source": "IS_YATIRIM_MALITABLO_RAW_DIAGNOSTIC",
        "requested": len(tickers),
        "results": [],
    }

    for ticker in tickers:
        print("Inceleniyor:", ticker, flush=True)
        try:
            item = inspect_ticker(session, ticker)
        except Exception as exc:
            item = {
                "ticker": ticker,
                "error": f"{type(exc).__name__}: {exc}",
            }

        report["results"].append(item)
        print(
            ticker,
            "satir:",
            item.get("row_count", 0),
            "hata:",
            item.get("error", item.get("json_error", "-")),
            flush=True,
        )
        time.sleep(1)

    output_path = ROOT / "data/source_diagnostics.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("Teshis dosyasi yazildi:", output_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

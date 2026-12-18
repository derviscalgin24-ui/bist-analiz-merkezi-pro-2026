
#!/usr/bin/env python3
"""Is Yatirim MaliTablo collector: safe parsing, TTM and failure preservation."""
from __future__ import annotations

import argparse
import calendar
import copy
import json
import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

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
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://www.isyatirim.com.tr/",
}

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

BALANCE_FIELDS = (
    "cash",
    "total_assets",
    "short_term_debt",
    "long_term_debt",
    "equity",
    "paid_in_capital",
)

FLOW_FIELDS = (
    "net_income",
    "operating_cash_flow",
    "capex",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def to_number(value: Any) -> float | None:
    """Türkçe ve uluslararası sayı biçimlerini güvenli şekilde okur."""
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, (int, float)):
        result = float(value)
        return result if math.isfinite(result) else None

    s = str(value).strip()
    if not s or s.lower() in {
        "nan", "none", "null", "-", "—", "n/a"
    }:
        return None

    negative = s.startswith("(") and s.endswith(")")
    s = s.replace("(", "").replace(")", "")
    s = s.replace("\u00a0", "").replace("\u202f", "")
    s = s.replace(" ", "").replace("₺", "").replace("TL", "")
    s = re.sub(r"[^0-9,.\-]", "", s)

    if not s or s in {"-", ".", ","}:
        return None

    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            # 1.234,56 -> 1234.56
            s = s.replace(".", "").replace(",", ".")
        else:
            # 1,234.56 -> 1234.56
            s = s.replace(",", "")

    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) <= 2:
            s = parts[0] + "." + parts[1]
        else:
            s = s.replace(",", "")

    elif "." in s:
        parts = s.split(".")
        if len(parts) == 2 and len(parts[1]) == 3:
            # 1.234 -> 1234
            s = s.replace(".", "")

    try:
        result = float(s)
        if negative:
            result = -abs(result)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def period_parts(value: str):
    match = re.search(
        r"(20\d{2})\s*[/.-]\s*(\d{1,2})",
        str(value),
    )
    if not match:
        return None

    year = int(match.group(1))
    month = int(match.group(2))

    if month not in (3, 6, 9, 12):
        return None

    return year, month


def period_label(year: int, month: int) -> str:
    return f"{year}/{month:02d}"


def get_periods(session: requests.Session, ticker: str):
    response = session.get(
        CARD_URL,
        params={"hisse": ticker},
        timeout=30,
    )
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    period_select = soup.find("select", id="ddlMaliTabloFirst")
    group_select = soup.find("select", id="ddlMaliTabloGroup")

    if period_select is None or group_select is None:
        raise RuntimeError(
            "Sirket kartinda mali tablo donem/grup secenegi bulunamadi"
        )

    found = set()

    for option in period_select.find_all("option"):
        raw = (
            option.get("value", "")
            or option.get_text(" ", strip=True)
        )
        parsed = period_parts(raw)
        if parsed:
            found.add(parsed)

    # En yeni mali dönem önce gelecek şekilde sırala.
    sorted_periods = sorted(found, reverse=True)
    periods = [
        period_label(year, month)
        for year, month in sorted_periods
    ]

    groups = [
        {
            "value": option.get("value"),
            "text": option.get_text(" ", strip=True),
        }
        for option in group_select.find_all("option")
        if option.get("value")
    ]

    selected = group_select.find("option", selected=True)
    group = (
        selected.get("value")
        if selected
        else groups[0]["value"] if groups else None
    )

    if not periods or not group:
        raise RuntimeError(
            "Gecerli mali tablo donemi veya finansal grup bulunamadi"
        )

    return periods, group, groups


def fetch_rows(
    session: requests.Session,
    ticker: str,
    group: str,
    periods: list[str],
):
    if not periods:
        raise RuntimeError("Finansal donem bulunamadi")

    requested = list(periods[:3])

    while len(requested) < 4:
        requested.append(requested[-1])

    params = {
        "companyCode": ticker,
        "exchange": "TRY",
        "financialGroup": group,
    }

    for index, label in enumerate(requested, 1):
        year, month = map(int, label.split("/"))
        params[f"year{index}"] = year
        params[f"period{index}"] = month

    response = session.get(
        API_URL,
        params=params,
        timeout=40,
    )
    response.raise_for_status()

    payload = response.json()
    rows = payload.get("value") if isinstance(payload, dict) else None

    if not isinstance(rows, list) or not rows:
        raise RuntimeError(
            f"MaliTablo satirlari bos: {str(payload)[:300]}"
        )

    mapped = {}

    for row in rows:
        if isinstance(row, dict) and row.get("itemCode"):
            mapped[str(row["itemCode"]).strip()] = row

    if not mapped:
        raise RuntimeError("MaliTablo satir kodlari okunamadi")

    return mapped, response.url


def row_value(rows: dict, code: str, index: int = 1):
    row = rows.get(code)
    if not row:
        return None

    return to_number(row.get(f"value{index}"))


def ttm_value(rows: dict, code: str, latest_month: int):
    """
    Ara dönemlerde TTM = cari dönem + önceki yıl toplamı
    - önceki yılın aynı dönem birikimli tutarı.
    """
    current = row_value(rows, code, 1)

    if current is None:
        return None

    if latest_month == 12:
        return current

    prior_fy = row_value(rows, code, 2)
    prior_comparable = row_value(rows, code, 3)

    if prior_fy is None or prior_comparable is None:
        return None

    result = current + prior_fy - prior_comparable

    if not math.isfinite(result):
        return None

    return result


def collect_one(
    session: requests.Session,
    ticker: str,
    keep_raw: bool = False,
):
    periods, group, _ = get_periods(session, ticker)

    latest = periods[0]
    year, month = map(int, latest.split("/"))

    prior_year_end = period_label(year - 1, 12)
    comparable = period_label(year - 1, month)

    if month == 12:
        requested = [latest, prior_year_end, prior_year_end]
    else:
        requested = [latest, prior_year_end, comparable]

    rows, source_url = fetch_rows(
        session,
        ticker,
        group,
        requested,
    )

    latest_date = date(
        year,
        month,
        calendar.monthrange(year, month)[1],
    ).isoformat()

    data = {}

    for field in BALANCE_FIELDS:
        data[field] = row_value(rows, CODES[field], 1)

    for field in FLOW_FIELDS:
        data[field] = ttm_value(
            rows,
            CODES[field],
            month,
        )

    if data["capex"] is not None:
        data["capex"] = abs(data["capex"])

    capital = data.get("paid_in_capital")
    equity = data.get("equity")
    net_income = data.get("net_income")

    # Yaklaşık HBK: gerçek ağırlıklı ortalama pay adedi değildir.
    if capital is not None and capital > 0 and net_income is not None:
        data["eps"] = net_income / capital
    else:
        data["eps"] = None

    if capital is not None and capital > 0 and equity is not None:
        data["book_value_per_share"] = equity / capital
    else:
        data["book_value_per_share"] = None

    missing = [
        key for key in CODES
        if data.get(key) is None
    ]

    result = {
        "ticker": ticker,
        **data,
        "period": latest_date,
        "period_label": latest,
        "source": "Is Yatirim MaliTablo",
        "source_url": source_url,
        "financial_group": group,
        "missing_fields": missing,
        "data_status": (
            "UPDATED_WITH_MISSING_FIELDS"
            if missing
            else "UPDATED"
        ),
        "collected_at": utc_now(),
    }

    if keep_raw:
        result["raw_rows"] = {
            code: rows[code]
            for code in set(CODES.values())
            if code in rows
        }

    return result


def worker(ticker: str, diagnose: bool):
    session = requests.Session()
    session.headers.update(HEADERS)

    try:
        last_error = None

        for attempt in range(2):
            try:
                item = collect_one(
                    session,
                    ticker,
                    keep_raw=diagnose,
                )
                return ticker, item, None

            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"

                if attempt == 0:
                    time.sleep(1)

        return ticker, None, last_error

    finally:
        session.close()


def load_previous_companies(output_path: Path) -> dict:
    """Önceki geçerli şirket kayıtlarını yükler."""
    if not output_path.exists():
        return {}

    try:
        previous = json.loads(
            output_path.read_text(encoding="utf-8")
        )
        companies = previous.get("companies", {})

        if isinstance(companies, dict):
            return companies

    except Exception as exc:
        print(
            f"UYARI: Onceki fundamentals dosyasi okunamadi: {exc}",
            flush=True,
        )

    return {}


def atomic_write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)

    temporary = path.with_suffix(path.suffix + ".tmp")

    temporary.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--market",
        default="data/market.json",
    )
    parser.add_argument(
        "--output",
        default="data/fundamentals.json",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
    )

    args = parser.parse_args()

    market_path = ROOT / args.market
    output_path = ROOT / args.output

    if not market_path.exists():
        print(
            f"HATA: market dosyasi bulunamadi: {market_path}"
        )
        return 1

    try:
        market = json.loads(
            market_path.read_text(encoding="utf-8")
        )
    except Exception as exc:
        print(f"HATA: market.json okunamadi: {exc}")
        return 1

    tickers = list(dict.fromkeys(
        str(item.get("ticker", "")).strip().upper()
        for item in market.get("records", [])
        if isinstance(item, dict) and item.get("ticker")
    ))

    tickers = [
        ticker for ticker in tickers
        if re.fullmatch(r"[A-Z0-9]{3,8}", ticker)
    ]

    if args.limit > 0:
        tickers = tickers[:args.limit]

    if not tickers:
        print("HATA: Islenecek hisse bulunamadi.")
        return 1

    previous_companies = load_previous_companies(output_path)
    companies = {}
    diagnostics = []

    workers = min(6, len(tickers))

    print(
        f"Finansal veri toplama basladi: "
        f"{len(tickers)} hisse, {workers} paralel islem",
        flush=True,
    )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(worker, ticker, args.diagnose): ticker
            for ticker in tickers
        }

        completed = 0
        updated_count = 0
        failed_count = 0
        preserved_count = 0

        for future in as_completed(futures):
            ticker = futures[future]
            completed += 1

            try:
                _, item, error = future.result()
            except Exception as exc:
                item = None
                error = f"{type(exc).__name__}: {exc}"

            if item is not None:
                clean_item = {
                    key: value
                    for key, value in item.items()
                    if key not in ("ticker", "raw_rows")
                }

                companies[ticker] = clean_item
                updated_count += 1

                if args.diagnose:
                    diagnostics.append(item)

                print(
                    f"[{completed}/{len(tickers)}] {ticker}: "
                    f"donem={item['period_label']} "
                    f"durum={item['data_status']} "
                    f"eksik={item['missing_fields'] or 'yok'}",
                    flush=True,
                )

            else:
                failed_count += 1
                old = previous_companies.get(ticker)

                if isinstance(old, dict) and old:
                    preserved = copy.deepcopy(old)
                    preserved["data_status"] = "STALE_PRESERVED"
                    preserved["preserved_at"] = utc_now()
                    preserved["last_attempt_error"] = error
                    companies[ticker] = preserved
                    preserved_count += 1

                    print(
                        f"[{completed}/{len(tickers)}] {ticker}: "
                        f"ESKI VERI KORUNDU - {error}",
                        flush=True,
                    )
                else:
                    print(
                        f"[{completed}/{len(tickers)}] "
                        f"{ticker}: VERI YOK - {error}",
                        flush=True,
                    )

                if args.diagnose:
                    diagnostics.append({
                        "ticker": ticker,
                        "error": error,
                        "previous_data_preserved": bool(old),
                    })

    # Sınırlı test çalışmasında dokunulmayan eski kayıtları koru.
    if args.limit > 0:
        for ticker, old in previous_companies.items():
            if ticker not in companies and isinstance(old, dict):
                companies[ticker] = old

    if not companies:
        print(
            "HATA: Yeni veya korunabilen hicbir finansal kayit yok. "
            "Mevcut dosya degistirilmedi."
        )
        return 1

    output = {
        "as_of": date.today().isoformat(),
        "collected_at": utc_now(),
        "source": "Is Yatirim public MaliTablo API",
        "record_count": len(companies),
        "updated_count": updated_count,
        "failed_count": failed_count,
        "preserved_count": preserved_count,
        "companies": companies,
    }

    atomic_write_json(output_path, output)

    if args.diagnose:
        diag_path = ROOT / "data/source_diagnostics.json"

        atomic_write_json(
            diag_path,
            {
                "as_of": date.today().isoformat(),
                "collected_at": utc_now(),
                "source": "IS_YATIRIM_MALITABLO_MAPPED_DIAGNOSTIC",
                "requested": len(tickers),
                "successful": updated_count,
                "failed": failed_count,
                "preserved": preserved_count,
                "results": diagnostics,
            },
        )

    print(
        json.dumps(
            {
                "requested": len(tickers),
                "updated": updated_count,
                "failed": failed_count,
                "preserved": preserved_count,
                "total_records": len(companies),
                "fundamentals_output": str(output_path),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )

    return 0 if updated_count or preserved_count else 1


if __name__ == "__main__":
    sys.exit(main())

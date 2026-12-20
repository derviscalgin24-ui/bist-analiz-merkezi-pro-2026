
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIST PRO - İş Yatırım MaliTablo finansal veri toplayıcı."""

import argparse
import concurrent.futures
import json
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_MARKET = BASE_DIR / "data" / "market.json"
DEFAULT_OUTPUT = BASE_DIR / "data" / "fundamentals.json"

CARD_URL = (
    "https://www.isyatirim.com.tr/tr-tr/analiz/hisse/"
    "Sayfalar/sirket-karti.aspx"
)
API_URL = (
    "https://www.isyatirim.com.tr/_layouts/15/"
    "IsYatirim.Website/Common/Data.aspx/MaliTablo"
)

SOURCE = "Is Yatirim Mali Tablo API"
THREAD_LOCAL = threading.local()

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 25
DEFAULT_WORKERS = 4
DEFAULT_CHECKPOINT = 10

# Yalnızca eski sayfa sürümlerindeki sayısal değerler dönüştürülür.
# XI_29K, UFRS_A, UFRS_B gibi metinsel kodlara dokunulmaz.
LEGACY_GROUP_MAP = {
    "1": "XI_29",
    "2": "UFRS",
    "3": "UFRS_K",
}


def now_text():
    return datetime.now(timezone.utc).isoformat()


def clean_number(value):
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None

    s = str(value).strip()
    s = s.replace("₺", "").replace("TL", "")
    s = s.replace("%", "").replace(" ", "")

    if not s or s.lower() in {
        "-", "—", "none", "null", "nan", "n/a"
    }:
        return None

    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")

    try:
        number = float(s)
    except (ValueError, TypeError):
        return None

    return number if math.isfinite(number) else None


def get_session():
    session = getattr(THREAD_LOCAL, "session", None)

    if session is None:
        session = requests.Session()

        adapter = HTTPAdapter(
            pool_connections=8,
            pool_maxsize=8,
            max_retries=0,
        )
        session.mount("https://", adapter)

        session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/131 Safari/537.36"
            ),
            "Accept": "application/json, text/html, */*",
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
            "Referer": "https://www.isyatirim.com.tr/",
        })

        THREAD_LOCAL.session = session

    return session


def request_get(url, params=None):
    last_error = None

    for attempt in range(3):
        try:
            response = get_session().get(
                url,
                params=params,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            )

            if response.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(
                    f"HTTP {response.status_code}"
                )

            response.raise_for_status()
            return response

        except Exception as exc:
            last_error = exc

            if attempt < 2:
                time.sleep(attempt + 1)

    raise RuntimeError(f"HTTP isteği başarısız: {last_error}")


def read_json(path, default):
    try:
        with Path(path).open("r", encoding="utf-8") as file:
            return json.load(file)

    except FileNotFoundError:
        return default

    except Exception as exc:
        raise RuntimeError(
            f"JSON okunamadı ({path}): {exc}"
        )


def atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    temp = path.with_suffix(path.suffix + ".tmp")

    with temp.open("w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )

    os.replace(temp, path)


def load_tickers(path, limit=0):
    market = read_json(path, {})

    records = (
        market.get("records", [])
        if isinstance(market, dict)
        else []
    )

    if not isinstance(records, list):
        raise RuntimeError(
            "market.json içindeki records alanı liste değil."
        )

    tickers = []

    for record in records:
        if not isinstance(record, dict):
            continue

        ticker = str(
            record.get("ticker") or ""
        ).strip().upper().replace(".IS", "")

        if ticker and ticker not in tickers:
            tickers.append(ticker)

    if limit and limit > 0:
        return tickers[:limit]

    return tickers


def get_periods_and_groups(ticker):
    response = request_get(
        CARD_URL,
        {"hisse": ticker},
    )

    soup = BeautifulSoup(response.text, "html.parser")

    period_select = soup.find(
        "select",
        id="ddlMaliTabloFirst",
    )

    group_select = soup.find(
        "select",
        id="ddlMaliTabloGroup",
    )

    if period_select is None:
        raise RuntimeError(
            f"{ticker}: dönem listesi bulunamadı."
        )

    if group_select is None:
        raise RuntimeError(
            f"{ticker}: finansal grup listesi bulunamadı."
        )

    # Dönemleri al.
    periods = []

    for option in period_select.find_all("option"):
        raw = (
            option.get("value")
            or option.get_text(" ", strip=True)
            or ""
        ).strip()

        match = re.search(
            r"(20\d{2})\s*/\s*(\d{1,2})",
            raw,
        )

        if not match:
            match = re.search(
                r"(20\d{2})\s*/\s*(\d{1,2})",
                option.get_text(" ", strip=True),
            )

        if match:
            pair = (
                match.group(1),
                match.group(2),
            )

            if pair not in periods:
                periods.append(pair)

    if len(periods) < 4:
        raise RuntimeError(
            f"{ticker}: en az 4 dönem gerekli. "
            f"Bulunan dönemler: {periods}"
        )

    # Sayfadaki tüm gerçek grup seçeneklerini al.
    groups = []

    for option in group_select.find_all("option"):
        raw = str(
            option.get("value") or ""
        ).strip()

        label = option.get_text(" ", strip=True)

        if not raw:
            continue

        if raw.lower() in {
            "select",
            "seciniz",
            "seçiniz",
        }:
            continue

        # Sayısal eski kodları dönüştür.
        # Metinsel kodları aynen koru.
        group_value = LEGACY_GROUP_MAP.get(
            raw,
            raw,
        )

        if not any(
            item["value"] == group_value
            for item in groups
        ):
            groups.append({
                "value": group_value,
                "label": label,
                "selected": option.has_attr("selected"),
            })

    if not groups:
        raise RuntimeError(
            f"{ticker}: kullanılabilir finansal grup yok."
        )

    # Önce seçili grup, sonra diğer gruplar.
    groups.sort(
        key=lambda item: not item["selected"]
    )

    return periods[:4], groups


def fetch_rows(ticker, periods, group):
    params = {
        "companyCode": ticker,
        "exchange": "TRY",
        "financialGroup": group,
    }

    for index, (year, period) in enumerate(
        periods,
        start=1,
    ):
        params[f"year{index}"] = year
        params[f"period{index}"] = period

    response = request_get(
        API_URL,
        params,
    )

    try:
        payload = response.json()

    except Exception as exc:
        raise RuntimeError(
            f"{ticker}: API JSON yanıtı okunamadı: {exc}"
        )

    rows = (
        payload.get("value")
        if isinstance(payload, dict)
        else None
    )

    if not isinstance(rows, list) or not rows:
        detail = None

        if isinstance(payload, dict):
            detail = (
                payload.get("message")
                or payload.get("Message")
                or payload.get("error")
            )

        raise RuntimeError(
            f"{ticker}: {group} grubu boş veri döndürdü. "
            f"{detail}"
        )

    if not isinstance(rows[0], dict):
        raise RuntimeError(
            f"{ticker}: API satır yapısı geçersiz."
        )

    if not any(
        key in rows[0]
        for key in (
            "itemDescTr",
            "itemDescEng",
            "itemCode",
        )
    ):
        raise RuntimeError(
            f"{ticker}: API satır alanları beklenenden farklı."
        )

    return rows


def normalize_name(value):
    value = str(value or "").lower()

    table = str.maketrans({
        "ı": "i",
        "ş": "s",
        "ğ": "g",
        "ü": "u",
        "ö": "o",
        "ç": "c",
    })

    return re.sub(
        r"[^a-z0-9]",
        "",
        value.translate(table),
    )


FIELD_ALIASES = {
    "cash": [
        "nakit ve nakit benzerleri",
        "nakit ve nakit eşdeğerleri",
        "cash and cash equivalents",
    ],

    "total_assets": [
        "toplam varlıklar",
        "toplam aktifler",
        "total assets",
    ],

    "short_term_debt": [
        "kısa vadeli finansal borçlar",
        "kısa vadeli borçlanmalar",
        "short term borrowings",
        "current financial liabilities",
    ],

    "long_term_debt": [
        "uzun vadeli finansal borçlar",
        "uzun vadeli borçlanmalar",
        "long term borrowings",
        "non current financial liabilities",
    ],

    "equity": [
        "özkaynaklar",
        "toplam özkaynaklar",
        "total shareholders equity",
        "total equity",
    ],

    "paid_in_capital": [
        "ödenmiş sermaye",
        "sermaye",
        "paid in capital",
    ],

    "net_income": [
        "dönem net karı",
        "dönem net kârı",
        "net dönem karı",
        "net dönem kârı",
        "net income",
    ],

    "operating_cash_flow": [
        "işletme faaliyetlerinden nakit akışları",
        "işletme faaliyetlerinin nakit akışı",
        "cash flows from operating activities",
    ],

    "capex": [
        "maddi duran varlık alımları",
        "maddi duran varlık ve maddi olmayan duran varlık alımları",
        "maddi duran varlık edinimi",
        "purchase of property plant and equipment",
    ],
}


def row_values(row):
    # API'nin dönem alanları sabit isimlidir.
    values = []

    for key in (
        "value1",
        "value2",
        "value3",
        "value4",
    ):
        number = clean_number(row.get(key))

        if number is not None:
            values.append(number)

    return values


def find_metric(rows, field):
    aliases = [
        normalize_name(value)
        for value in FIELD_ALIASES[field]
    ]

    matches = []

    for row in rows:
        if not isinstance(row, dict):
            continue

        names = [
            normalize_name(row.get("itemDescTr")),
            normalize_name(row.get("itemDescEng")),
        ]

        matched = any(
            name
            and any(
                alias == name or alias in name
                for alias in aliases
            )
            for name in names
        )

        if not matched:
            continue

        values = row_values(row)

        if not values:
            continue

        best_name = max(
            (name for name in names if name),
            key=len,
            default="",
        )

        matches.append((
            len(best_name),
            values[0],
        ))

    if not matches:
        return None

    matches.sort(
        key=lambda item: item[0],
        reverse=True,
    )

    return matches[0][1]


def build_record(ticker, periods, group, rows):
    result = {
        field: find_metric(rows, field)
        for field in FIELD_ALIASES
    }

    # Bu HBK değildir; yaklaşık değer olduğu açıkça işaretlenir.
    net_income = result.get("net_income")
    capital = result.get("paid_in_capital")

    result["eps"] = (
        net_income / capital
        if (
            net_income is not None
            and capital is not None
            and capital > 0
        )
        else None
    )

    result["eps_is_approximate"] = True

    equity = result.get("equity")

    result["book_value_per_share"] = (
        equity / capital
        if (
            equity is not None
            and capital is not None
            and capital > 0
        )
        else None
    )

    result["period"] = (
        f"{periods[0][0]}/{periods[0][1]}"
    )

    result["period_label"] = result["period"]
    result["financial_group"] = group
    result["source"] = SOURCE
    result["source_url"] = API_URL
    result["collected_at"] = now_text()
    result["data_status"] = "OK"

    result["missing_fields"] = [
        key
        for key in FIELD_ALIASES
        if result.get(key) is None
    ]

    result["api_row_count"] = len(rows)

    core_fields = (
        "cash",
        "total_assets",
        "equity",
        "net_income",
        "operating_cash_flow",
        "paid_in_capital",
    )

    if all(
        result.get(key) is None
        for key in core_fields
    ):
        raise RuntimeError(
            f"{ticker}: temel finansal kalemler eşleşmedi."
        )

    return result


def collect_one(ticker):
    periods, groups = get_periods_and_groups(ticker)

    errors = []

    # İlk grup çalışmazsa sayfadaki diğer gerçek grupları dene.
    for group_info in groups:
        group = group_info["value"]

        try:
            rows = fetch_rows(
                ticker,
                periods,
                group,
            )

            record = build_record(
                ticker,
                periods,
                group,
                rows,
            )

            record["financial_group_label"] = (
                group_info["label"]
            )

            record["financial_group_options"] = [
                {
                    "value": item["value"],
                    "label": item["label"],
                }
                for item in groups
            ]

            return record

        except Exception as exc:
            errors.append(
                f"{group}: {exc}"
            )

    raise RuntimeError(
        f"{ticker}: hiçbir finansal grup kullanılabilir "
        f"veri vermedi. {' || '.join(errors)}"
    )


def preserve_previous(ticker, previous, error):
    old = previous.get(ticker)

    if not isinstance(old, dict):
        return None

    preserved = dict(old)

    preserved["data_status"] = "STALE_PRESERVED"
    preserved["preserved_at"] = now_text()
    preserved["last_attempt_error"] = str(error)[:500]

    return preserved


def make_output(
    companies,
    updated,
    failed,
    preserved,
    complete,
):
    stamp = now_text()

    return {
        "as_of": stamp,
        "collected_at": stamp,
        "source": SOURCE,
        "record_count": len(companies),
        "updated_count": updated,
        "failed_count": failed,
        "preserved_count": preserved,
        "collection_complete": bool(complete),
        "companies": companies,
    }


def main():
    parser = argparse.ArgumentParser(
        description="İş Yatırım BIST finansal veri toplayıcı"
    )

    parser.add_argument(
        "--market",
        default=str(DEFAULT_MARKET),
    )

    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=0,
    )

    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
    )

    parser.add_argument(
        "--checkpoint-every",
        type=int,
        default=DEFAULT_CHECKPOINT,
    )

    args = parser.parse_args()

    tickers = load_tickers(
        args.market,
        args.limit,
    )

    if not tickers:
        raise RuntimeError(
            "market.json içinde hisse bulunamadı."
        )

    old_data = read_json(
        args.output,
        {},
    )

    previous = (
        old_data.get("companies", {})
        if isinstance(old_data, dict)
        else {}
    )

    if not isinstance(previous, dict):
        previous = {}

    companies = dict(previous)

    updated = 0
    failed = 0
    preserved = 0
    completed = 0

    workers = max(
        1,
        min(args.workers, 8),
    )

    checkpoint_every = max(
        1,
        args.checkpoint_every,
    )

    print(
        f"İş Yatırım MaliTablo | "
        f"Hisse: {len(tickers)} | İşçi: {workers}",
        flush=True,
    )

    atomic_write_json(
        args.output,
        make_output(
            companies,
            0,
            0,
            0,
            False,
        ),
    )

    def checkpoint(complete=False):
        atomic_write_json(
            args.output,
            make_output(
                companies,
                updated,
                failed,
                preserved,
                complete,
            ),
        )

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=workers
    ) as pool:

        futures = {
            pool.submit(collect_one, ticker): ticker
            for ticker in tickers
        }

        for future in concurrent.futures.as_completed(futures):
            ticker = futures[future]
            completed += 1

            try:
                record = future.result()

                companies[ticker] = record
                updated += 1

                print(
                    f"[{completed}/{len(tickers)}] "
                    f"{ticker}: OK | "
                    f"Eksik alan: "
                    f"{len(record['missing_fields'])} | "
                    f"Dönem: {record['period']} | "
                    f"Grup: {record['financial_group']}",
                    flush=True,
                )

            except Exception as exc:
                failed += 1

                old = preserve_previous(
                    ticker,
                    previous,
                    exc,
                )

                if old is not None:
                    companies[ticker] = old
                    preserved += 1

                print(
                    f"[{completed}/{len(tickers)}] "
                    f"{ticker}: HATA | {exc}",
                    flush=True,
                )

            if completed % checkpoint_every == 0:
                checkpoint(False)

                print(
                    f"Kontrol noktası kaydedildi: "
                    f"{completed}/{len(tickers)}",
                    flush=True,
                )

    complete = (
        completed == len(tickers)
        and failed == 0
    )

    checkpoint(complete)

    print("-" * 60)

    print(
        f"Deneme: {completed}/{len(tickers)} | "
        f"Güncellenen: {updated} | "
        f"Hata: {failed} | "
        f"Eski kayıt korunan: {preserved}",
        flush=True,
    )

    print(
        f"Koleksiyon tam başarılı: {complete}",
        flush=True,
    )

    if updated == 0:
        raise SystemExit(
            "HATA: Hiçbir hisse güncellenmedi."
        )

    if failed > 0:
        raise SystemExit(
            f"HATA: {failed} hissede veri alınamadı. "
            "Koleksiyon tam başarılı değil."
        )


if __name__ == "__main__":
    main()

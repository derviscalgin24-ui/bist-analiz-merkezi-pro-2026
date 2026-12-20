
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
BIST PRO - FINANCIAL DATA COLLECTOR

- İş Yatırım mali tablo kaynağı
- Kısa bağlantı ve okuma zaman aşımı
- Kontrollü paralel indirme
- Her 10 hissede bir kayıt
- Önceki geçerli veriyi koruma
- Eksik veriyi sıfır kabul etmeme
- Atomik JSON yazımı

UYARI:
EPS, net kâr / ödenmiş sermaye ile yaklaşık hesaplanır.
Bu değer ağırlıklı ortalama hisse adedine dayalı doğrulanmış HBK değildir.
"""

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
    "https://www.isyatirim.com.tr/"
    "tr-tr/analiz/hisse/Sayfalar/sirket-karti.aspx"
)

API_URL = (
    "https://www.isyatirim.com.tr/"
    "tr-tr/analysis/Sonuc.aspx"
)

SOURCE = "Is Yatirim Mali Tablo"

CONNECT_TIMEOUT = 8
READ_TIMEOUT = 18

DEFAULT_WORKERS = 8
DEFAULT_CHECKPOINT = 10

THREAD_LOCAL = threading.local()


# ---------------------------------------------------------
# GENEL YARDIMCILAR
# ---------------------------------------------------------

def now_text():
    return datetime.now(timezone.utc).isoformat()


def clean_number(value):
    if value is None:
        return None

    if isinstance(value, bool):
        return None

    try:
        if isinstance(value, (int, float)):
            result = float(value)
        else:
            text_value = str(value).strip()

            if not text_value:
                return None

            text_value = (
                text_value
                .replace("₺", "")
                .replace("%", "")
                .replace(" ", "")
            )

            if "," in text_value and "." in text_value:
                if text_value.rfind(",") > text_value.rfind("."):
                    text_value = (
                        text_value.replace(".", "")
                        .replace(",", ".")
                    )
                else:
                    text_value = text_value.replace(",", "")
            elif "," in text_value:
                text_value = text_value.replace(",", ".")

            result = float(text_value)

        if not math.isfinite(result):
            return None

        return result

    except (ValueError, TypeError, OverflowError):
        return None


def safe_float(value):
    result = clean_number(value)
    return result if result is not None else None


def get_session():
    session = getattr(THREAD_LOCAL, "session", None)

    if session is None:
        session = requests.Session()

        adapter = HTTPAdapter(
            pool_connections=16,
            pool_maxsize=16,
            max_retries=0
        )

        session.mount("https://", adapter)
        session.mount("http://", adapter)

        session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/120 Safari/537.36"
            ),
            "Accept": (
                "text/html,application/xhtml+xml,"
                "application/xml;q=0.9,*/*;q=0.8"
            ),
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
        })

        THREAD_LOCAL.session = session

    return session


def request_get(url, params=None):
    session = get_session()

    last_error = None

    for attempt in range(2):
        try:
            response = session.get(
                url,
                params=params,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)
            )

            if response.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(
                    f"Geçici HTTP hatası: {response.status_code}"
                )

            response.raise_for_status()
            return response

        except Exception as exc:
            last_error = exc

            if attempt == 0:
                time.sleep(0.5)

    raise RuntimeError(str(last_error))


# ---------------------------------------------------------
# JSON OKUMA VE GÜVENLİ KAYIT
# ---------------------------------------------------------

def read_json(path, default):
    try:
        if not path.exists():
            return default

        with path.open("r", encoding="utf-8") as file:
            return json.load(file)

    except Exception as exc:
        print(f"JSON okuma hatası: {path}: {exc}")
        return default


def atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)

    temp_path = path.with_suffix(path.suffix + ".tmp")

    with temp_path.open("w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False
        )

    os.replace(temp_path, path)


def make_output(companies, updated, failed, preserved, complete):
    return {
        "as_of": now_text(),
        "collected_at": now_text(),
        "source": SOURCE,
        "record_count": len(companies),
        "updated_count": updated,
        "failed_count": failed,
        "preserved_count": preserved,
        "collection_complete": bool(complete),
        "companies": companies,
    }


# ---------------------------------------------------------
# HİSSE LİSTESİ
# ---------------------------------------------------------

def load_tickers(market_path, limit=0):
    market = read_json(market_path, {})

    records = market.get("records", [])

    if not isinstance(records, list):
        raise RuntimeError(
            "market.json içinde records listesi bulunamadı."
        )

    tickers = []

    for item in records:
        if not isinstance(item, dict):
            continue

        ticker = item.get("ticker")

        if not ticker:
            continue

        ticker = str(ticker).strip().upper()

        if ticker and ticker not in tickers:
            tickers.append(ticker)

    if limit and limit > 0:
        tickers = tickers[:limit]

    return tickers


# ---------------------------------------------------------
# DÖNEM BİLGİLERİ
# ---------------------------------------------------------

def get_periods(ticker):
    response = request_get(
        CARD_URL,
        params={"hisse": ticker}
    )

    soup = BeautifulSoup(response.text, "html.parser")

    first_select = soup.find(
        "select",
        {"id": "ddlMaliTabloFirst"}
    )

    group_select = soup.find(
        "select",
        {"id": "ddlMaliTabloGroup"}
    )

    periods = []

    if first_select:
        for option in first_select.find_all("option"):
            value = option.get("value")

            if value:
                periods.append(str(value).strip())

    group = "1"

    if group_select:
        selected = group_select.find("option", selected=True)

        if selected and selected.get("value"):
            group = str(selected.get("value")).strip()

        elif group_select.find("option"):
            group = str(
                group_select.find("option").get("value", "1")
            ).strip()

    periods = list(dict.fromkeys(periods))

    if not periods:
        raise RuntimeError(
            f"{ticker}: Mali tablo dönemi bulunamadı."
        )

    return periods[:4], group


# ---------------------------------------------------------
# MALİ TABLO VERİLERİ
# ---------------------------------------------------------

def parse_api_rows(data):
    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for key in (
            "value",
            "data",
            "Data",
            "result",
            "Result",
            "items"
        ):
            value = data.get(key)

            if isinstance(value, list):
                return value

    return []


def fetch_rows(ticker, group, periods):
    params = {
        "hisse": ticker,
        "Group": group,
        "financialGroup": group,
        "year1": periods[0] if len(periods) > 0 else "",
        "year2": periods[1] if len(periods) > 1 else "",
        "year3": periods[2] if len(periods) > 2 else "",
        "year4": periods[3] if len(periods) > 3 else "",
        "exchange": "TRY",
    }

    response = request_get(API_URL, params=params)

    try:
        data = response.json()
    except Exception:
        raise RuntimeError(
            f"{ticker}: Mali tablo yanıtı JSON değil."
        )

    rows = parse_api_rows(data)

    if not rows:
        raise RuntimeError(
            f"{ticker}: Mali tablo verisi boş."
        )

    return rows


# ---------------------------------------------------------
# MALİ TABLO SATIRLARINI OKUMA
# ---------------------------------------------------------

def normalize_name(value):
    value = str(value or "").lower()

    replacements = {
        "ı": "i",
        "ş": "s",
        "ğ": "g",
        "ü": "u",
        "ö": "o",
        "ç": "c",
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    return re.sub(r"[^a-z0-9]", "", value)


FIELD_ALIASES = {
    "cash": [
        "nakitvenakiteşdeğerleri",
        "nakitvenakiteşdeğerleri",
        "cashandcashequivalents",
    ],
    "total_assets": [
        "toplamvarlıklar",
        "toplamaktifler",
        "totalassets",
    ],
    "short_term_debt": [
        "kısavadeliyükümlülükler",
        "kısavadeliborçlar",
        "shorttermliabilities",
    ],
    "long_term_debt": [
        "uzunvadeliyükümlülükler",
        "uzunvadeliborçlar",
        "longtermliabilities",
    ],
    "equity": [
        "özkaynaklar",
        "toplamözkaynaklar",
        "totalshareholders'equity",
        "totalequity",
    ],
    "paid_in_capital": [
        "ödenmişsermaye",
        "sermaye",
        "paidincapital",
    ],
    "net_income": [
        "dönemnetkarı",
        "dönemnetkârı",
        "netdönemkarı",
        "netdönemkârı",
        "netincome",
    ],
    "operating_cash_flow": [
        "işletmefaaliyetlerindennakitakışları",
        "işletmefaaliyetlerininnakitakışı",
        "cashflowsfromoperatingactivities",
    ],
    "capex": [
        "maddi duran varlık alımları",
        "maddiduranvarlıkalımları",
        "maddi duran varlık ve maddi olmayan duran varlık alımları",
        "purchaseofpropertyplantandequipment",
    ],
}


def row_name(row):
    if not isinstance(row, dict):
        return ""

    for key in (
        "itemDescTr",
        "itemDescEng",
        "description",
        "name",
        "item",
        "title",
    ):
        if row.get(key):
            return normalize_name(row[key])

    return ""


def row_values(row):
    if not isinstance(row, dict):
        return []

    values = []

    for key, value in row.items():
        normalized = normalize_name(key)

        if (
            normalized.startswith("value")
            or normalized.startswith("period")
            or normalized.startswith("year")
            or normalized in ("current", "currentperiod")
        ):
            number = clean_number(value)

            if number is not None:
                values.append(number)

    return values


def find_metric(rows, field):
    aliases = [
        normalize_name(alias)
        for alias in FIELD_ALIASES.get(field, [])
    ]

    for row in rows:
        name = row_name(row)

        if not name:
            continue

        matched = any(
            alias and alias in name
            for alias in aliases
        )

        if not matched:
            continue

        values = row_values(row)

        if values:
            return values[0]

    return None


# ---------------------------------------------------------
# HİSSE FİNANSAL KAYDI
# ---------------------------------------------------------

def collect_one(ticker):
    periods, group = get_periods(ticker)

    rows = fetch_rows(
        ticker,
        group,
        periods
    )

    result = {}

    for field in FIELD_ALIASES:
        result[field] = find_metric(rows, field)

    net_income = result.get("net_income")
    paid_in_capital = result.get("paid_in_capital")
    equity = result.get("equity")

    # Yaklaşık HBK. Ağırlıklı ortalama hisse sayısı değildir.
    if (
        net_income is not None
        and paid_in_capital is not None
        and paid_in_capital > 0
    ):
        result["eps"] = net_income / paid_in_capital
        result["eps_is_approximate"] = True
    else:
        result["eps"] = None
        result["eps_is_approximate"] = True

    if equity is not None and paid_in_capital:
        if paid_in_capital > 0:
            result["book_value_per_share"] = (
                equity / paid_in_capital
            )
        else:
            result["book_value_per_share"] = None
    else:
        result["book_value_per_share"] = None

    result["period"] = periods[0]
    result["period_label"] = periods[0]
    result["financial_group"] = group

    result["source"] = SOURCE
    result["source_url"] = CARD_URL

    result["collected_at"] = now_text()
    result["data_status"] = "OK"

    result["missing_fields"] = [
        key
        for key in FIELD_ALIASES
        if result.get(key) is None
    ]

    return result


# ---------------------------------------------------------
# HATA DURUMUNDA ÖNCEKİ VERİYİ KORU
# ---------------------------------------------------------

def preserve_previous(ticker, previous, error):
    old = previous.get(ticker)

    if not isinstance(old, dict):
        return None

    preserved = dict(old)

    preserved["data_status"] = "STALE_PRESERVED"
    preserved["preserved_at"] = now_text()
    preserved["last_attempt_error"] = str(error)[:500]

    return preserved


# ---------------------------------------------------------
# ANA PROGRAM
# ---------------------------------------------------------

def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--market",
        default=str(DEFAULT_MARKET)
    )

    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT)
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=0
    )

    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS
    )

    parser.add_argument(
        "--checkpoint-every",
        type=int,
        default=DEFAULT_CHECKPOINT
    )

    parser.add_argument(
        "--diagnose",
        action="store_true"
    )

    args = parser.parse_args()

    market_path = Path(args.market)
    output_path = Path(args.output)

    workers = max(1, min(args.workers, 16))
    checkpoint_every = max(1, args.checkpoint_every)

    tickers = load_tickers(
        market_path,
        args.limit
    )

    if not tickers:
        raise RuntimeError(
            "market.json içinde hisse bulunamadı."
        )

    old_data = read_json(output_path, {})
    previous = old_data.get("companies", {})

    if not isinstance(previous, dict):
        previous = {}

    companies = dict(previous)

    updated_count = 0
    failed_count = 0
    preserved_count = 0
    completed_count = 0

    print("=" * 65)
    print("BIST PRO - FINANCIAL DATA COLLECTOR")
    print(f"Toplam hisse: {len(tickers)}")
    print(f"İşçi sayısı: {workers}")
    print(f"Kayıt aralığı: {checkpoint_every}")
    print("=" * 65)

    # Başlangıçta eski veriyi koruyarak kayıt oluştur.
    atomic_write_json(
        output_path,
        make_output(
            companies,
            updated_count,
            failed_count,
            preserved_count,
            False
        )
    )

    def checkpoint(complete=False):
        output = make_output(
            companies,
            updated_count,
            failed_count,
            preserved_count,
            complete
        )

        atomic_write_json(output_path, output)

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=workers
    ) as executor:

        futures = {
            executor.submit(collect_one, ticker): ticker
            for ticker in tickers
        }

        for future in concurrent.futures.as_completed(futures):
            ticker = futures[future]
            completed_count += 1

            try:
                result = future.result()

                if not isinstance(result, dict):
                    raise RuntimeError(
                        "Geçersiz finansal veri sonucu."
                    )

                companies[ticker] = result
                updated_count += 1

                print(
                    f"[{completed_count}/{len(tickers)}] "
                    f"{ticker}: OK"
                )

            except Exception as exc:
                failed_count += 1

                preserved = preserve_previous(
                    ticker,
                    previous,
                    exc
                )

                if preserved is not None:
                    companies[ticker] = preserved
                    preserved_count += 1

                    print(
                        f"[{completed_count}/{len(tickers)}] "
                        f"{ticker}: ESKİ VERİ KORUNDU - {exc}"
                    )
                else:
                    print(
                        f"[{completed_count}/{len(tickers)}] "
                        f"{ticker}: VERİ ALINAMADI - {exc}"
                    )

            if completed_count % checkpoint_every == 0:
                checkpoint(False)

                print(
                    f"--- KONTROL NOKTASI KAYDEDİLDİ: "
                    f"{completed_count}/{len(tickers)} ---"
                )

            if args.diagnose and completed_count >= 10:
                print("Tanılama testi tamamlandı.")
                break

    # Son kayıt. Tanılama modunda tamamlanmış sayılmaz.
    complete = (
        not args.diagnose
        and completed_count == len(tickers)
    )

    checkpoint(complete)

    print("=" * 65)
    print("SONUÇ")
    print(f"Tamamlanan deneme: {completed_count}")
    print(f"Başarılı güncelleme: {updated_count}")
    print(f"Başarısız: {failed_count}")
    print(f"Eski veri korunan: {preserved_count}")
    print(f"Toplam kayıt: {len(companies)}")
    print(f"Denemeler tamamlandı: {complete}")
    print(f"Dosya: {output_path}")
    print("=" * 65)


if __name__ == "__main__":
    main()

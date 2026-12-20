#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIST PRO finansal veri toplayıcı - İş Yatırım MaliTablo API.

Veri kaynağı: İş Yatırım şirket kartı + MaliTablo JSON servisi.
Eksik alanlar None kalır; başarısız güncellemede eski kayıt korunur.
Tek hisse testi: python ingest/update_fundamentals.py --limit 1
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
CARD_URL = "https://www.isyatirim.com.tr/tr-tr/analiz/hisse/Sayfalar/sirket-karti.aspx"
API_URL = "https://www.isyatirim.com.tr/_layouts/15/IsYatirim.Website/Common/Data.aspx/MaliTablo"
SOURCE = "Is Yatirim Mali Tablo API"
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 25
DEFAULT_WORKERS = 4
DEFAULT_CHECKPOINT = 10
THREAD_LOCAL = threading.local()
GROUP_MAP = {"1": "XI_29", "2": "UFRS", "3": "UFRS_K", "XI_29": "XI_29", "UFRS": "UFRS", "UFRS_K": "UFRS_K"}


def now_text():
    return datetime.now(timezone.utc).isoformat()


def clean_number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        s = str(value).strip().replace("₺", "").replace("TL", "").replace("%", "").replace(" ", "")
        if not s or s.lower() in {"-", "—", "none", "null", "nan", "n/a"}:
            return None
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
        elif "," in s:
            s = s.replace(",", ".")
        number = float(s)
    return number if math.isfinite(number) else None


def get_session():
    session = getattr(THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8, max_retries=0)
        session.mount("https://", adapter)
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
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
            response = get_session().get(url, params=params, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            if response.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {response.status_code}")
            response.raise_for_status()
            return response
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"HTTP isteği başarısız: {last_error}")


def read_json(path, default):
    try:
        with Path(path).open("r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as exc:
        raise RuntimeError(f"JSON okunamadı ({path}): {exc}")


def atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
    os.replace(temp, path)


def load_tickers(path, limit=0):
    market = read_json(path, {})
    records = market.get("records", []) if isinstance(market, dict) else []
    if not isinstance(records, list):
        raise RuntimeError("market.json içindeki records alanı liste değil.")
    tickers = []
    for record in records:
        if isinstance(record, dict):
            ticker = str(record.get("ticker") or "").strip().upper().replace(".IS", "")
            if ticker and ticker not in tickers:
                tickers.append(ticker)
    return tickers[:limit] if limit and limit > 0 else tickers


def get_periods_and_group(ticker):
    response = request_get(CARD_URL, {"hisse": ticker})
    soup = BeautifulSoup(response.text, "html.parser")
    period_select = soup.find("select", id="ddlMaliTabloFirst")
    group_select = soup.find("select", id="ddlMaliTabloGroup")
    if period_select is None:
        raise RuntimeError(f"{ticker}: ddlMaliTabloFirst dönem listesi sayfada yok.")
    if group_select is None:
        raise RuntimeError(f"{ticker}: ddlMaliTabloGroup finansal grup listesi sayfada yok.")

    periods = []
    for option in period_select.find_all("option"):
        raw = (option.get("value") or option.get_text(" ", strip=True) or "").strip()
        match = re.search(r"(20\d{2})\s*/\s*(\d{1,2})", raw)
        if not match:
            match = re.search(r"(20\d{2})\s*/\s*(\d{1,2})", option.get_text(" ", strip=True))
        if match:
            pair = (match.group(1), match.group(2))
            if pair not in periods:
                periods.append(pair)

    selected = group_select.find("option", selected=True)
    if selected is None:
        selected = group_select.find("option")
    if selected is None:
        raise RuntimeError(f"{ticker}: finansal grup seçeneği boş.")
    raw_group = str(selected.get("value") or selected.get_text(strip=True)).strip()
    group = GROUP_MAP.get(raw_group.upper())
    if group is None:
        raise RuntimeError(f"{ticker}: tanınmayan finansal grup değeri: {raw_group}")
    if len(periods) < 4:
        raise RuntimeError(f"{ticker}: API için en az 4 dönem gerekli; bulunan: {periods}")
    return periods[:4], group


def fetch_rows(ticker, periods, group):
    params = {
        "companyCode": ticker,
        "exchange": "TRY",
        "financialGroup": group,
    }
    for index, (year, period) in enumerate(periods, start=1):
        params[f"year{index}"] = year
        params[f"period{index}"] = period
    response = request_get(API_URL, params)
    try:
        payload = response.json()
    except Exception as exc:
        raise RuntimeError(f"{ticker}: MaliTablo yanıtı JSON değil: {exc}")
    rows = payload.get("value") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        detail = payload.get("message") if isinstance(payload, dict) else str(type(payload))
        raise RuntimeError(f"{ticker}: MaliTablo value listesi boş/geçersiz: {detail}")
    if not isinstance(rows[0], dict) or not any(k in rows[0] for k in ("itemDescTr", "itemCode")):
        raise RuntimeError(f"{ticker}: API satır şeması beklenenden farklı: {list(rows[0]) if isinstance(rows[0], dict) else type(rows[0])}")
    return rows


def normalize_name(value):
    value = str(value or "").lower()
    table = str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c"})
    return re.sub(r"[^a-z0-9]", "", value.translate(table))


FIELD_ALIASES = {
    "cash": ["nakit ve nakit benzerleri", "nakit ve nakit eşdeğerleri", "cash and cash equivalents"],
    "total_assets": ["toplam varlıklar", "toplam aktifler", "total assets"],
    "short_term_debt": ["kısa vadeli finansal borçlar", "kısa vadeli borçlanmalar", "short term borrowings", "current financial liabilities"],
    "long_term_debt": ["uzun vadeli finansal borçlar", "uzun vadeli borçlanmalar", "long term borrowings", "non current financial liabilities"],
    "equity": ["özkaynaklar", "toplam özkaynaklar", "total shareholders equity", "total equity"],
    "paid_in_capital": ["ödenmiş sermaye", "sermaye", "paid in capital"],
    "net_income": ["dönem net karı", "dönem net kârı", "net dönem karı", "net dönem kârı", "net income"],
    "operating_cash_flow": ["işletme faaliyetlerinden nakit akışları", "işletme faaliyetlerinin nakit akışı", "cash flows from operating activities"],
    "capex": ["maddi duran varlık alımları", "maddi duran varlık ve maddi olmayan duran varlık alımları", "maddi duran varlık edinimi", "purchase of property plant and equipment"],
}


def row_name(row):
    return normalize_name(row.get("itemDescTr") or row.get("itemDescEng") or "")


def row_values(row):
    # İş Yatırım API şeması: itemCode/itemDescTr/itemDescEng sonrası dönem kolonları.
    values = []
    for key, value in row.items():
        if key in {"itemCode", "itemDescTr", "itemDescEng"}:
            continue
        number = clean_number(value)
        if number is not None:
            values.append(number)
    return values


def find_metric(rows, field):
    aliases = [normalize_name(x) for x in FIELD_ALIASES[field]]
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row_name(row)
        if name and any(alias == name or alias in name for alias in aliases):
            vals = row_values(row)
            if vals:
                matches.append((len(name), vals[0], name))
    if not matches:
        return None
    # En uzun eşleşme, genel başlık yerine en belirgin mali tablo satırını seçer.
    matches.sort(key=lambda x: x[0], reverse=True)
    return matches[0][1]


def collect_one(ticker):
    periods, group = get_periods_and_group(ticker)
    rows = fetch_rows(ticker, periods, group)
    result = {field: find_metric(rows, field) for field in FIELD_ALIASES}

    # Net kâr / sermaye yaklaşık HBK'dır; doğrulanmış raporlanmış HBK değildir.
    ni = result.get("net_income")
    capital = result.get("paid_in_capital")
    result["eps"] = ni / capital if ni is not None and capital is not None and capital > 0 else None
    result["eps_is_approximate"] = True
    equity = result.get("equity")
    result["book_value_per_share"] = equity / capital if equity is not None and capital is not None and capital > 0 else None
    result["period"] = f"{periods[0][0]}/{periods[0][1]}"
    result["period_label"] = result["period"]
    result["financial_group"] = group
    result["source"] = SOURCE
    result["source_url"] = API_URL
    result["collected_at"] = now_text()
    result["data_status"] = "OK"
    result["missing_fields"] = [key for key in FIELD_ALIASES if result.get(key) is None]
    result["api_row_count"] = len(rows)
    # Başarılı HTTP yanıtı tek başına yeterli değil: kritik alanların en azından bir kısmı bulunmalı.
    if all(result.get(k) is None for k in ("cash", "total_assets", "equity", "net_income", "operating_cash_flow")):
        raise RuntimeError(f"{ticker}: API satırları geldi ancak temel finansal kalemler eşleşmedi.")
    return result


def preserve_previous(ticker, previous, error):
    old = previous.get(ticker)
    if not isinstance(old, dict):
        return None
    preserved = dict(old)
    preserved["data_status"] = "STALE_PRESERVED"
    preserved["preserved_at"] = now_text()
    preserved["last_attempt_error"] = str(error)[:500]
    return preserved


def make_output(companies, updated, failed, preserved, complete):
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
    parser = argparse.ArgumentParser(description="İş Yatırım API ile BIST finansal veri toplama")
    parser.add_argument("--market", default=str(DEFAULT_MARKET))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("--checkpoint-every", type=int, default=DEFAULT_CHECKPOINT)
    args = parser.parse_args()

    tickers = load_tickers(args.market, args.limit)
    if not tickers:
        raise RuntimeError("market.json içinde hisse bulunamadı.")
    old_data = read_json(args.output, {})
    previous = old_data.get("companies", {}) if isinstance(old_data, dict) else {}
    if not isinstance(previous, dict):
        previous = {}
    companies = dict(previous)
    updated = failed = preserved = completed = 0
    workers = max(1, min(args.workers, 8))
    checkpoint_every = max(1, args.checkpoint_every)

    print(f"İş Yatırım MaliTablo API | Hisse: {len(tickers)} | İşçi: {workers}", flush=True)
    atomic_write_json(args.output, make_output(companies, 0, 0, 0, False))

    def checkpoint(complete=False):
        atomic_write_json(args.output, make_output(companies, updated, failed, preserved, complete))

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(collect_one, ticker): ticker for ticker in tickers}
        for future in concurrent.futures.as_completed(futures):
            ticker = futures[future]
            completed += 1
            try:
                record = future.result()
                companies[ticker] = record
                updated += 1
                missing = len(record.get("missing_fields", []))
                print(f"[{completed}/{len(tickers)}] {ticker}: OK | eksik alan: {missing} | dönem: {record['period']}", flush=True)
            except Exception as exc:
                failed += 1
                old = preserve_previous(ticker, previous, exc)
                if old is not None:
                    companies[ticker] = old
                    preserved += 1
                print(f"[{completed}/{len(tickers)}] {ticker}: HATA | {exc}", flush=True)

            if completed % checkpoint_every == 0:
                checkpoint(False)
                print(f"Kontrol noktası kaydedildi: {completed}/{len(tickers)}", flush=True)

    complete = completed == len(tickers) and failed == 0
    checkpoint(complete)
    print("-" * 60)
    print(f"Deneme: {completed}/{len(tickers)} | Güncellenen: {updated} | Hata: {failed} | Eski kayıt korunan: {preserved}")
    print(f"Çıktı: {args.output} | Tam başarılı: {complete}")

    # Hatalı/boş toplama yeşil workflow üretmesin ve eski veriyi yeniymiş gibi analiz ettirmesin.
    if updated == 0:
        raise SystemExit("HATA: Hiçbir hisse güncellenmedi; analiz aşamasına geçilmemeli.")
    if failed > 0:
        raise SystemExit(f"HATA: {failed} hissede veri alınamadı; koleksiyon tam başarılı değil.")


if __name__ == "__main__":
    main()

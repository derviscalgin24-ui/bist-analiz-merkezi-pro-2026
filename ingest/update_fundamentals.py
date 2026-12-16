
#!/usr/bin/env python3
"""KAP public financial-report collector.
Diagnostic mode checks a small sample and never writes fundamentals.json.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

KAP_COMPANIES = "https://www.kap.org.tr/tr/api/company/items/IGS/A"
KAP_DISCLOSURES = "https://www.kap.org.tr/tr/api/disclosure/members/byCriteria"
KAP_REPORT = "https://www.kap.org.tr/tr/Bildirim/{}"
KAP_WARMUP = "https://www.kap.org.tr/tr/bildirim-sorgu"
FINANCIAL_REPORT_SUBJECT = "4028328c594bfdca01594c0af9aa0057"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/html, */*",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
    "Referer": KAP_WARMUP,
}

ALIASES = {
    "net_income": [
        "Dönem Karı (Zararı)", "Dönem Karı/Zararı",
        "Net Dönem Karı (Zararı)", "Net Dönem Karı/Zararı",
    ],
    "equity": ["Özkaynaklar", "TOPLAM ÖZKAYNAKLAR", "Toplam Özkaynaklar"],
    "total_assets": ["TOPLAM VARLIKLAR", "Toplam Varlıklar"],
    "cash": ["Nakit ve Nakit Benzerleri"],
    "operating_cash_flow": [
        "İşletme Faaliyetlerinden Nakit Akışları",
        "İşletme faaliyetlerinden kaynaklanan net nakit akışları",
        "İşletme faaliyetlerinden sağlanan net nakit",
    ],
    "capex": [
        "Maddi Duran Varlıkların Alımından Kaynaklanan Nakit Çıkışları",
        "Maddi duran varlık alımlarından kaynaklanan nakit çıkışları",
        "Maddi ve maddi olmayan duran varlık alımları",
    ],
    "short_term_debt": [
        "Kısa Vadeli Borçlanmalar", "Kısa Vadeli Finansal Borçlar",
        "Kısa Vadeli Krediler",
    ],
    "long_term_debt": [
        "Uzun Vadeli Borçlanmalar", "Uzun Vadeli Finansal Borçlar",
        "Uzun Vadeli Krediler",
    ],
}


def clean_label(value):
    return re.sub(r"\s+", " ", value or "").strip().casefold()


def parse_tr_number(value):
    if value is None:
        return None
    s = str(value).replace("\u00a0", " ").strip()
    if not s or s in {"-", "—", "–"}:
        return None
    s = re.sub(r"[^0-9,().-]", "", s)
    if not s:
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        number = float(s)
        return -number if negative else number
    except ValueError:
        return None


def request_with_retry(session, method, url, **kwargs):
    last_error = None
    for attempt in range(3):
        try:
            response = getattr(session, method)(url, timeout=35, **kwargs)
            response.raise_for_status()
            return response
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{type(last_error).__name__}: {last_error}")


def request_json(session, url, method="get", **kwargs):
    response = request_with_retry(session, method, url, **kwargs)
    try:
        return response.json()
    except ValueError as exc:
        preview = response.text[:250].replace("\n", " ")
        raise RuntimeError(
            f"KAP JSON yerine farklı yanıt döndürdü. HTTP {response.status_code}; "
            f"yanıt başlangıcı: {preview}"
        ) from exc


def get_companies(session):
    data = request_json(session, KAP_COMPANIES)
    if not isinstance(data, list):
        raise RuntimeError("KAP şirket listesi beklenen JSON liste biçiminde değil.")

    result = {}
    for item in data:
        ticker_text = item.get("stockCode") or ""
        oid = item.get("mkkMemberOid")
        for ticker in re.split(r"[,;\s]+", ticker_text.upper().strip()):
            if ticker and oid and re.fullmatch(r"[A-Z0-9]{3,8}", ticker):
                result[ticker] = {
                    "mkk_oid": oid,
                    "name": item.get("kapMemberTitle"),
                }
    return result


def parse_publish_date(value):
    if not value:
        return datetime.min
    value = str(value).strip()
    for fmt in (
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(value[:19], fmt)
        except ValueError:
            continue
    return datetime.min



def latest_financial_disclosure(session, oid, start_date, end_date):
    payload = {
        "fromDate": start_date.isoformat(),
        "toDate": end_date.isoformat(),
        "memberType": "IGS",
        "mkkMemberOidList": [oid],
        "inactiveMkkMemberOidList": [],
        "disclosureClass": "FR",
        "subjectList": [FINANCIAL_REPORT_SUBJECT],
        "isLate": "",
        "mainSector": "",
        "sector": "",
        "subSector": "",
        "marketOid": "",
        "index": "",
        "bdkReview": "",
        "bdkMemberOidList": [],
        "year": "",
        "term": "",
        "ruleType": "",
        "period": "",
        "fromSrc": False,
        "srcCategory": "",
        "disclosureIndexList": [],
    }

    data = request_json(
        session,
        KAP_DISCLOSURES,
        method="post",
        json=payload,
        headers={
            **HEADERS,
            "Content-Type": "application/json",
            "Origin": "https://www.kap.org.tr",
        },
    )

    if not isinstance(data, list):
        raise RuntimeError(
            f"Finansal bildirim yanıtı liste değil: {type(data).__name__}"
        )

    reports = [
        item for item in data
        if isinstance(item, dict)
        and item.get("disclosureIndex")
        and item.get("disclosureClass") == "FR"
    ]

    if not reports:
        return None

    return max(
        reports,
        key=lambda item: parse_publish_date(item.get("publishDate"))
    )


def extract_statement_rows(html):
    soup = BeautifulSoup(html, "html.parser")
    rows = {}
    row_re = re.compile(r".*_role_.*data-input-row.*presentation-enabled.*")
    value_re = re.compile(r"taxonomy-context-value.*")

    for tr in soup.find_all("tr", class_=row_re):
        label_node = tr.find(
            class_="gwt-Label multi-language-content content-tr"
        )
        if not label_node:
            continue

        label = re.sub(r"\s+", " ", label_node.get_text(" ", strip=True)).strip()
        if not label:
            continue

        value_nodes = tr.find_all("td", class_=value_re)
        if not value_nodes:
            continue

        value = parse_tr_number(value_nodes[0].get_text(" ", strip=True))
        if value is not None:
            rows.setdefault(label, []).append(value)

    return rows


def pick(rows, aliases):
    normalized = {clean_label(key): values for key, values in rows.items()}
    for alias in aliases:
        values = normalized.get(clean_label(alias))
        if values:
            return values[0]
    return None


def report_period(disclosure):
    year = disclosure.get("year")
    term = (
        disclosure.get("ruleType")
        or disclosure.get("ruleTypeTerm")
        or disclosure.get("period")
        or ""
    )
    return f"{year or ''} {term}".strip()


def normalize_report(session, ticker, company, disclosure):
    index = disclosure["disclosureIndex"]
    source_url = KAP_REPORT.format(index)

    response = request_with_retry(
        session, "get", source_url,
        headers={**HEADERS, "Referer": KAP_WARMUP},
    )
    rows = extract_statement_rows(response.text)
    facts = {field: pick(rows, aliases) for field, aliases in ALIASES.items()}

    published = disclosure.get("publishDate")
    missing_fields = [key for key, value in facts.items() if value is None]

    facts.update({
        "ticker": ticker,
        "company_name": company.get("name"),
        "source": "KAP public financial report page",
        "source_url": source_url,
        "disclosure_index": index,
        "published_at": published,
        "period": report_period(disclosure) or None,
        "currency": "KAP sunum para birimi; rapordan doğrulanmalı",
        "statement_rows_count": len(rows),
        "raw_labels": {key: values[0] for key, values in rows.items()},
        "eps": None,
        "data_quality": "PARTIAL" if missing_fields else "PARSED",
        "missing_fields": missing_fields,
        "note": "EPS tahmin edilmez. Bulunamayan kalemler null bırakılır.",
    })
    return facts


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--output", default="data/fundamentals.json")
    parser.add_argument("--lookback-days", type=int, default=430)
    parser.add_argument(
        "--limit", type=int, default=0,
        help="Test için ilk N hisse; 0 tüm hisseler",
    )
    parser.add_argument(
        "--diagnose", action="store_true",
        help="Sadece test eder; fundamentals.json dosyasına yazmaz",
    )
    args = parser.parse_args()

    if args.diagnose and args.limit <= 0:
        parser.error("--diagnose kullanılırken --limit 1 veya daha büyük olmalı")

    market_path = Path(args.market)
    if not market_path.exists():
        raise RuntimeError(f"Piyasa dosyası bulunamadı: {market_path}")

    market = json.loads(market_path.read_text(encoding="utf-8"))
    market_tickers = {
        row.get("ticker")
        for row in market.get("records", [])
        if row.get("ticker")
    }

    session = requests.Session()
    session.headers.update(HEADERS)

    print("KAP bağlantısı hazırlanıyor...")
    warmup = request_with_retry(session, "get", KAP_WARMUP)
    print(f"KAP ana sayfa bağlantısı: HTTP {warmup.status_code}")

    print("KAP şirket/OID listesi alınıyor...")
    companies = get_companies(session)
    print(f"KAP şirket listesinde bulunan kod: {len(companies)}")

    if len(companies) < 300:
        raise RuntimeError(
            f"KAP şirket listesi beklenenden küçük: {len(companies)}. "
            "Mevcut finansal veri dosyası korunacak."
        )

    tickers = sorted(market_tickers.intersection(companies))
    if args.limit:
        tickers = tickers[:args.limit]

    if not tickers:
        raise RuntimeError("Piyasa ve KAP şirket listesinde ortak hisse kodu bulunamadı.")

    end_date = date.today()
    start_date = end_date - timedelta(days=args.lookback_days)
    output = {}
    errors = {}

    print(
        f"Finansal bildirim sorgusu başlıyor: {len(tickers)} hisse | "
        f"{start_date} - {end_date} | tanılama={args.diagnose}"
    )

    for number, ticker in enumerate(tickers, 1):
        try:
            disclosure = latest_financial_disclosure(
                session,
                companies[ticker]["mkk_oid"],
                start_date,
                end_date,
            )

            if not disclosure:
                errors[ticker] = "Bu tarih aralığında FR finansal raporu bulunamadı."
            else:
                facts = normalize_report(
                    session, ticker, companies[ticker], disclosure
                )
                output[ticker] = facts
                print(
                    f"[{number}/{len(tickers)}] {ticker}: "
                    f"bildirim={facts['disclosure_index']} | "
                    f"satır={facts['statement_rows_count']} | "
                    f"kalite={facts['data_quality']}"
                )

        except Exception as exc:
            errors[ticker] = f"{type(exc).__name__}: {exc}"
            print(f"[{number}/{len(tickers)}] {ticker} HATA: {errors[ticker]}")

        if number % 25 == 0:
            print(
                f"İlerleme: {number}/{len(tickers)} | "
                f"rapor: {len(output)} | sorun: {len(errors)}"
            )

        time.sleep(0.4)

    print(
        f"SONUÇ: taranan={len(tickers)} | rapor={len(output)} | "
        f"sorun={len(errors)}"
    )

    if args.diagnose:
        print("TANILAMA MODU: fundamentals.json dosyasına hiçbir veri yazılmadı.")
        if not output:
            print("TEST BAŞARISIZ: örnek hisselerde rapor okunamadı.")
            for ticker, error in errors.items():
                print(f"  {ticker}: {error}")
            raise RuntimeError("KAP tanılama testi başarısız.")
        print("TEST BAŞARILI: en az bir KAP raporu bulundu ve sayfası okundu.")
        return

    if not output:
        raise RuntimeError(
            "Hiç finansal rapor okunamadı. Eski fundamentals.json korunacak."
        )

    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": end_date.isoformat(),
        "source": "KAP public website financial report disclosures",
        "source_notice": (
            "KAP'ın herkese açık web uç noktaları kullanılmıştır; "
            "sözleşmeli KAP veri dağıtım API'si değildir."
        ),
        "lookback_days": args.lookback_days,
        "universe_count": len(tickers),
        "companies_count": len(output),
        "missing_count": len(tickers) - len(output),
        "companies": output,
        "errors": errors,
    }

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(out)

    print(f"Finansal veri dosyası yazıldı: {out}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"KAP FINANSAL VERİ TOPLAMA BAŞARISIZ: {exc}")
        sys.exit(1)

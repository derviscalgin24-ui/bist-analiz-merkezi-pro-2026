
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""BIST PRO - KAP finansal veri toplayici."""

import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup


BASE = "https://www.kap.org.tr"
COMPANY_URL = f"{BASE}/tr/api/company/items/IGS/A"
BY_CRITERIA_URL = f"{BASE}/tr/api/disclosure/members/byCriteria"

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/html, */*",
    "Content-Type": "application/json",
}


LABELS = {
    "net_income": [
        "Dönem Net Karı (Zararı)",
        "Dönem Net Karı",
        "Net Dönem Karı",
        "Ana Ortaklık Payları Dönem Karı",
        "Ana Ortaklığa Ait Net Dönem Karı",
    ],
    "equity": [
        "Özkaynaklar",
        "Toplam Özkaynaklar",
        "Ana Ortaklığa Ait Özkaynaklar",
    ],
    "total_assets": [
        "Toplam Varlıklar",
        "Toplam Aktifler",
        "Varlıklar Toplamı",
    ],
    "cash": [
        "Nakit ve Nakit Benzerleri",
        "Nakit ve Nakit Benzerleri Toplamı",
    ],
    "operating_cash_flow": [
        "İşletme Faaliyetlerinden Nakit Akışları",
        "İşletme Faaliyetlerinden Kaynaklanan Net Nakit",
        "İşletme Faaliyetlerinden Sağlanan Nakit Akışları",
    ],
    "capex": [
        "Maddi ve Maddi Olmayan Duran Varlıkların Alımından Kaynaklanan Nakit Çıkışları",
        "Maddi Duran Varlık Alımlarından Kaynaklanan Nakit Çıkışları",
        "Maddi ve Maddi Olmayan Duran Varlık Alımları",
    ],
    "short_term_debt": [
        "Kısa Vadeli Borçlanmalar",
        "Kısa Vadeli Finansal Borçlar",
        "Kısa Vadeli Krediler",
    ],
    "long_term_debt": [
        "Uzun Vadeli Borçlanmalar",
        "Uzun Vadeli Finansal Borçlar",
        "Uzun Vadeli Krediler",
    ],
    "paid_in_capital": [
        "Ödenmiş Sermaye",
        "Sermaye",
    ],
}


def norm(value):
    value = str(value or "").replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip().casefold()


def number_tr(value):
    value = str(value or "").strip()
    value = value.replace(" ", "").replace("\xa0", "")

    if not value or value in {"-", "—", "–", ""}:
        return None

    # Parantez içindeki değerler negatif olabilir.
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1]

    value = value.replace("%", "")

    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", value):
        value = value.replace(".", "")

    try:
        result = float(value)
        return -abs(result) if negative else result
    except (ValueError, TypeError):
        return None


def get_json(session, url, payload=None):
    for attempt in range(3):
        try:
            if payload is None:
                response = session.get(url, timeout=35)
            else:
                response = session.post(
                    url,
                    json=payload,
                    timeout=35,
                )

            response.raise_for_status()
            return response.json()

        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))

    raise RuntimeError("KAP API isteği başarısız.")


def get_companies(session):
    data = get_json(session, COMPANY_URL)

    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = (
            data.get("items")
            or data.get("data")
            or data.get("companies")
            or []
        )
    else:
        items = []

    companies = {}

    for item in items:
        if not isinstance(item, dict):
            continue

        code = str(
            item.get("stockCode")
            or item.get("stockCodes")
            or ""
        ).strip().upper()

        oid = item.get("mkkMemberOid")

        if code and oid:
            for part in re.split(r"[,;/\s]+", code):
                if part:
                    companies[part] = str(oid)

    return companies


def find_disclosure(session, oid):
    payload = {
        "fromDate": "",
        "toDate": "",
        "memberOid": oid,
        "disclosureClass": "FR",
        "subject": "4028328c594bfdca01594c0af9aa0057",
        "year": "",
        "term": "",
        "ruleType": "all",
    }

    data = get_json(
        session,
        BY_CRITERIA_URL,
        payload,
    )

    if isinstance(data, dict):
        rows = (
            data.get("disclosureList")
            or data.get("disclosures")
            or data.get("items")
            or data.get("data")
            or []
        )
    else:
        rows = data

    if not isinstance(rows, list):
        return None

    rows = [
        row for row in rows
        if isinstance(row, dict)
    ]

    if not rows:
        return None

    rows.sort(
        key=lambda row: str(
            row.get("publishDate")
            or row.get("disclosureDate")
            or row.get("date")
            or ""
        ),
        reverse=True,
    )

    return rows[0]


def disclosure_id(row):
    if not isinstance(row, dict):
        return None

    for key in (
        "disclosureIndex",
        "disclosureId",
        "id",
    ):
        if row.get(key) is not None:
            return str(row[key])

    return None


def extract_table_rows(soup):
    rows = {}

    for tr in soup.select("tr"):
        cells = [
            cell.get_text(" ", strip=True)
            for cell in tr.select("th, td")
        ]

        if len(cells) < 2:
            continue

        label = norm(cells[0])

        if not label:
            continue

        values = []

        for cell in cells[1:]:
            value = number_tr(cell)
            if value is not None:
                values.append(value)

        if values:
            rows[label] = values

    return rows


def find_value(rows, candidates):
    normalized_candidates = [
        norm(candidate)
        for candidate in candidates
    ]

    for candidate in normalized_candidates:
        # Önce tam eşleşme.
        for label, values in rows.items():
            if label == candidate and values:
                return values[0], label

    for candidate in normalized_candidates:
        # Sonra kontrollü içerik eşleşmesi.
        matches = []

        for label, values in rows.items():
            if not values:
                continue

            if candidate in label or label in candidate:
                matches.append((label, values))

        if len(matches) == 1:
            label, values = matches[0]
            return values[0], label

    return None, None


def parse_report(session, index):
    url = f"{BASE}/tr/Bildirim/{quote(str(index))}"

    response = session.get(
        url,
        timeout=35,
    )
    response.raise_for_status()

    soup = BeautifulSoup(
        response.text,
        "html.parser",
    )

    rows = extract_table_rows(soup)

    facts = {
        key: None
        for key in LABELS
    }

    raw_labels = {}

    for field, candidates in LABELS.items():
        value, matched_label = find_value(
            rows,
            candidates,
        )

        facts[field] = value

        if matched_label:
            raw_labels[field] = matched_label

    # KAP tablosunda doğrulanmış HBK bulunmadan
    # EPS/HBK üretilmez.
    facts["eps"] = None
    facts["eps_source"] = None

    # Serbest nakit akışı motor tarafından
    # faaliyet nakdi - yatırım harcaması şeklinde hesaplanır.
    facts["free_cash_flow"] = None

    return facts, raw_labels, url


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

    args = parser.parse_args()

    market_path = Path(args.market)
    output_path = Path(args.output)

    if not market_path.exists():
        raise FileNotFoundError(
            f"Market dosyası bulunamadı: {market_path}"
        )

    market = json.loads(
        market_path.read_text(encoding="utf-8")
    )

    records = market.get(
        "records",
        market.get("data", {}),
    )

    if not isinstance(records, dict):
        raise RuntimeError(
            "Market verisi beklenen formatta değil."
        )

    tickers = list(records.keys())

    session = requests.Session()
    session.headers.update(HEADERS)

    companies = get_companies(session)

    if len(companies) < 300:
        raise RuntimeError(
            f"KAP şirket listesi yetersiz: {len(companies)}"
        )

    result = {}
    errors = {}

    for i, ticker in enumerate(tickers, 1):
        code = (
            str(ticker)
            .replace(".IS", "")
            .upper()
        )

        oid = companies.get(code)

        if not oid:
            errors[code] = (
                "KAP şirket kodu bulunamadı"
            )
            continue

        try:
            row = find_disclosure(
                session,
                oid,
            )

            index = disclosure_id(row)

            if not index:
                errors[code] = (
                    "Finansal rapor bulunamadı"
                )
                continue

            facts, labels, url = parse_report(
                session,
                index,
            )

            missing = [
                key
                for key in LABELS
                if facts.get(key) is None
            ]

            facts.update({
                "source": "KAP public disclosure page",
                "source_url": url,
                "disclosure_index": index,
                "published_at": (
                    row.get("publishDate")
                    or row.get("disclosureDate")
                    or row.get("date")
                ),
                "period": (
                    row.get("period")
                    or row.get("year")
                ),
                "data_quality": (
                    "PARSED"
                    if not missing
                    else "PARTIAL"
                ),
                "missing_fields": missing,
                "raw_labels": labels,
            })

            result[code] = facts

        except Exception as exc:
            errors[code] = str(exc)[:300]

        if i % 20 == 0:
            print(
                f"{i}/{len(tickers)} işlendi; "
                f"bulunan: {len(result)}; "
                f"hata: {len(errors)}"
            )

        time.sleep(0.35)

    if not result:
        raise RuntimeError(
            "Hiç finansal rapor ayrıştırılamadı. "
            "Mevcut çıktı korunuyor."
        )

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    payload = {
        "as_of": datetime.now(
            timezone.utc
        ).isoformat(),
        "source": "KAP public disclosure pages",
        "companies": result,
        "errors": errors,
        "coverage": {
            "requested": len(tickers),
            "parsed": len(result),
            "errors": len(errors),
        },
    }

    temp = output_path.with_suffix(
        output_path.suffix + ".tmp"
    )

    temp.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    temp.replace(output_path)

    print(
        f"Kaydedildi: {output_path} | "
        f"şirket: {len(result)} | "
        f"hata: {len(errors)}"
    )


if __name__ == "__main__":
    main()

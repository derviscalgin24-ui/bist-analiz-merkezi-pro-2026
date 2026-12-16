#!/usr/bin/env python3
# KAP finansal veri toplayici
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
    ],
    "equity": ["Özkaynaklar", "Toplam Özkaynaklar"],
    "total_assets": ["Toplam Varlıklar", "Toplam Aktifler"],
    "cash": ["Nakit ve Nakit Benzerleri"],
    "operating_cash_flow": [
        "İşletme Faaliyetlerinden Nakit Akışları",
    ],
    "capex": [
        "Maddi ve Maddi Olmayan Duran Varlıkların Alımından Kaynaklanan Nakit Çıkışları",
    ],
    "short_term_debt": [
        "Kısa Vadeli Borçlanmalar",
        "Kısa Vadeli Finansal Borçlar",
    ],
    "long_term_debt": [
        "Uzun Vadeli Borçlanmalar",
        "Uzun Vadeli Finansal Borçlar",
    ],
}


def norm(value):
    value = (value or "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", value).strip().casefold()


def number_tr(value):
    value = (value or "").strip()
    value = value.replace(" ", "").replace("\xa0", "")

    if not value or value in {"-", "—", "–"}:
        return None

    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", value):
        value = value.replace(".", "")

    try:
        return float(value)
    except ValueError:
        return None


def get_json(session, url, payload=None):
    for attempt in range(3):
        try:
            if payload is None:
                response = session.get(url, timeout=35)
            else:
                response = session.post(
                    url, json=payload, timeout=35
                )

            response.raise_for_status()
            return response.json()

        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))def get_companies(session):
    data = get_json(session, COMPANY_URL)

    if isinstance(data, list):
        items = data
    else:
        items = data.get("items", data.get("data", []))

    companies = {}

    for item in items:
        code = str(item.get("stockCode") or "").strip().upper()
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

    data = get_json(session, BY_CRITERIA_URL, payload)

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

    rows = [row for row in rows if isinstance(row, dict)]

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
    if not row:
        return None

    for key in ("disclosureIndex", "disclosureId", "id"):
        if row.get(key) is not None:
            return str(row[key])

    return None


def parse_report(session, index):
    url = f"{BASE}/tr/Bildirim/{quote(str(index))}"

    response = session.get(url, timeout=35)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    rows = {}

    for tr in soup.select("tr"):
        cells = [
            cell.get_text(" ", strip=True)
            for cell in tr.select("th, td")
        ]

        if len(cells) >= 2:
            label = norm(cells[0])
            value = number_tr(cells[1])

            if label and value is not None:
                rows[label] = value

    facts = {key: None for key in LABELS}
    raw_labels = {}

    for field, candidates in LABELS.items():
        for candidate in candidates:
            target = norm(candidate)

            match = next(
                (
                    value
                    for label, value in rows.items()
                    if target in label or label in target
                ),
                None,
            )

            if match is not None:
                facts[field] = match
                raw_labels[field] = candidate
                break

    # Kısmi dönemden EPS uydurulmaz.
    facts["eps"] = None

    return facts, raw_labels, urldef main():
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

    market = json.loads(
        market_path.read_text(encoding="utf-8")
    )

    records = market.get("records", market.get("data", {}))

    if not isinstance(records, dict):
        raise RuntimeError("Market verisi beklenen formatta değil.")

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
        code = ticker.replace(".IS", "").upper()
        oid = companies.get(code)

        if not oid:
            errors[code] = "KAP şirket kodu bulunamadı"
            continue

        try:
            row = find_disclosure(session, oid)
            index = disclosure_id(row)

            if not index:
                errors[code] = "Finansal rapor bulunamadı"
                continue

            facts, labels, url = parse_report(session, index)

            facts.update({
                "source": "KAP public disclosure page",
                "source_url": url,
                "disclosure_index": index,
                "published_at": (
                    row.get("publishDate")
                    or row.get("disclosureDate")
                    or row.get("date")
                ),
                "period": row.get("period") or row.get("year"),
                "data_quality": (
                    "PARTIAL"
                    if any(facts[k] is None for k in LABELS)
                    else "PARSED"
                ),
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
        "as_of": datetime.now(timezone.utc).isoformat(),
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
        json.dumps(payload, ensure_ascii=False, indent=2),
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

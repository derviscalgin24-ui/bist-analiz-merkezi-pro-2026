#!/usr/bin/env python3
"""Fetch latest publicly visible KAP financial reports and normalize selected facts.

This uses KAP's public website endpoints, not the contracted KAP Data Distribution API.
It deliberately leaves unsupported/missing values as null; it does not estimate EPS.
"""
from __future__ import annotations
import argparse, json, re, sys, time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
KAP_COMPANIES = "https://www.kap.org.tr/tr/api/company/items/IGS/A"
KAP_DISCLOSURES = "https://www.kap.org.tr/tr/api/disclosure/members/byCriteria"
KAP_REPORT = "https://www.kap.org.tr/tr/Bildirim/{}"
FINANCIAL_REPORT_SUBJECT = "4028328c594bfdca01594c0af9aa0057"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; BISTAnalizMerkezi/1.0)",
    "Accept": "application/json, text/html, */*",
    "Referer": "https://www.kap.org.tr/tr/bildirim-sorgu",
}

# KAP statement labels vary between taxonomy versions and issuer templates.
ALIASES = {
    "net_income": ["Dönem Karı (Zararı)", "Dönem Karı/Zararı", "Net Dönem Karı (Zararı)", "Net Dönem Karı/Zararı"],
    "equity": ["Özkaynaklar", "TOPLAM ÖZKAYNAKLAR", "Toplam Özkaynaklar"],
    "total_assets": ["TOPLAM VARLIKLAR", "Toplam Varlıklar"],
    "cash": ["Nakit ve Nakit Benzerleri"],
    "operating_cash_flow": ["İşletme Faaliyetlerinden Nakit Akışları", "İşletme faaliyetlerinden kaynaklanan net nakit akışları", "İşletme faaliyetlerinden sağlanan net nakit"],
    "capex": ["Maddi Duran Varlıkların Alımından Kaynaklanan Nakit Çıkışları", "Maddi duran varlık alımlarından kaynaklanan nakit çıkışları", "Maddi ve maddi olmayan duran varlık alımları"],
    "short_term_debt": ["Kısa Vadeli Borçlanmalar", "Kısa Vadeli Finansal Borçlar", "Kısa Vadeli Krediler"],
    "long_term_debt": ["Uzun Vadeli Borçlanmalar", "Uzun Vadeli Finansal Borçlar", "Uzun Vadeli Krediler"],
}


def clean_label(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().casefold()


def parse_tr_number(value: str):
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
    # KAP numeric cells use dot thousands separators and comma decimals.
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    else:
        # Dots are usually thousands separators in Turkish-formatted KAP cells.
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
            s = s.replace(".", "")
    try:
        number = float(s)
        return -number if negative else number
    except ValueError:
        return None


def extract_statement_rows(html: str) -> dict[str, list[float]]:
    soup = BeautifulSoup(html, "html.parser")
    rows: dict[str, list[float]] = {}
    row_re = re.compile(r".*_role_.*data-input-row.*presentation-enabled.*")
    label_class = "gwt-Label multi-language-content content-tr"
    value_re = re.compile(r"taxonomy-context-value.*")
    for tr in soup.find_all("tr", class_=row_re):
        label_node = tr.find(class_=label_class)
        if not label_node:
            continue
        label = re.sub(r"\s+", " ", label_node.get_text(" ", strip=True)).strip()
        if not label:
            continue
        value_nodes = tr.find_all("td", class_=value_re)
        if not value_nodes:
            continue
        # The first taxonomy-context-value cell is the current-period value.
        value = parse_tr_number(value_nodes[0].get_text(" ", strip=True))
        if value is not None:
            rows.setdefault(label, []).append(value)
    return rows


def pick(rows: dict[str, list[float]], aliases: list[str]):
    normalized = {clean_label(k): v for k, v in rows.items()}
    # Prefer exact total/aggregate labels; avoid accidental substring matches.
    for alias in aliases:
        vals = normalized.get(clean_label(alias))
        if vals:
            return vals[0]
    return None


def report_period(disclosure: dict) -> str:
    year = disclosure.get("year")
    term = disclosure.get("ruleType") or disclosure.get("ruleTypeTerm") or disclosure.get("period") or ""
    return f"{year or ''} {term}".strip()


def request_json(session, url, *, method="get", **kwargs):
    last = None
    for attempt in range(3):
        try:
            response = getattr(session, method)(url, timeout=35, **kwargs)
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"KAP isteği başarısız: {url}: {last}")


def get_companies(session):
    data = request_json(session, KAP_COMPANIES)
    result = {}
    for item in data if isinstance(data, list) else []:
        ticker_text = item.get("stockCode") or ""
        oid = item.get("mkkMemberOid")
        for ticker in re.split(r"[,;\s]+", ticker_text.upper().strip()):
            if ticker and oid and re.fullmatch(r"[A-Z0-9]{3,8}", ticker):
                result[ticker] = {"mkk_oid": oid, "name": item.get("kapMemberTitle")}
    return result


def latest_financial_disclosure(session, oid, start_date, end_date):
    payload = {
        "fromDate": start_date.isoformat(), "toDate": end_date.isoformat(),
        "disclosureClass": "FR", "subjectList": [FINANCIAL_REPORT_SUBJECT],
        "mkkMemberOidList": [oid], "inactiveMkkMemberOidList": [],
        "bdkMemberOidList": [], "fromSrc": False, "disclosureIndexList": [],
    }
    data = request_json(session, KAP_DISCLOSURES, method="post", json=payload,
                        headers={**HEADERS, "Content-Type": "application/json"})
    if not isinstance(data, list):
        return None
    reports = [x for x in data if x.get("disclosureIndex") and x.get("disclosureClass") == "FR"]
    if not reports:
        return None
    def key(item):
        try:
            return datetime.strptime(item.get("publishDate", "")[:10], "%d.%m.%Y")
        except ValueError:
            return datetime.min
    return max(reports, key=key)


def normalize_report(session, ticker, company, disclosure):
    index = disclosure["disclosureIndex"]
    response = session.get(KAP_REPORT.format(index), headers={**HEADERS, "Referer": "https://www.kap.org.tr/tr/bildirim-sorgu"}, timeout=35)
    response.raise_for_status()
    rows = extract_statement_rows(response.text)
    facts = {field: pick(rows, aliases) for field, aliases in ALIASES.items()}
    # A report is retained even if some facts are absent; the decision engine blocks incomplete data.
    published = disclosure.get("publishDate")
    period = report_period(disclosure)
    source_url = KAP_REPORT.format(index)
    facts.update({
        "ticker": ticker, "company_name": company.get("name"),
        "source": "KAP public financial report page", "source_url": source_url,
        "disclosure_index": index, "published_at": published,
        "period": period or None, "currency": "KAP presentation currency; see report",
        "statement_rows_count": len(rows),
        "raw_labels": {k: v[0] for k, v in rows.items()},
        "eps": None,
        "data_quality": "PARTIAL" if any(v is None for v in facts.values()) else "PARSED",
        "note": "EPS/TTM EPS deliberately not estimated. Missing line items remain null.",
    })
    return facts


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--output", default="data/fundamentals.json")
    parser.add_argument("--lookback-days", type=int, default=430)
    parser.add_argument("--limit", type=int, default=0, help="Test only first N tickers; 0 means all")
    args = parser.parse_args()
    market_path = Path(args.market)
    market = json.loads(market_path.read_text(encoding="utf-8"))
    market_tickers = {r.get("ticker") for r in market.get("records", []) if r.get("ticker")}
    session = requests.Session()
    session.headers.update(HEADERS)
    print("KAP şirket/OID listesi alınıyor...")
    companies = get_companies(session)
    if len(companies) < 300:
        raise RuntimeError(f"KAP şirket listesi beklenenden küçük: {len(companies)}. Eski fundamentals.json korunacak.")
    tickers = sorted(market_tickers.intersection(companies))
    if args.limit:
        tickers = tickers[:args.limit]
    end_date = date.today()
    start_date = end_date - timedelta(days=args.lookback_days)
    output = {}
    errors = {}
    for i, ticker in enumerate(tickers, 1):
        try:
            disclosure = latest_financial_disclosure(session, companies[ticker]["mkk_oid"], start_date, end_date)
            if disclosure:
                output[ticker] = normalize_report(session, ticker, companies[ticker], disclosure)
            else:
                errors[ticker] = "Son {} günde finansal rapor bildirimi bulunamadı".format(args.lookback_days)
        except Exception as exc:
            errors[ticker] = str(exc)[:300]
        if i % 25 == 0:
            print(f"İlerleme: {i}/{len(tickers)} | raporu bulunan: {len(output)} | hata: {len(errors)}")
        time.sleep(0.35)
    if not output:
        raise RuntimeError("Hiç finansal rapor okunamadı. Eski fundamentals.json korunacak.")
    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": end_date.isoformat(),
        "source": "KAP public website financial report disclosures",
        "source_notice": "Not the contracted KAP Data Distribution API. Figures are parsed from public report pages.",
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
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)
    print(json.dumps({"output": str(out), "universe": len(tickers), "companies": len(output), "errors": len(errors)}, ensure_ascii=False))

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("KAP FINANSAL VERI TOPLAMA BAŞARISIZ:", exc)
        sys.exit(1)

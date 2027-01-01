#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KAP kamuya açık bildirimlerini tarayıcı oturumu üzerinden toplar (data/kap_events.json).
Yalnızca bildirim künyesini sınıflandırır; sözleşme tutarı, sermaye oranı veya temettü UYDURMAZ.
Gereksinim: pip install playwright && playwright install --with-deps chromium"""
from __future__ import annotations
import json, re, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "kap_events.json"
KAP = "https://www.kap.org.tr"
API = KAP + "/tr/api/disclosure/members/byCriteria"
TR = ZoneInfo("Europe/Istanbul")
DAYS_BACK = 3

RULES = [  # sıra önemli: özel kurallar genel kuralların önünde
    ("IS_SONUCU", ("ihale sonucu", "sözleşme feshi", "sözleşmenin feshi", "transfer görüşmelerinin sonuçlanması",
                   "iş ilişkisinin sona ermesi")),
    ("YENI_IS_ILISKISI", ("sözleşme imzalanması", "sözleşme imzalan", "yeni iş ilişkisi", "iş ilişkisi", "ihale", "sipariş")),
    ("BEDELLI_BEDELSIZ_KONTROL", ("sermaye artırımı/azaltımı", "sermaye artırımı", "bedelli", "bedelsiz", "iç kaynaklardan sermaye")),
    ("TEMETTU", ("kâr payı dağıtımı", "kar payı dağıtımı", "kâr payı avansı", "kar payı avansı", "nakit kâr payı", "nakit kar payı")),
    ("GERI_ALIM", ("payların geri alınmasına ilişkin bildirim", "pay geri alım")),
    ("ORTAKLIK_PAY_HAREKETI", ("pay alım satım bildirimi", "ortaklık yapısı")),
    ("YATIRIM_VARLIK", ("maddi duran varlık alımı", "maddi duran varlık satımı", "yatırım kararı")),
    ("FINANSAL_RAPOR", ("finansal rapor", "faaliyet raporu")),
]


def tr_lower(text):
    """Türkçe büyük/küçük harf: 'İ'->'i', 'I'->'ı' (casefold noktalı i sorununu önler)."""
    return str(text or "").replace("İ", "i").replace("I", "ı").lower()


def classify(subject, summary):
    for text in (tr_lower(subject), tr_lower(summary)):  # önce başlık, sonra özet
        for kind, needles in RULES:
            if any(n in text for n in needles):
                return kind
    return "DIGER_KAP"


def parse_date(raw):
    raw = str(raw or "")
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw[:19], fmt).replace(tzinfo=TR).astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    return None


def tickers_of(value):
    if isinstance(value, str):
        return sorted(set(re.findall(r"\b[A-Z0-9]{3,8}\b", value.upper())))
    if isinstance(value, list):
        return sorted({str(x).upper() for x in value if x})
    return []


def normalize(row):
    b = row.get("disclosureBasic") or row.get("basic") or row
    idx = b.get("disclosureIndex") or b.get("disclosureId") or row.get("disclosureIndex")
    if not idx:
        return None
    subject = str(b.get("title") or b.get("subject") or b.get("summary") or "").strip()
    summary = str(b.get("summary") or row.get("summary") or "").strip()
    raw_codes = b.get("stockCode") or b.get("stockCodes") or b.get("relatedStocks") or ""
    published = parse_date(b.get("publishDate") or row.get("publishDate"))
    return {"id": str(idx), "ticker_codes": tickers_of(raw_codes), "company": b.get("companyTitle") or b.get("kapTitle") or "",
            "published_at": published, "subject": subject, "summary": summary, "kind": classify(subject, summary),
            "is_late": bool(b.get("isLate", row.get("isLate", False))),
            "is_correction": bool(b.get("isChanged")),
            "url": f"{KAP}/tr/Bildirim/{idx}", "source": "KAP"}


def fetch(start, end):
    from playwright.sync_api import sync_playwright
    body = {"fromDate": start, "toDate": end, "memberType": "IGS", "mkkMemberOidList": [], "inactiveMkkMemberOidList": [],
            "disclosureClass": "", "subjectList": [], "isLate": "", "mainSector": "", "sector": "", "subSector": "",
            "marketOid": "", "index": "", "bdkReview": "", "bdkMemberOidList": [], "year": "", "term": "", "ruleType": "",
            "period": "", "fromSrc": False, "srcCategory": "", "disclosureIndexList": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(locale="tr-TR")
        page.goto(KAP + "/tr/bildirim-sorgu", wait_until="domcontentloaded", timeout=60000)
        resp = page.evaluate("""async ({url, body}) => {const r = await fetch(url, {method:'POST',
            headers:{'Content-Type':'application/json','Accept':'application/json'}, body: JSON.stringify(body)});
            return {status: r.status, text: await r.text()}}""", {"url": API, "body": body})
        browser.close()
    if resp["status"] != 200:
        raise RuntimeError(f"KAP HTTP {resp['status']}: {resp['text'][:250]}")
    raw = json.loads(resp["text"])
    if isinstance(raw, dict):
        raw = raw.get("disclosureList") or raw.get("data") or raw.get("content") or []
    if not isinstance(raw, list):
        raise RuntimeError("KAP bildirim yanıt şeması beklenenden farklı")
    return raw


def main():
    now = datetime.now(timezone.utc)
    start = (now.astimezone(TR) - timedelta(days=DAYS_BACK)).date().isoformat()
    end = now.astimezone(TR).date().isoformat()
    raw = fetch(start, end)
    events = [x for x in (normalize(z) for z in raw if isinstance(z, dict)) if x]
    if not events:
        raise RuntimeError("KAP sıfır bildirim döndürdü; önceki dosya korunuyor")
    old = {}
    if OUT.exists():
        try:
            old = {x["id"]: x for x in json.loads(OUT.read_text(encoding="utf-8")).get("events", [])}
        except Exception:
            old = {}
    old.update({x["id"]: x for x in events})
    ordered = sorted(old.values(), key=lambda x: x.get("published_at") or "", reverse=True)[:10000]
    payload = {"generated_at": now.isoformat(), "source": "KAP public company disclosure search",
               "source_url": KAP + "/tr/bildirim-sorgu", "window": {"from": start, "to": end}, "status": "OK",
               "count": len(ordered), "new_in_latest_run": len(events), "events": ordered}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(OUT)
    print(json.dumps({"fetched": len(events), "archive": len(ordered), "generated_at": payload["generated_at"]}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("KAP collector failed:", repr(e))
        sys.exit(1)

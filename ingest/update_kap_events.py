#!/usr/bin/env python3
"""Collect public KAP company disclosures through the same-origin browser session.
Only classify public notice metadata; never invent contract amounts, capital ratios or dividends.
"""
from __future__ import annotations
import json, re, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"data"/"kap_events.json"
KAP="https://www.kap.org.tr"
API=KAP+"/tr/api/disclosure/members/byCriteria"

def classify(subject, summary):
    s=(str(subject or "")+" "+str(summary or "")).casefold()
    rules=[
      ("YENI_IS_ILISKISI",("sözleşme imzalanması","sözleşme imzalan","yeni iş ilişkisi","iş ilişkisi","ihale","sipariş")),
      ("IS_SONUCU",("ihale sonucu","sözleşme feshi","transfer görüşmelerinin sonuçlanması","iş ilişkisinin sona ermesi")),
      ("BEDELLI_BEDELSIZ_KONTROL",("sermaye artırımı/azaltımı","sermaye artırımı","bedelli","bedelsiz","iç kaynaklardan sermaye")),
      ("TEMETTU",("kar payı dağıtımı","kâr payı dağıtımı","kar payı avansı","kâr payı avansı","nakit kar payı")),
      ("GERI_ALIM",("payların geri alınmasına ilişkin bildirim","pay geri alım")),
      ("ORTAKLIK_PAY_HAREKETI",("pay alım satım bildirimi","ortaklık yapısı")),
      ("YATIRIM_VARLIK",("maddi duran varlık alımı","maddi duran varlık satımı","yatırım kararı")),
      ("FINANSAL_RAPOR",("finansal rapor","faaliyet raporu")),
    ]
    for kind, needles in rules:
        if any(n in s for n in needles): return kind
    return "DIGER_KAP"
def parse_date(raw):
    raw=str(raw or "")
    for fmt in ("%d.%m.%Y %H:%M:%S","%Y-%m-%dT%H:%M:%S","%Y-%m-%d %H:%M:%S"):
        try:return datetime.strptime(raw[:19],fmt).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:pass
    return raw
def normalize(row):
    b=row.get("disclosureBasic") or row.get("basic") or row
    subject=b.get("title") or b.get("subject") or b.get("summary") or ""
    summary=b.get("summary") or row.get("summary") or ""
    ticker=b.get("stockCode") or b.get("stockCodes") or b.get("relatedStocks") or ""
    if isinstance(ticker,str): tickers=sorted(set(re.findall(r"\\b[A-Z0-9]{3,8}\\b",ticker.upper())))
    elif isinstance(ticker,list): tickers=[str(x).upper() for x in ticker]
    else: tickers=[]
    idx=b.get("disclosureIndex") or b.get("disclosureId") or row.get("disclosureIndex")
    if not idx:return None
    subject=str(subject).strip()
    return {"id":str(idx),"ticker_codes":tickers,"company":b.get("companyTitle") or b.get("kapTitle") or "",
      "published_at":parse_date(b.get("publishDate") or row.get("publishDate")),
      "subject":subject,"summary":str(summary).strip(),"kind":classify(subject,summary),
      "is_late":bool(b.get("isLate",row.get("isLate",False))),
      "is_correction":bool(b.get("isChanged") or b.get("modifyStatus")),
      "url":f"{KAP}/tr/Bildirim/{idx}","source":"KAP"}
def main():
    now=datetime.now(timezone.utc); start=(now-timedelta(days=2)).date().isoformat(); end=now.date().isoformat()
    body={"fromDate":start,"toDate":end,"memberType":"IGS","mkkMemberOidList":[],"inactiveMkkMemberOidList":[],
      "disclosureClass":"","subjectList":[],"isLate":"","mainSector":"","sector":"","subSector":"","marketOid":"",
      "index":"","bdkReview":"","bdkMemberOidList":[],"year":"","term":"","ruleType":"","period":"",
      "fromSrc":False,"srcCategory":"","disclosureIndexList":[]}
    with sync_playwright() as p:
      browser=p.chromium.launch(headless=True)
      page=browser.new_page()
      page.goto(KAP+"/tr/bildirim-sorgu",wait_until="domcontentloaded",timeout=60000)
      response=page.evaluate("""async ({url,body})=>{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','Accept':'application/json'},body:JSON.stringify(body)});return {status:r.status,text:await r.text()}}""",{"url":API,"body":body})
      browser.close()
    if response["status"]!=200: raise RuntimeError(f"KAP HTTP {response['status']}: {response['text'][:250]}")
    raw=json.loads(response["text"])
    if isinstance(raw,dict):
      raw=raw.get("disclosureList") or raw.get("data") or raw.get("content") or []
    if not isinstance(raw,list): raise RuntimeError("KAP bildirim yanıt şeması beklenenden farklı")
    events=[x for x in (normalize(z) for z in raw if isinstance(z,dict)) if x]
    # Preserve the previous successful archive if KAP returns an empty or malformed response.
    if not events: raise RuntimeError("KAP sıfır bildirim döndürdü; önceki dosya korunuyor")
    old={}
    if OUT.exists():
      try: old={x["id"]:x for x in json.loads(OUT.read_text(encoding="utf-8")).get("events",[])}
      except Exception: old={}
    old.update({x["id"]:x for x in events})
    ordered=sorted(old.values(),key=lambda x:x.get("published_at",""),reverse=True)[:10000]
    payload={"generated_at":now.isoformat(),"source":"KAP public company disclosure search","source_url":"https://www.kap.org.tr/tr/bildirim-sorgu",
      "window":{"from":start,"to":end},"status":"OK","count":len(ordered),"new_in_latest_run":len(events),"events":ordered}
    tmp=OUT.with_suffix(".tmp");tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf-8");tmp.replace(OUT)
    print(json.dumps({"fetched":len(events),"archive":len(ordered),"generated_at":payload["generated_at"]},ensure_ascii=False))
if __name__=="__main__":
    try:main()
    except Exception as e:
      print("KAP collector failed:",repr(e));sys.exit(1)

#!/usr/bin/env python3
"""Multi-route BIST quote collector.

Priority:
1) Yahoo Finance 15m candles through yfinance (intraday)
2) Yahoo Finance chart HTTP endpoint (same upstream, independent transport)
3) Stooq daily CSV (independent upstream; EOD fallback only)
4) Preserve last known quote but mark it stale (never call it current).

A delayed quote is never relabelled as live. Every symbol carries its own
source, interval, timestamp, age and fallback status.
"""
import csv, io, json, sys, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import requests
import pandas as pd
import yfinance as yf

ROOT=Path(__file__).resolve().parents[1]
MARKET=ROOT/"data"/"market.json"
BATCH_SIZE=20
HEADERS={"User-Agent":"Mozilla/5.0 BIST-Research/1.0","Accept":"application/json,text/csv,*/*"}
SESSION=requests.Session()
SESSION.headers.update(HEADERS)

def to_utc(value):
    stamp=pd.Timestamp(value)
    if stamp.tzinfo is None: stamp=stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC").to_pydatetime()

def quote_age(stamp,now):
    return max(0,round((now-stamp).total_seconds()/60,1))

def bist_session_open(now):
    local=now.astimezone(ZoneInfo("Europe/Istanbul"))
    return local.weekday()<5 and (local.hour,local.minute)>=(10,0) and (local.hour,local.minute)<(18,10)

def intraday_bar_is_usable(stamp,now):
    age=quote_age(stamp,now)
    if age>45:
        return False
    if bist_session_open(now):
        local_now=now.astimezone(ZoneInfo("Europe/Istanbul")).date()
        local_stamp=stamp.astimezone(ZoneInfo("Europe/Istanbul")).date()
        if local_stamp!=local_now:
            return False
    return True


def valid_price(value):
    try:
        v=float(value)
        return v>0 and pd.notna(v) and v<1_000_000
    except (TypeError,ValueError):
        return False

def frame_for(data,symbol):
    if data is None or data.empty:return None
    if isinstance(data.columns,pd.MultiIndex):
        l0=data.columns.get_level_values(0);l1=data.columns.get_level_values(1)
        if symbol in l0: frame=data[symbol].copy()
        elif symbol in l1: frame=data.xs(symbol,axis=1,level=1).copy()
        else:return None
    else:frame=data.copy()
    if isinstance(frame.columns,pd.MultiIndex):frame.columns=frame.columns.get_level_values(0)
    if "Close" not in frame.columns:return None
    return frame.dropna(subset=["Close"]).sort_index()

def accept_intraday(record,frame,now):
    if frame is None or len(frame)<2:return False
    stamp=to_utc(frame.index[-1]); age=quote_age(stamp,now)
    price=float(frame["Close"].iloc[-1])
    if not valid_price(price) or not intraday_bar_is_usable(stamp,now):return False
    last_day=frame.index[-1].date()
    today=frame[frame.index.date==last_day]
    prev=frame[frame.index.date<last_day]
    if prev.empty:return False
    prev_close=float(prev["Close"].iloc[-1])
    if not valid_price(prev_close):return False
    record["_quote_refreshed"]=True
    record.update({"price":round(price,4),"previous_close":round(prev_close,4),
      "change_pct":round((price/prev_close-1)*100,3),
      "volume":int(pd.to_numeric(today.get("Volume",0),errors="coerce").fillna(0).sum()),
      "as_of":stamp.date().isoformat(),"quote_time":stamp.isoformat(),
      "quote_age_minutes":age,"quote_interval":"15m",
      "quote_source":"Yahoo Finance / yfinance 15m",
      "quote_provider":"Yahoo Finance","quote_transport":"yfinance",
      "quote_status":"DELAYED_INTRADAY","quote_fallback_level":0})
    return True

def yahoo_chart_fallback(ticker,record,now):
    # Same Yahoo upstream, alternate HTTP route: transport redundancy, not
    # independent market-data provenance.
    url=f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}.IS"
    r=SESSION.get(url,params={"range":"5d","interval":"15m","events":"div,splits"},timeout=8)
    r.raise_for_status(); payload=r.json()
    result=payload.get("chart",{}).get("result") or []
    if not result:return False
    item=result[0]; stamps=item.get("timestamp") or []
    q=(item.get("indicators",{}).get("quote") or [{}])[0]
    closes=q.get("close") or []; volumes=q.get("volume") or []
    valid=[i for i,x in enumerate(closes) if valid_price(x)]
    if len(valid)<2:return False
    ix=valid[-1]; stamp=datetime.fromtimestamp(stamps[ix],timezone.utc)
    age=quote_age(stamp,now)
    if not intraday_bar_is_usable(stamp,now):return False
    prior=[i for i in valid if datetime.fromtimestamp(stamps[i],timezone.utc).date()<stamp.date()]
    if not prior:return False
    prev=float(closes[prior[-1]]); price=float(closes[ix])
    if not valid_price(prev):return False
    dayvol=sum(int(v or 0) for i,v in enumerate(volumes) if i<len(stamps) and datetime.fromtimestamp(stamps[i],timezone.utc).date()==stamp.date())
    record["_quote_refreshed"]=True
    record.update({"price":round(price,4),"previous_close":round(prev,4),
      "change_pct":round((price/prev-1)*100,3),"volume":dayvol,
      "as_of":stamp.date().isoformat(),"quote_time":stamp.isoformat(),
      "quote_age_minutes":age,"quote_interval":"15m",
      "quote_source":"Yahoo Finance chart HTTP 15m","quote_provider":"Yahoo Finance",
      "quote_transport":"chart_http_fallback","quote_status":"DELAYED_INTRADAY",
      "quote_fallback_level":1})
    return True

def stooq_daily_fallback(ticker,record,now):
    # Stooq is attempted as a separate upstream. Some BIST symbols may not
    # be listed; unsupported symbols are simply reported as uncovered.
    symbol=ticker.lower()+".tr"
    url="https://stooq.com/q/d/l/"
    r=SESSION.get(url,params={"s":symbol,"i":"d"},timeout=20)
    r.raise_for_status()
    rows=list(csv.DictReader(io.StringIO(r.text)))
    rows=[x for x in rows if x.get("Date") and valid_price(x.get("Close"))]
    if len(rows)<2:return False
    row=rows[-1]; prev=rows[-2]
    stamp=datetime.strptime(row["Date"],"%Y-%m-%d").replace(tzinfo=timezone.utc)
    price=float(row["Close"]); previous=float(prev["Close"])
    if not valid_price(previous):return False
    record["_quote_refreshed"]=True
    record.update({"price":round(price,4),"previous_close":round(previous,4),
      "change_pct":round((price/previous-1)*100,3),"volume":int(float(row.get("Volume") or 0)),
      "as_of":row["Date"],"quote_time":stamp.isoformat(),"quote_age_minutes":quote_age(stamp,now),
      "quote_interval":"1d","quote_source":"Stooq daily CSV fallback",
      "quote_provider":"Stooq","quote_transport":"csv","quote_status":"DELAYED_EOD_FALLBACK",
      "quote_fallback_level":2})
    return True

def main():
    payload=json.loads(MARKET.read_text(encoding="utf-8"))
    records=payload.get("records",[])
    if len(records)<200:raise RuntimeError(f"Market evreni eksik: {len(records)}")
    by={x["ticker"]:x for x in records if x.get("ticker")}
    for rec in by.values(): rec["_quote_refreshed"]=False
    tickers=sorted(by); now=datetime.now(timezone.utc)
    counts={"yfinance_15m":0,"yahoo_http_15m":0,"stooq_1d":0,"stale_preserved":0}
    errors=[]
    # Primary 15-minute source in batches.
    for start in range(0,len(tickers),BATCH_SIZE):
        batch=tickers[start:start+BATCH_SIZE]; symbols=[t+".IS" for t in batch]
        try:
            raw=yf.download(tickers=symbols,period="5d",interval="15m",group_by="ticker",
              auto_adjust=True,actions=False,progress=False,threads=False,timeout=45,prepost=False)
            for ticker,symbol in zip(batch,symbols):
                try:
                    if accept_intraday(by[ticker],frame_for(raw,symbol),now):
                        counts["yfinance_15m"]+=1
                except Exception as exc: print("primary",ticker,str(exc)[:100])
        except Exception as exc: print("primary batch",start,str(exc)[:180])
        time.sleep(.7)
    # Second route for only missing symbols. This is transport fallback within
    # the same Yahoo provider; explicitly labelled as such.
    missing=[t for t in tickers if not by[t].get("_quote_refreshed")]
    def run_fallback(fn,ticker,label):
        try: return ticker, bool(fn(ticker,by[ticker],now)), None
        except Exception as exc: return ticker, False, str(exc)[:120]
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures=[pool.submit(run_fallback,yahoo_chart_fallback,t,"Yahoo HTTP") for t in missing]
        for future in as_completed(futures):
            ticker,ok,error=future.result()
            if ok: counts["yahoo_http_15m"]+=1
            elif error: print("Yahoo HTTP fallback",ticker,error)
    # Independent provider fallback: end-of-day quotes where available.
    missing=[t for t in tickers if not by[t].get("_quote_refreshed")]
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures=[pool.submit(run_fallback,stooq_daily_fallback,t,"Stooq") for t in missing]
        for future in as_completed(futures):
            ticker,ok,error=future.result()
            if ok: counts["stooq_1d"]+=1
            elif error: print("Stooq fallback",ticker,error)
    for ticker in tickers:
        rec=by[ticker]
        if rec.get("_quote_refreshed"): continue
        counts["stale_preserved"]+=1
        rec["quote_status"]="STALE_LAST_KNOWN"
        rec["quote_source"]=rec.get("quote_source") or "Önceki kayıt (yenilenemedi)"
        rec["quote_age_minutes"]=quote_age(to_utc(rec["quote_time"]),now) if rec.get("quote_time") else None
        errors.append(ticker)
    updated=counts["yfinance_15m"]+counts["yahoo_http_15m"]+counts["stooq_1d"]
    for rec in records: rec.pop("_quote_refreshed",None)
    payload.update({"quote_generated_at":now.isoformat(),"quote_interval":"mixed",
      "quote_source":"Multi-provider: Yahoo Finance 15m + Stooq daily fallback",
      "quote_provider_counts":counts,"quote_updated_count":updated,
      "quote_missing_count":counts["stale_preserved"],"quote_missing_tickers":errors,
      "market_data_status":"MULTI_PROVIDER_DELAYED",
      "quote_status":"MULTI_PROVIDER_PARTIAL" if counts["stale_preserved"] else "MULTI_PROVIDER_OK",
      "quote_note":"Her sembol kendi quote_source, quote_interval, quote_time ve quote_age_minutes alanlarıyla değerlendirilmelidir. Yahoo HTTP rotası aynı upstream'dir; Stooq günlük bağımsız yedektir. Stale kayıt güncel kabul edilmez."})
    tmp=MARKET.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
    tmp.replace(MARKET)
    print(json.dumps({"updated":updated,"counts":counts,"stale":len(errors)},ensure_ascii=False))

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("MULTI PROVIDER QUOTE UPDATE FAILED:",str(exc)[:500]);sys.exit(1)

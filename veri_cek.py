#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIST veri motoru.  python ingest/veri_cek.py --mode full|quotes
full   : 2 yıllık günlük mumlar, bedelsiz/bölünme düzeltmesi, göstergeler -> market.json + history.json
quotes : yalnızca son fiyat (Yahoo ~15 dk gecikmeli) -> market.json"""
import argparse, json, math, re, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
MARKET, HISTORY = DATA / "market.json", DATA / "history.json"
KAP = "https://www.kap.org.tr/tr/api/company/items/IGS/A"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}.IS"
LO, HI = 0.86, 1.16  # BIST günlük limiti %10; bunun dışındaki kırılım = bedelsiz/bölünme
KEEP, MIN_FRESH, WORKERS = 400, 200, 8

S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                  "Accept": "application/json,*/*"})


class Yok(Exception):
    """Yahoo'da bu kod yok (fon, varlık kiralama vb.)"""


def jread(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return d


def jwrite(p, o):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(".tmp")
    t.write_text(json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    t.replace(p)


def f(x, n=4):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, n) if math.isfinite(x) else None


def codes(x):
    out = set()
    if isinstance(x, dict):
        for k, v in x.items():
            if str(k).lower().replace("_", "") in {"stockcode", "ticker", "symbol", "code"} and isinstance(v, str):
                out |= {c for c in re.split(r"[,;/\s]+", v.upper()) if re.fullmatch(r"[A-Z0-9]{3,8}", c)}
            out |= codes(v)
    elif isinstance(x, list):
        for v in x:
            out |= codes(v)
    return out


def universe():
    try:
        r = S.get(KAP, timeout=(15, 45))
        r.raise_for_status()
        c = sorted(codes(r.json()))
        if len(c) >= 300:
            return c
    except Exception as e:
        print("KAP hatası:", str(e)[:120])
    old = sorted(x["ticker"] for x in jread(MARKET, {}).get("records", []))
    if len(old) < 300:
        raise RuntimeError("Hisse evreni alınamadı")
    print("Önceki liste kullanılıyor:", len(old))
    return old


def yahoo(t, rng):
    err = None
    for i in range(3):
        try:
            r = S.get(YAHOO.format(t), params={"range": rng, "interval": "1d"}, timeout=(15, 40))
            if r.status_code == 404:
                raise Yok()
            r.raise_for_status()
            res = (r.json().get("chart") or {}).get("result")
            if not res:
                raise Yok()
            return res[0]
        except Yok:
            raise
        except Exception as e:
            err = e
            time.sleep(1 + i)
    raise RuntimeError(str(err)[:120])


def candles(item):
    ts = item.get("timestamp") or []
    q = ((item.get("indicators") or {}).get("quote") or [{}])[0]
    a = [q.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
    out = {}
    for i, t in enumerate(ts):
        try:
            o, h, l, c = (float(a[k][i]) for k in range(4))
        except (TypeError, ValueError, IndexError):
            continue
        if not all(map(math.isfinite, (o, h, l, c))) or min(o, h, l, c) <= 0 or h < l:
            continue
        v = a[4][i] if i < len(a[4]) and a[4][i] is not None else 0
        day = (t + 10800) // 86400 * 86400  # İstanbul gününe oturt
        out[day] = [day, o, h, l, c, float(v)]
    return [out[k] for k in sorted(out)]


def live(c, meta):
    px, pt = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if not c or not px or not pt or px <= 0:
        return
    if c[-1][0] == (pt + 10800) // 86400 * 86400:
        c[-1][4], c[-1][2], c[-1][3] = px, max(c[-1][2], px), min(c[-1][3], px)


def adjust(c):
    """Günlük değişim limit dışındaysa (bedelsiz/bölünme) geçmiş fiyatları geriye doğru düzeltir."""
    fac, ev, out = 1.0, [], [None] * len(c)
    for i in range(len(c) - 1, -1, -1):
        if i < len(c) - 1:
            r = c[i + 1][4] / c[i][4]
            if r < LO or r > HI:
                fac *= r
                ev.append([c[i + 1][0], round(r, 4)])
        t, o, h, l, cl, v = c[i]
        out[i] = [t, o * fac, h * fac, l * fac, cl * fac, v / fac if v else v]
    return out, ev


def ind(c):
    d = pd.DataFrame(c, columns=list("tohlcv"))
    cl, hi, lo, vo = d.c, d.h, d.l, d.v
    p, pv = float(cl.iloc[-1]), float(cl.iloc[-2])
    dl = cl.diff()
    ag = dl.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().iloc[-1]
    al = (-dl.clip(upper=0)).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().iloc[-1]
    rsi = None if pd.isna(ag) or pd.isna(al) else (100 if al == 0 and ag > 0 else 50 if al == 0 else 100 - 100 / (1 + ag / al))
    mc = cl.ewm(span=12, adjust=False).mean() - cl.ewm(span=26, adjust=False).mean()
    sg = mc.ewm(span=9, adjust=False).mean()
    tr = pd.concat([hi - lo, (hi - cl.shift()).abs(), (lo - cl.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().iloc[-1]
    mid, sd = cl.rolling(20).mean(), cl.rolling(20).std(ddof=0)
    ma = lambda k: cl.tail(k).mean() if len(cl) >= k else None
    pf = lambda k: (p / cl.iloc[-k - 1] - 1) * 100 if len(cl) > k else None
    va = vo.tail(20).mean() if len(vo) >= 20 else None
    h52, l52 = hi.tail(252).max(), lo.tail(252).min()
    vol = cl.pct_change().tail(20).std() * math.sqrt(252) * 100 if len(cl) > 21 else None
    big = len(cl) >= 35
    return {
        "price": f(p), "previous_close": f(pv), "change_pct": f((p / pv - 1) * 100, 3),
        "volume": int(vo.iloc[-1]) if vo.iloc[-1] == vo.iloc[-1] else None,
        "avg_volume20": int(va) if va is not None and va == va else None,
        "rsi": f(rsi, 2), "macd": f(mc.iloc[-1]) if len(cl) >= 26 else None,
        "macd_signal": f(sg.iloc[-1]) if big else None, "macd_histogram": f(mc.iloc[-1] - sg.iloc[-1]) if big else None,
        "ma20": f(ma(20)), "ma50": f(ma(50)), "ma100": f(ma(100)), "ma200": f(ma(200)),
        "atr14": f(atr), "atr_pct": f(atr / p * 100, 3) if f(atr) is not None else None,
        "bb_upper": f((mid + 2 * sd).iloc[-1]), "bb_middle": f(mid.iloc[-1]), "bb_lower": f((mid - 2 * sd).iloc[-1]),
        "return_20d_pct": f(pf(20), 2), "return_60d_pct": f(pf(60), 2), "return_120d_pct": f(pf(120), 2),
        "volatility20_annualized_pct": f(vol, 2), "high252": f(h52), "low252": f(l52),
        "drawdown252_pct": f((p / h52 - 1) * 100, 2), "history_days": len(cl),
    }


def one(t):
    item = yahoo(t, "2y")
    c = candles(item)
    live(c, item.get("meta") or {})
    if len(c) < 35:
        raise Yok()
    adj, ev = adjust(c)
    r = ind(adj)
    w = []
    if len(adj) < 200: w.append("KISA_GECMIS")
    if ev: w.append("BOLUNME_DUZELTILDI")
    if not r["avg_volume20"]: w.append("HACIM_YOK")
    if not r["atr14"]: w.append("SABIT_FIYAT")
    pt = (item.get("meta") or {}).get("regularMarketTime")
    r.update(ticker=t, as_of=datetime.fromtimestamp(adj[-1][0], timezone.utc).date().isoformat(),
             quote_time=datetime.fromtimestamp(pt, timezone.utc).isoformat() if pt else None,
             events=ev, warnings=w)
    return r, [[x[0], f(x[1]), f(x[2]), f(x[3]), f(x[4]), int(x[5] or 0)] for x in adj[-KEEP:]]


def full():
    cs = universe()
    old = {r["ticker"]: r for r in jread(MARKET, {}).get("records", [])}
    oldh = jread(HISTORY, {}).get("records", {})
    recs, hist, errs, noy = {}, {}, {}, []
    with ThreadPoolExecutor(WORKERS) as ex:
        fs = {ex.submit(one, t): t for t in cs}
        for n, fu in enumerate(as_completed(fs), 1):
            t = fs[fu]
            try:
                recs[t], hist[t] = fu.result()
            except Yok:
                noy.append(t)
            except Exception as e:
                errs[t] = str(e)[:150]
                if t in old and t in oldh:
                    r = dict(old[t])
                    r["stale"] = True
                    r["warnings"] = sorted(set(r.get("warnings", [])) | {"ESKI_KAYIT"})
                    recs[t], hist[t] = r, oldh[t]
            if n % 100 == 0:
                print(f"{n}/{len(cs)} | kayıt {len(recs)}", flush=True)
    fresh = sum(1 for r in recs.values() if not r.get("stale"))
    if fresh < MIN_FRESH:
        raise RuntimeError(f"Yeni veri {fresh} hisse (alt sınır {MIN_FRESH}); dosyalar değiştirilmedi.")
    now = datetime.now(timezone.utc).isoformat()
    jwrite(HISTORY, {"generated_at": now, "candle_format": ["t", "o", "h", "l", "c", "v"], "records": hist})
    jwrite(MARKET, {
        "schema_version": 4, "generated_at": now, "quote_generated_at": now,
        "price_source": "Yahoo Finance Chart HTTP (~15 dk gecikmeli)",
        "price_adjustment": f"Günlük değişimi %{round((1 - LO) * 100)} altı/%{round((HI - 1) * 100)} üstü olan günlerde bedelsiz/bölünme düzeltmesi uygulanır",
        "universe_count": len(cs), "no_yahoo_count": len(noy), "received_count": len(recs),
        "fresh_count": fresh, "stale_count": len(recs) - fresh,
        "missing_count": len(cs) - len(noy) - len(recs),
        "records": [recs[t] for t in sorted(recs)], "errors": errs,
    })
    print(f"Bitti | evren {len(cs)} | yeni {fresh} | eski {len(recs) - fresh} | Yahoo'da yok {len(noy)} | hata {len(errs)}")


def quotes():
    m = jread(MARKET, {})
    recs = m.get("records") or []
    if len(recs) < MIN_FRESH:
        raise RuntimeError("Önce tam veri çalışmalı (market.json yok).")
    upd = 0

    def q(r):
        meta = yahoo(r["ticker"], "1d").get("meta") or {}
        px, pt = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
        pc = meta.get("chartPreviousClose") or meta.get("previousClose")
        if not px or not pt or px <= 0:
            raise RuntimeError("fiyat yok")
        return px, pt, pc, meta.get("regularMarketVolume")

    with ThreadPoolExecutor(WORKERS) as ex:
        fs = {ex.submit(q, r): r for r in recs if not r.get("stale")}
        for fu in as_completed(fs):
            r = fs[fu]
            try:
                px, pt, pc, vol = fu.result()
            except Exception:
                continue
            r["price"] = f(px)
            if pc and pc > 0:
                r["previous_close"], r["change_pct"] = f(pc), f((px / pc - 1) * 100, 3)
            if vol is not None:
                r["volume"] = int(vol)
            r["quote_time"] = datetime.fromtimestamp(pt, timezone.utc).isoformat()
            upd += 1
    if upd < 50:
        raise RuntimeError(f"Yalnızca {upd} fiyat güncellendi; dosya korunuyor.")
    m["quote_generated_at"] = datetime.now(timezone.utc).isoformat()
    m["quote_updated_count"] = upd
    jwrite(MARKET, m)
    print("Fiyat güncellendi:", upd)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="full", choices=["full", "quotes"])
    a = ap.parse_args()
    try:
        full() if a.mode == "full" else quotes()
    except Exception as e:
        print("VERİ GÜNCELLEME BAŞARISIZ:", str(e)[:400])
        sys.exit(1)

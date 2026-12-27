#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""İş Yatırım MaliTablo bilanço toplayıcı -> data/fundamentals.json
Tutarlar dönem başından beri KÜMÜLATİFTİR (ör. 9 aylık); yıllıklandırma engine.py'de yapılır."""
import json, math, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
MARKET, OUT = ROOT / "data" / "market.json", ROOT / "data" / "fundamentals.json"
CARD = "https://www.isyatirim.com.tr/tr-tr/analiz/hisse/Sayfalar/sirket-karti.aspx"
API = "https://www.isyatirim.com.tr/_layouts/15/IsYatirim.Website/Common/Data.aspx/MaliTablo"
LEGACY = {"1": "XI_29", "2": "UFRS", "3": "UFRS_K"}
FIELDS = ("net_income", "equity", "total_assets", "operating_cash_flow", "capex",
          "short_term_debt", "long_term_debt", "cash", "paid_in_capital")
NI = ["donemnetkarizarari", "donemnetkarzarari", "donemnetkari", "donemnetkar", "netdonemkari",
      "donemkarizarari", "donemkarzarari", "netincome", "profitfortheperiod"]
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                  "Accept-Language": "tr-TR,tr;q=0.9", "Referer": "https://www.isyatirim.com.tr/"})


def norm(s):
    t = str(s or "").lower().translate(str.maketrans("ışğüöçâîû", "isguocaiu"))
    return re.sub(r"[^a-z0-9]", "", t)


def num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        s = str(v).strip().replace(" ", "")
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
        elif "," in s:
            s = s.replace(",", ".")
        try:
            x = float(s)
        except ValueError:
            return None
    return x if math.isfinite(x) else None


def get(url, params=None):
    err = None
    for i in range(3):
        try:
            r = S.get(url, params=params, timeout=(10, 25))
            if r.status_code in (429, 500, 502, 503, 504):
                raise RuntimeError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r
        except Exception as e:
            err = e
            time.sleep(1 + i)
    raise RuntimeError(f"istek başarısız: {err}")


def periods_groups(t):
    soup = BeautifulSoup(get(CARD, {"hisse": t}).text, "html.parser")
    ps, gs = soup.find("select", id="ddlMaliTabloFirst"), soup.find("select", id="ddlMaliTabloGroup")
    if ps is None or gs is None:
        raise RuntimeError("dönem/grup listesi yok")
    per = []
    for o in ps.find_all("option"):
        m = re.search(r"(20\d{2})\s*/\s*(\d{1,2})", (o.get("value") or "") + " " + o.get_text(" ", strip=True))
        if m and (m.group(1), m.group(2)) not in per:
            per.append((m.group(1), m.group(2)))
    grp = []
    for o in gs.find_all("option"):
        v = LEGACY.get(str(o.get("value") or "").strip(), str(o.get("value") or "").strip())
        if v and v.lower() not in {"select", "seciniz"} and v not in grp:
            grp.append(v)
    if len(per) < 4 or not grp:
        raise RuntimeError("yetersiz dönem/grup")
    return per[:4], grp


def has(n, *w):
    return all(x in n for x in w)


DBG = {}


def extract(rows):
    best, sec = {}, None

    def put(k, p, v):
        if k not in best or p < best[k][0]:
            best[k] = (p, v)

    for r in rows:
        n, e = norm(r.get("itemDescTr")), norm(r.get("itemDescEng"))
        if (has(n, "kisavadeli", "yukumluluk") and len(n) < 40) or e in ("currentliabilities", "totalcurrentliabilities"): sec = "st"
        elif (has(n, "uzunvadeli", "yukumluluk") and len(n) < 40) or e in ("noncurrentliabilities", "totalnoncurrentliabilities"): sec = "lt"
        elif n in ("ozkaynaklar", "toplamozkaynaklar"): sec = "eq"
        v = num(r.get("value1"))
        if v is None:
            continue
        if n.startswith("nakitvenakit") or e.startswith("cashandcash"): put("cash", 0, v)
        if n in ("toplamvarliklar", "toplamaktifler", "varliklartoplami") or e == "totalassets": put("total_assets", 0, v)
        if n in ("ozkaynaklar", "toplamozkaynaklar") or e in ("totalequity", "totalshareholdersequity"): put("equity", 0, v)
        if n in ("odenmissermaye", "sermaye") or e == "paidincapital": put("paid_in_capital", 0, v)
        for i, a in enumerate(NI):
            if n == a or e == a: put("net_income", i, v)
        if has(n, "donem", "kar") and not any(x in n for x in ("vergi", "oncesi", "dagitim", "azinlik", "kontrol", "ortaklik", "faaliyet", "diger", "kapsamli")):
            put("net_income", 20, v)
        if n.startswith("isletmefaaliyetlerinden") or e.startswith("cashflowsfromoperating"): put("operating_cash_flow", 0, v)
        elif has(n, "isletmefaaliyet", "nakit") or (has(n, "faaliyetlerden", "nakit", "akis") and not any(x in n for x in ("yatirim", "finansman"))): put("operating_cash_flow", 5, v)
        if "duranvarlik" in n and "alim" in n:
            put("capex", 0 if ("maddi" in n and "olmayan" not in n) else 1, abs(v))
        if "finansalborc" in n or "borclanma" in n:
            exact = n in ("finansalborclar", "kisavadelifinansalborclar", "uzunvadelifinansalborclar")
            if sec == "st" or n.startswith("kisavadeli"): put("short_term_debt", 0 if exact else 3, v)
            if sec == "lt" or n.startswith("uzunvadeli"): put("long_term_debt", 0 if exact else 3, v)
    return {k: best[k][1] if k in best else None for k in FIELDS}


def collect(t):
    per, grp = periods_groups(t)
    cands, errs = [], []
    for g in grp:
        try:
            prm = {"companyCode": t, "exchange": "TRY", "financialGroup": g}
            for i, (y, p) in enumerate(per, 1):
                prm[f"year{i}"], prm[f"period{i}"] = y, p
            rows = (get(API, prm).json() or {}).get("value")
            if not isinstance(rows, list) or not rows:
                raise RuntimeError("boş")
            x = extract(rows)
            x["_rows"] = rows
            zero = []
            if x["total_assets"] is not None:  # satır hiç yoksa borç yok say, işaretle
                for k in ("short_term_debt", "long_term_debt"):
                    if x[k] is None:
                        x[k] = 0.0
                        zero.append(k)
            miss = [k for k in FIELDS if x[k] is None]
            if miss:  # eşleşmeyen kalemler için teşhis: aday satır adları
                kw = ("kar", "zarar", "nakit", "borc", "alim", "sermaye")
                x["debug_rows"] = sorted({str(r.get("itemDescTr"))[:60] for r in rows
                                          if any(k in norm(r.get("itemDescTr")) for k in kw)})[:25]
            x.update(period=f"{per[0][0]}/{per[0][1]}", period_months=int(per[0][1]), financial_group=g,
                     debt_assumed_zero=zero, missing_fields=miss, data_status="OK" if not miss else "PARTIAL",
                     source="Is Yatirim Mali Tablo API", collected_at=datetime.now(timezone.utc).isoformat())
            cands.append(x)
        except Exception as e:
            errs.append(f"{g}: {str(e)[:80]}")
    if not cands:
        raise RuntimeError(" | ".join(errs))
    bst = min(cands, key=lambda c: len(c["missing_fields"]))
    rows = bst.pop("_rows", [])
    for c in cands:
        c.pop("_rows", None)
    if len(DBG) < 2:
        DBG[t] = (bst["financial_group"], [(r.get("itemCode"), r.get("itemDescTr"), r.get("value1")) for r in rows])
    return bst


def main():
    mk = json.loads(MARKET.read_text(encoding="utf-8")) if MARKET.exists() else {}
    ts = sorted({r["ticker"] for r in mk.get("records", []) if r.get("ticker")})
    if not ts:
        sys.exit("HATA: önce veri_cek.py çalışmalı (market.json yok).")
    old = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text(encoding="utf-8")).get("companies", {})
        except Exception:
            pass
    comp, errs = dict(old), {}
    with ThreadPoolExecutor(4) as ex:
        fs = {ex.submit(collect, t): t for t in ts}
        for n, fu in enumerate(as_completed(fs), 1):
            t = fs[fu]
            try:
                comp[t] = fu.result()
            except Exception as e:
                errs[t] = str(e)[:150]
                if t in comp:
                    comp[t] = {**comp[t], "data_status": "STALE_PRESERVED"}
            if n % 50 == 0:
                print(f"{n}/{len(ts)} | tam {sum(1 for c in comp.values() if c.get('data_status') == 'OK')} | kısmi {sum(1 for c in comp.values() if c.get('data_status') == 'PARTIAL')} | hata {len(errs)}", flush=True)
    ok = sum(1 for c in comp.values() if c.get("data_status") == "OK")
    got = sum(1 for c in comp.values() if c.get("data_status") in ("OK", "PARTIAL"))
    eks = {k: sum(1 for c in comp.values() if c.get(k) is None) for k in FIELDS}
    print("EKSİK ALAN SAYILARI:", eks)
    kw = ("kar", "borc", "nakit", "sermaye", "ozkaynak", "varlik", "faaliyet", "yukumluluk", "alim")
    for t, (g, rr) in DBG.items():
        print(f"--- ÖRNEK {t} grup={g} (anahtar kelimeli satırlar) ---")
        for code, name, val in [x for x in rr if x[2] not in (None, "") and any(k in norm(x[1]) for k in kw)][:90]:
            print(f"{code} | {name} | {val}")
    if got < 30:
        sys.exit(f"HATA: yalnızca {got} şirketin bilançosu okunabildi; dosya yazılmadı.")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps({"as_of": datetime.now(timezone.utc).isoformat(), "source": "Is Yatirim Mali Tablo API",
                               "companies": comp, "errors": errs,
                               "coverage": {"requested": len(ts), "complete": ok, "partial": got - ok, "errors": len(errs)}},
                              ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    os.replace(tmp, OUT)
    print(f"Bitti | istenen {len(ts)} | tam {ok} | kısmi {got - ok} | hata {len(errs)}")


if __name__ == "__main__":
    main()

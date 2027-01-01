#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""İş Yatırım MaliTablo bilanço toplayıcı (itemCode tabanlı, 12 aylık TTM).
Çıktı: data/fundamentals.json  (engine.py 3.1 ile uyumlu)
Kullanım: python ingest/temel_veri.py [--limit N] [--only THYAO,ASELS] [--workers 4]"""
import argparse, json, math, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
API = "https://www.isyatirim.com.tr/_layouts/15/IsYatirim.Website/Common/Data.aspx/MaliTablo"
SOURCE = "Is Yatirim Mali Tablo API"
GROUPS = ("XI_29", "UFRS_K", "UFRS")
STOCK = {"total_assets": "1BL", "cash": "1AA", "short_term_debt": "2AA", "long_term_debt": "2BA",
         "paid_in_capital": "2OA", "equity": "2O"}
FLOW = {"net_income": "3Z", "operating_cash_flow": "4C", "capex": "4CAI"}
FIELDS = tuple(STOCK) + tuple(FLOW)
FIN_REQUIRED = ("total_assets", "equity", "net_income")
NAME_FALLBACK = {
    "total_assets": ("toplamvarliklar", "toplamaktifler"),
    "equity": ("toplamozkaynaklar", "ozkaynaklar", "anaortakligaaitozkaynaklar"),
    "net_income": ("anaortaklikpaylari", "donemnetkarizarari", "donemnetkarzarari", "donemnetkari", "netdonemkari"),
}
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                  "Accept": "application/json,*/*", "Accept-Language": "tr-TR,tr;q=0.9",
                  "Referer": "https://www.isyatirim.com.tr/"})


def norm(s):
    t = str(s or "").lower().replace("i\u0307", "i")
    t = t.translate(str.maketrans("ışğüöçâîû", "isguocaiu"))
    return re.sub(r"[^a-z0-9]", "", t)


def num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(str(v).strip())
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def quarter_candidates(today, n=3, lag_days=25):
    ends = []
    for y in (today.year, today.year - 1, today.year - 2):
        for m in (12, 9, 6, 3):
            last = date(y + (m == 12), (m % 12) + 1, 1) - timedelta(days=1)
            if last <= today - timedelta(days=lag_days):
                ends.append((y, m))
    return ends[:n]


def table_from_rows(rows):
    table, names = {}, []
    for r in rows:
        vals = [num(r.get("value%d" % i)) for i in (1, 2, 3, 4)]
        code = str(r.get("itemCode") or "").strip()
        if code:
            table[code] = vals
        names.append((norm(r.get("itemDescTr")), vals))
    return table, names


def ttm(vals, months, has_prior_fy):
    cur, fy, pcur = vals[0], vals[1], vals[2]
    if cur is None:
        return None, None
    if months == 12:
        return cur, "FY"
    if has_prior_fy and fy is not None and pcur is not None:
        return cur + fy - pcur, "TTM"
    return cur * 12.0 / months, "ANNUALIZED"


def find_by_name(names, include, exclude=()):
    best = None
    for nm, vals in names:
        if vals[0] is None or vals[0] == 0:
            continue
        if any(x in nm for x in include) and not any(x in nm for x in exclude):
            if best is None or abs(vals[0]) > abs(best):
                best = vals[0]
    return best


def extract(rows, months):
    table, names = table_from_rows(rows)
    desc = {str(r.get("itemCode") or "").strip(): norm(r.get("itemDescTr")) for r in rows if r.get("itemCode")}
    bank = "1BL" not in table
    out = {k: None for k in FIELDS}
    for k, code in STOCK.items():
        if code in table:
            out[k] = table[code][0]
    if bank:
        for k in ("cash", "short_term_debt", "long_term_debt"):
            out[k] = None
        if "sermaye" not in desc.get("2OA", ""):
            out["paid_in_capital"] = None
        if "ozkaynak" not in desc.get("2O", ""):
            out["equity"] = None
    has_prior = (table.get("1BL") or table.get("2O") or [None, None])[1] not in (None, 0)
    bases = []
    for k, code in FLOW.items():
        if bank and k != "net_income":
            continue
        if code in table:
            v, b = ttm(table[code], months, has_prior)
            out[k] = abs(v) if (k == "capex" and v is not None) else v
            if b:
                bases.append(b)
    for k, keys in NAME_FALLBACK.items():
        if out[k] is None:
            for nm, vals in names:
                if nm in keys and vals[0] is not None:
                    if k == "net_income":
                        out[k], b = ttm(vals, months, has_prior)
                        if b:
                            bases.append(b)
                    else:
                        out[k] = vals[0]
                    break
    if out["total_assets"] in (None, 0):
        out["total_assets"] = find_by_name(names, ("varliklartoplami", "toplamvarlik", "toplamaktif", "aktiftoplami"),
                                           ("donen", "duran", "maddi", "finansal", "ticari"))
    if out["paid_in_capital"] in (None, 0):
        out["paid_in_capital"] = find_by_name(names, ("odenmissermaye",), ("cikarilmis",)) or out["paid_in_capital"]
    basis = "ANNUALIZED" if "ANNUALIZED" in bases else ("TTM" if "TTM" in bases else ("FY" if bases else None))
    return out, basis, table


def build_record(values, basis, group, y, m, table):
    is_fin = group != "XI_29" and "1BL" not in table
    need = FIN_REQUIRED if is_fin else FIELDS
    miss = [k for k in need if values.get(k) is None]
    rec = dict(values)
    rec.update(eps=None, period="%d/%d" % (y, m), period_label="%d/%d" % (y, m), period_months=m,
               flow_basis=basis, financial_group=group, is_financial=is_fin, source=SOURCE,
               collected_at=datetime.now(timezone.utc).isoformat(), missing_fields=miss,
               quality_missing_fields=miss, quality_data_complete=not miss,
               data_status="OK" if not miss else "PARTIAL", api_row_count=len(table))
    return rec


def get_rows(t, group, y, m):
    prm = {"companyCode": t, "exchange": "TRY", "financialGroup": group,
           "year1": y, "period1": m, "year2": y - 1, "period2": 12,
           "year3": y - 1, "period3": m, "year4": y - 2, "period4": 12}
    err = None
    for i in range(3):
        try:
            r = S.get(API, params=prm, timeout=(10, 30))
            if r.status_code in (429, 500, 502, 503, 504):
                raise RuntimeError("HTTP %d" % r.status_code)
            r.raise_for_status()
            rows = (r.json() or {}).get("value")
            return rows if isinstance(rows, list) else []
        except Exception as e:
            err = e
            time.sleep(1 + i)
    raise RuntimeError("istek basarisiz: %s" % str(err)[:100])


def collect(t, today=None):
    today = today or date.today()
    errs = []
    for (y, m) in quarter_candidates(today):
        best = None
        for gi, g in enumerate(GROUPS):
            try:
                rows = get_rows(t, g, y, m)
            except Exception as e:
                errs.append("%s %d/%d: %s" % (g, y, m, str(e)[:60]))
                continue
            if not rows:
                continue
            vals, basis, table = extract(rows, m)
            if vals["total_assets"] in (None, 0):
                continue
            rec = build_record(vals, basis, g, y, m, table)
            score = (-len(rec["missing_fields"]), -gi)
            if best is None or score > best[0]:
                best = (score, rec)
            if not rec["missing_fields"]:
                break
        if best:
            return best[1]
    raise RuntimeError("bilanco bulunamadi " + " | ".join(errs[:3]))


def jread(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default=str(ROOT / "data" / "market.json"))
    ap.add_argument("--output", default=str(ROOT / "data" / "fundamentals.json"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--checkpoint", type=int, default=25)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    recs = jread(a.market, {}).get("records", [])
    tickers = sorted({r["ticker"] for r in recs if isinstance(r, dict) and r.get("ticker")})
    if a.only:
        tickers = [t for t in a.only.upper().split(",") if t]
    if a.limit > 0:
        tickers = tickers[:a.limit]
    if not tickers:
        sys.exit("Hisse listesi boş; çıktı değiştirilmedi.")
    out = Path(a.output)
    old = jread(out, {}).get("companies", {})
    comp = dict(old)
    upd = failed = kept = 0
    errors = {}

    def save(done):
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        now = datetime.now(timezone.utc).isoformat()
        tmp.write_text(json.dumps({"as_of": now, "collected_at": now, "source": SOURCE,
                                   "record_count": len(comp), "updated_count": upd, "failed_count": failed,
                                   "preserved_count": kept, "collection_complete": done, "errors": errors,
                                   "companies": comp}, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                       encoding="utf-8")
        os.replace(tmp, out)

    with ThreadPoolExecutor(max(1, a.workers)) as ex:
        fs = {ex.submit(collect, t): t for t in tickers}
        for i, fu in enumerate(as_completed(fs), 1):
            t = fs[fu]
            try:
                new = fu.result()
                prev = old.get(t)
                if (prev and prev.get("period") == new["period"] and
                        len(prev.get("missing_fields", [])) < len(new["missing_fields"])):
                    comp[t] = prev
                    kept += 1
                else:
                    comp[t] = new
                    upd += 1
            except Exception as e:
                failed += 1
                errors[t] = str(e)[:200]
                if t in old:
                    kept += 1
            if a.checkpoint > 0 and i % a.checkpoint == 0 and upd:
                save(False)
            if i % 50 == 0 or i == len(tickers):
                print("%d/%d | güncel %d | hata %d | korunan %d" % (i, len(tickers), upd, failed, kept), flush=True)
    if upd == 0:
        sys.exit("HATA: hiçbir şirket güncellenemedi; dosya değiştirilmedi.")
    save(failed == 0 and a.limit == 0 and not a.only)
    ok = sum(1 for c in comp.values() if c.get("data_status") == "OK")
    print("Bitti | istenen %d | tam %d | hata %d" % (len(tickers), ok, failed))


if __name__ == "__main__":
    main()

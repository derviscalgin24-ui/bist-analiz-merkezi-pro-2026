#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Harici veri toplayıcı: analist hedef fiyatı ve yabancı oranı.
Okur: data/market.json (fiyat ve hacim)  ->  Yazar: data/analyst_targets.json, data/ownership.json
Kaynaklar: Yahoo Finance (yfinance, ana), borsapy (İş Yatırım/hedeffiyat.com.tr, yedek ve çapraz kontrol).
Kural: veri uydurulmaz. İki kaynak %25'ten fazla ayrışırsa ortalama yayımlanmaz (UYUSMAZLIK).
Kullanım: python external_data.py --limit 25   (ilk deneme)   |   --limit 0 (hepsi)"""
import argparse, json, math, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

CONFLICT_PCT = 0.25
SANITY_LOW, SANITY_HIGH = 0.2, 5.0
KEEP_DAYS = 14


def data_dir():
    env = os.environ.get("DATA_DIR")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    for c in (here.parent / "data", here / "data"):
        if (c / "market.json").exists():
            return c
    return here.parent / "data"


def num(x):
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def pick(d, keys):
    if d is None:
        return None
    try:
        items = dict(d)
    except Exception:
        return None
    low = {str(k).lower(): v for k, v in items.items()}
    for k in keys:
        v = num(low.get(k))
        if v is not None:
            return v
    return None


def yahoo_fetch(ticker):
    import yfinance as yf
    t = yf.Ticker(ticker + ".IS")
    tg = None
    try:
        tg = t.get_analyst_price_targets()
    except Exception:
        tg = getattr(t, "analyst_price_targets", None)
    count = None
    try:
        count = num((t.info or {}).get("numberOfAnalystOpinions"))
    except Exception:
        pass
    if not tg:
        return None
    return {"mean": pick(tg, ("mean", "average")), "median": pick(tg, ("median",)), "low": pick(tg, ("low",)),
            "high": pick(tg, ("high",)), "count": count}


def borsapy_fetch(ticker):
    import borsapy as bp
    h = bp.Ticker(ticker)
    out = {"mean": None, "low": None, "high": None, "foreign_pct": None}
    try:
        tg = h.analyst_price_targets
        if hasattr(tg, "to_dict") and not isinstance(tg, dict):
            tg = tg.to_dict()
        out["mean"] = pick(tg, ("mean", "average", "average_target", "target_price", "ortalama"))
        out["low"] = pick(tg, ("low", "min", "en_dusuk"))
        out["high"] = pick(tg, ("high", "max", "en_yuksek"))
    except Exception:
        pass
    try:
        out["foreign_pct"] = num(h.fast_info["foreign_ratio"])
    except Exception:
        pass
    return out if any(v is not None for v in out.values()) else None


def merge_target(price, y, b):
    """Tek hisse için iki kaynağı birleştirir. Dönen: kayıt veya None."""
    def ok(v):
        return v is not None and v > 0 and (not price or SANITY_LOW <= v / price <= SANITY_HIGH)
    ym = y.get("mean") if y else None
    bm = b.get("mean") if b else None
    ym = ym if ok(ym) else None
    bm = bm if ok(bm) else None
    if ym is None and bm is None:
        return None
    srcs = [n for n, v in (("Yahoo Finance", ym), ("borsapy", bm)) if v is not None]
    rec = {"sources": srcs, "analyst_count": (y or {}).get("count")}
    if ym is not None and bm is not None:
        diff = abs(ym - bm) / max(ym, bm)
        if diff > CONFLICT_PCT:
            rec.update(status="UYUSMAZLIK", note="Kaynaklar %d%% üzerinde ayrıştı; ortalama yayımlanmadı." % int(CONFLICT_PCT * 100),
                       yahoo_mean=round(ym, 2), borsapy_mean=round(bm, 2))
            return rec
        mean, status = ym, "CAPRAZ_DOGRULANDI"
    else:
        mean, status = (ym if ym is not None else bm), "TEK_KAYNAK"
    src = y if ym is not None else b
    rec.update(status=status, average_target=round(mean, 2), fair_value=round(mean, 2),
               median_target=num((y or {}).get("median")), low_target=num((src or {}).get("low")),
               high_target=num((src or {}).get("high")))
    return rec


def age_days(iso, now):
    try:
        return (now - datetime.fromisoformat(iso)).days
    except Exception:
        return 10 ** 6


def build(tickers, prices, yahoo, bpy, old_t, old_o, now, sleep=0.0, max_seconds=None, log=print, workers=1):
    t_rec, o_rec = {}, {}
    stats = {"tried": 0, "yahoo_ok": 0, "yahoo_err": 0, "bp_ok": 0, "bp_err": 0, "target": 0, "conflict": 0, "foreign": 0}
    t0 = time.time()
    iso = now.isoformat()

    def fetch(tk):
        if max_seconds and time.time() - t0 > max_seconds:
            return None
        y = b = ye = be = None
        try:
            y = yahoo(tk)
        except Exception as e:
            ye = e
        if bpy:
            try:
                b = bpy(tk)
            except Exception as e:
                be = e
        if sleep:
            time.sleep(sleep)
        return (y, ye, b, be)

    tickers = list(tickers)
    if workers and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(zip(tickers, ex.map(fetch, tickers)))
    else:
        results = [(tk, fetch(tk)) for tk in tickers]

    skipped = False
    for tk, res in results:
        if res is None:
            skipped = True
            continue
        y, ye, b, be = res
        stats["tried"] += 1
        if ye is not None:
            stats["yahoo_err"] += 1
            log("Yahoo hata %s: %s" % (tk, str(ye)[:80]))
        else:
            stats["yahoo_ok"] += 1 if y else 0
        if be is not None:
            stats["bp_err"] += 1
        else:
            stats["bp_ok"] += 1 if b else 0
        rec = merge_target(prices.get(tk), y, b)
        if rec:
            rec["as_of"] = iso
            t_rec[tk] = rec
            stats["target"] += 1 if rec["status"] != "UYUSMAZLIK" else 0
            stats["conflict"] += 1 if rec["status"] == "UYUSMAZLIK" else 0
        fp = num((b or {}).get("foreign_pct"))
        if fp is not None and 0 <= fp <= 100:
            o_rec[tk] = {"foreign_custody_pct": round(fp, 2), "source": "İş Yatırım tarama verisi (borsapy)",
                         "confidence": "ORTA", "as_of": iso}
            stats["foreign"] += 1
    if skipped:
        log("Süre bütçesi doldu; kalan hisseler önceki kayıtla bırakıldı.")
    for tk, r in (old_t or {}).items():
        if tk not in t_rec and age_days(r.get("as_of", ""), now) <= KEEP_DAYS:
            t_rec[tk] = r
    for tk, r in (old_o or {}).items():
        if tk not in o_rec and age_days(r.get("as_of", ""), now) <= KEEP_DAYS:
            o_rec[tk] = r
    return t_rec, o_rec, stats


def pick_tickers(market, limit):
    rows = []
    for r in market.get("records", []):
        tk, vol = r.get("ticker"), num(r.get("volume"))
        if tk and vol and vol > 0 and num(r.get("price")):
            rows.append((vol * num(r["price"]), tk))
    rows.sort(reverse=True)
    out = [t for _, t in rows]
    return out[:limit] if limit else out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=25)
    ap.add_argument("--sleep", type=float, default=0.4)
    ap.add_argument("--max-seconds", type=int, default=2700)
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--no-borsapy", action="store_true")
    a = ap.parse_args(argv)
    D = data_dir()
    market = json.loads((D / "market.json").read_text(encoding="utf-8"))
    prices = {r["ticker"]: num(r.get("price")) for r in market.get("records", []) if r.get("ticker")}
    def rd(n):
        try:
            return json.loads((D / n).read_text(encoding="utf-8")).get("records", {}) or {}
        except Exception:
            return {}
    bpy = None
    if not a.no_borsapy:
        try:
            import borsapy  # noqa: F401
            bpy = borsapy_fetch
        except Exception:
            print("borsapy yüklenemedi; yalnızca Yahoo kullanılacak.")
    now = datetime.now(timezone.utc)
    tickers = pick_tickers(market, a.limit)
    t_start = time.time()
    t_rec, o_rec, st = build(tickers, prices, yahoo_fetch, bpy, rd("analyst_targets.json"), rd("ownership.json"),
                             now, a.sleep, a.max_seconds, workers=a.workers)
    elapsed = int(time.time() - t_start)
    meta = {"schema_version": 1, "generated_at": now.isoformat(), "as_of": now.isoformat()}
    (D / "analyst_targets.json").write_text(json.dumps({**meta, "source": "Yahoo Finance + borsapy", "stats": st, "records": t_rec},
                                                       ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (D / "ownership.json").write_text(json.dumps({**meta, "source": "borsapy (İş Yatırım tarama)", "records": o_rec},
                                                 ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("Harici veri | denenen", st["tried"], "| hedef", st["target"], "| uyuşmazlık", st["conflict"], "| yabancı oranı", st["foreign"],
          "| yahoo ok/hata", st["yahoo_ok"], "/", st["yahoo_err"], "| borsapy ok/hata", st["bp_ok"], "/", st["bp_err"],
          "| süre", elapsed, "sn")
    if st["tried"] >= 10 and st["yahoo_ok"] == 0 and st["bp_ok"] == 0:
        print("HATA: hiçbir kaynaktan veri gelmedi.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

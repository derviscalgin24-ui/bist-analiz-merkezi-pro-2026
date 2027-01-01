#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIST analiz motoru 3.4: kalite, değerleme, zamanlama, risk, karar ve kural tabanlı yorum.
Okur: data/market.json, data/fundamentals.json, data/analyst_targets.json  ->  Yazar: data/analysis.json
3.1: TTM/yıllık akışları tekrar yıllandırmaz; finansal kuruluşlar için ayrı kalite puanı; bayramda fiyat eskime eşiği 10 gün.
3.2: Finansal kuruluş tespiti (bayrak + bilinen kod listesi + alan eksikliğinden tahmin); finans için ayrı F/K medyanı;
     genel F/K medyanı finansları hariç tutar; aşırı yüksek değerleme eşiği 150%.
3.4: Analist hedef ortalaması ile çapraz kontrol (motor değeri hedefin 1,5 katını aşarsa AL_ADAYI verilmez);
     nakit akışı zayıf şirkete AL_ADAYI verilmez.
3.5: Model "pahalı" derken analist hedefi fiyatın üzerindeyse SAT_INCELE verilmez (DEGER_ANALISTLE_CELISIYOR)."""
import calendar, json, math, statistics, sys
from datetime import datetime, timezone
from pathlib import Path

D = Path(__file__).resolve().parent / "data"
VERSION = "3.5"
STALE_DAYS = 10
MIN_PE_SAMPLE = 30
MIN_PE_SAMPLE_FIN = 8
MIN_TURNOVER_TL = 1_000_000
UPSIDE_EXTREME = 150
ANALYST_RATIO_MAX = 1.5
FIN_TICKERS = {"AKBNK", "GARAN", "ISCTR", "YKBNK", "HALKB", "VAKBN", "TSKB", "SKBNK", "ALBRK", "QNBTR", "ICBCT",
               "KLNMA", "ANHYT", "ANSGR", "AGESA", "AKGRT", "TURSG", "RAYSG"}


def num(x):
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def ratio(a, b):
    return a / b if a is not None and b not in (None, 0) else None


def clamp(x):
    return None if x is None else max(0.0, min(100.0, x))


def jread(p):
    try:
        return json.loads((D / p).read_text(encoding="utf-8"))
    except Exception:
        return {}


def analyst_map():
    """data/analyst_targets.json -> {KOD: ortalama hedef}. Alan okunamazsa boş döner (kontrol devre dışı kalır)."""
    raw = jread("analyst_targets.json")
    items = raw.get("records", raw.get("companies", raw.get("targets", raw))) if isinstance(raw, dict) else raw
    if isinstance(items, dict):
        items = [dict(v, ticker=v.get("ticker", k)) for k, v in items.items() if isinstance(v, dict)]
    keys = ("fair_value", "average_target", "mean_target", "target_mean", "target_price", "mean", "average")
    res = {}
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or it.get("conflict") or str(it.get("status", "")).upper().startswith("UYU"):
            continue
        t = it.get("ticker") or it.get("symbol")
        v = next((num(it[k]) for k in keys if num(it.get(k)) is not None), None)
        if t and v and v > 0:
            res[str(t).upper().replace(".IS", "")] = v
    return res


def fin(c, events, ticker=None):
    """Bilançoyu 12 aylık akışa çevirir. Toplayıcı TTM/FY/ANNUALIZED verdiyse tekrar yıllandırmaz;
    eski (kümülatif) dosyalar için 12/ay ile yıllandırır. Bilanço sonrası bedelsiz/bölünmeyle pay sayısını günceller.
    Finansal kuruluş: is_financial bayrağı, bilinen kod listesi veya (nakit akışı+borç alanlarının tamamı yok ve
    özkaynak/aktif var ise) tahmin."""
    try:
        y, m = (int(x) for x in str(c.get("period", "")).split("/"))
        assert 1 <= m <= 12
    except (ValueError, AssertionError):
        return None
    af = 1.0 if c.get("flow_basis") in ("TTM", "FY", "ANNUALIZED") else 12.0 / m
    g = lambda k: num(c.get(k))
    ni, ocf, cx = (None if g(k) is None else g(k) * af for k in ("net_income", "operating_cash_flow", "capex"))
    end = datetime(y, m, calendar.monthrange(y, m)[1], tzinfo=timezone.utc).timestamp()
    sf = 1.0
    for ts, r in events or []:
        if ts > end and r:
            sf /= r
    cap = g("paid_in_capital")
    cap = cap * sf if cap else cap
    sd, ld, cash, eq, assets = g("short_term_debt"), g("long_term_debt"), g("cash"), g("equity"), g("total_assets")
    isfin = bool(c.get("is_financial")) or (ticker in FIN_TICKERS)
    guess = False
    if not isfin and all(v is None for v in (ocf, cx, sd, ld, cash)) and eq is not None and assets:
        isfin, guess = True, True
    return dict(ni=ni, ocf=ocf, cx=cx, eq=eq, assets=assets, sd=sd, ld=ld, cash=cash, cap=cap, months=m,
                zero=c.get("debt_assumed_zero") or [], fin=isfin, guess=guess, basis=c.get("flow_basis"))


def quality(F):
    if not F:
        return {"score": None, "reasons": ["Bilanço verisi yok"], "missing": ["bilanço"]}
    ni, eq, assets, ocf, cx = F["ni"], F["eq"], F["assets"], F["ocf"], F["cx"]
    if eq is not None and eq <= 0:
        return {"score": 0.0, "reasons": ["Özkaynak negatif veya sıfır"], "missing": []}
    roe = ratio(ni, eq) if eq and eq > 0 else None
    roa = ratio(ni, assets) if assets and assets > 0 else None
    fcf = ocf - abs(cx) if ocf is not None and cx is not None else None
    nd = F["sd"] + F["ld"] - F["cash"] if None not in (F["sd"], F["ld"], F["cash"]) else None
    nde = ratio(nd, eq) if nd is not None and eq and eq > 0 else None
    cc = ratio(ocf, ni) if ni is not None and ni > 0 and ocf is not None else None
    comps, why = [], []
    if roe is not None:
        comps.append((25 if roe >= .25 else 20 if roe >= .15 else 12 if roe >= .08 else 5 if roe > 0 else 0, 25))
        if roe <= 0: why.append("Negatif ROE")
    if roa is not None:
        lim = (.02, .01, .005) if F["fin"] else (.12, .06, 0)
        comps.append((15 if roa >= lim[0] else 12 if roa >= lim[1] else 6 if roa > lim[2] else 0, 15))
    if not F["fin"]:
        if fcf is not None:
            comps.append((15 if fcf > 0 else 0, 15))
            if fcf <= 0: why.append("Serbest nakit akışı negatif")
        if cc is not None:
            comps.append((15 if cc >= 1 else 10 if cc >= .7 else 5 if cc >= .3 else 0, 15))
            if cc < .3: why.append("Kârın nakde dönüşümü zayıf")
        if nde is not None:
            comps.append((15 if nde <= 0 else 12 if nde <= .3 else 7 if nde <= .7 else 0, 15))
            if nde > 1.5: why.append("Net borç yüksek")
    if ni is not None:
        comps.append((15 if ni > 0 else 0, 15))
        if ni <= 0: why.append("Net kâr negatif/sıfır")
    miss = [] if F["fin"] else [n for n, v in (("ROE", roe), ("ROA", roa), ("FCF", fcf), ("nakit dönüşümü", cc), ("net borç", nde)) if v is None]
    base = dict(roe=roe, roa=roa, fcf=fcf, nde=nde, cc=cc, nd=nd, missing=miss)
    need = 3 if F["fin"] else 4
    if roe is None or len(comps) < need:
        return {**base, "score": None, "reasons": ["Zorunlu finansal alanlar eksik"] + why}
    if F["fin"]:
        why.append("Finansal kuruluş: nakit akışı/borç ölçüleri kullanılmadı")
        if F.get("guess"):
            why.append("Sektör tahmini: nakit akışı ve borç alanları yok, finansal kuruluş varsayıldı")
    if F["zero"]:
        why.append("Borç satırı bulunamadı, 0 varsayıldı")
    return {**base, "score": clamp(sum(a for a, _ in comps) / sum(b for _, b in comps) * 100), "reasons": why}


def timing(r):
    g = lambda *k: next((num(r[x]) for x in k if num(r.get(x)) is not None), None)
    rsi, macd, sig, hist = g("rsi"), g("macd"), g("macd_signal"), g("macd_histogram")
    p, m20, m50, m200 = g("price"), g("ma20"), g("ma50"), g("ma200")
    parts, why = [], []
    if rsi is not None:
        parts.append((20 if rsi < 30 else 15 if rsi < 40 else 12 if rsi <= 60 else 7 if rsi <= 70 else 0, 20))
        if rsi < 30: why.append("RSI aşırı satım")
        elif rsi > 70: why.append("RSI aşırı alım")
    if macd is not None and sig is not None:
        parts.append((20 if macd > sig else 5, 20)); why.append("MACD olumlu" if macd > sig else "MACD olumsuz")
    elif hist is not None:
        parts.append((15 if hist > 0 else 5, 20))
    if p is not None and m20 is not None: parts.append((15 if p > m20 else 5, 15))
    if m20 is not None and m50 is not None: parts.append((15 if m20 > m50 else 5, 15))
    if p is not None and m200 is not None: parts.append((15 if p > m200 else 5, 15))
    if not parts:
        return {"score": None, "reasons": ["Teknik veri yok"]}
    return {"score": round(sum(a for a, _ in parts) / sum(b for _, b in parts) * 100, 2), "reasons": why}


def risk(r, F):
    g = lambda k: num(r.get(k))
    atr, vol, dd = g("atr_pct"), g("volatility20_annualized_pct"), g("drawdown252_pct")
    nde = None
    if F and not F["fin"] and None not in (F["sd"], F["ld"], F["cash"]) and F["eq"] and F["eq"] > 0:
        nde = (F["sd"] + F["ld"] - F["cash"]) / F["eq"]
    s, why = 100.0, []
    if atr is not None:
        if atr > 8: s -= 35; why.append("Çok yüksek ATR")
        elif atr > 5: s -= 25; why.append("Yüksek ATR")
        elif atr > 3: s -= 12
    if vol is not None:
        if vol > 80: s -= 25; why.append("Yüksek yıllık oynaklık")
        elif vol > 50: s -= 15
    if dd is not None:
        if dd <= -50: s -= 25; why.append("Zirveden derin düşüş")
        elif dd <= -30: s -= 15
    if nde is not None:
        if nde > 2: s -= 30; why.append("Çok yüksek net borç")
        elif nde > 1: s -= 20; why.append("Yüksek net borç")
        elif nde > .5: s -= 10
    elif not (F and F["fin"]):
        why.append("Net borç verisi eksik")
    if F and F["eq"] is not None and F["eq"] <= 0:
        s = min(s, 10); why.append("Özkaynak negatif")
    return {"score": clamp(s), "reasons": why}


def st(x):
    return "VERI_YOK" if x is None else "GUCLU" if x >= 65 else "ORTA" if x >= 40 else "ZAYIF"


def motors(R, q, tm, rk):
    u, p, f, pb = R["upside"], R["price"], R["fair"], R["pb"]
    disc = None if (f is None or not p or f <= 0) else round((f - p) / f * 100, 2)
    ref = None if f is None else ("Finans grubu medyan F/K" if R.get("fin") else "BIST medyan F/K")
    pct = lambda v: None if v is None else round(v * 100, 2)
    return {"quality": {"status": st(R["q"]), "score": R["q"], "reasons": q["reasons"],
                        "roe_pct": pct(q.get("roe")), "roa_pct": pct(q.get("roa")),
                        "free_cash_flow": q.get("fcf"), "net_debt": q.get("nd")},
            "valuation": {"status": "VERI_YOK" if u is None else "UCUZ" if u >= 15 else "PAHALI" if u <= -15 else "MAKUL",
                          "score": None if u is None else round(max(0.0, min(100.0, 50 + u)), 1), "fair_value": f,
                          "range_low": R.get("lo"), "range_high": R.get("hi"),
                          "upside_pct": u, "discount_pct": disc, "confidence": R["conf"],
                          "method": None if f is None else "Medyan F/K x hisse başı kâr (tahmini)",
                          "eps_source": None if f is None else "Son 12 ay net kâr / pay sayısı",
                          "reference_pe_source": ref,
                          "book_value_per_share": None if not pb or not p else round(p / pb, 4),
                          "reasons": [] if u is not None else ["F/K medyanı veya kâr verisi yok"]},
            "timing": {"status": st(R["t"]), "score": R["t"], "reasons": tm["reasons"]},
            "risk": {"status": st(R["r"]), "score": R["r"], "reasons": rk["reasons"]},
            "flow": {"status": "VERI_YOK", "score": None, "reasons": ["Kurum/yabancı akış verisi bağlı değil"]}}


def yorum(R):
    """Kural tabanlı Türkçe özet (üretken yapay zekâ değildir)."""
    t, p = [], R
    q = p["q"]
    t.append(f"Kalite {q:.0f}/100" + (f" (ROE %{p['roe'] * 100:.0f}" + (f", net borç/özkaynak {p['nde']:.1f}x" if p.get("nde") is not None else "") + ")." if p.get("roe") is not None else ".")
             if q is not None else "Finansal kalite hesaplanamadı (bilanço verisi eksik).")
    if p["upside"] is not None:
        d = "ucuz" if p["upside"] >= 15 else "pahalı" if p["upside"] <= -15 else "makul"
        ref = "finans grubu" if p.get("fin") else "BIST"
        t.append(f"Tahmini F/K değerlemesi {ref} medyanına göre {d} ({p['upside']:+.0f}%); güven düşük, kesin hedef değildir.")
    if p.get("pb") is not None:
        t.append(f"PD/DD {p['pb']:.2f}x" + (" (defter değerinin altında)." if p["pb"] < 1 else "."))
    if p["t"] is not None:
        t.append(f"Teknik görünüm {p['t']:.0f}/100" + (", RSI aşırı satımda." if "RSI aşırı satım" in p["reasons"] else ", RSI aşırı alımda." if "RSI aşırı alım" in p["reasons"] else "."))
    if p["r"] is not None:
        ks = ("ATR", "oynak", "düşüş", "borç")
        ex = [x for x in p["reasons"] if any(k in x for k in ks)]
        t.append(f"Risk dayanıklılığı {p['r']:.0f}/100" + (" — " + ", ".join(ex).lower() + "." if ex else "."))
    if "DEGER_ANALIST_HEDEFINDEN_YUKSEK" in p["warnings"]:
        t.append("Uyarı: tahmini değer analist hedef ortalamasının 1,5 katından yüksek; F/K yöntemi bu hissede güvenilir olmayabilir.")
    if "NAKIT_AKISI_ZAYIF" in p["warnings"]:
        t.append("Uyarı: serbest nakit akışı negatif ve kârın nakde dönüşümü zayıf; alım adayı olarak işaretlenmedi.")
    if "DEGER_ANALISTLE_CELISIYOR" in p["warnings"]:
        t.append("Uyarı: model pahalı diyor ama analist hedef ortalaması fiyatın üzerinde; F/K yöntemi bu hissede güvenilir olmayabilir, SAT_INCELE verilmedi.")
    msg = {"AL_ADAYI": "Sonuç: inceleme listesinde öncelikli aday; işlem öncesi bilanço ve haberleri doğrula.",
           "IZLE": "Sonuç: izle; belirgin bir alım avantajı yok.",
           "SAT_INCELE": "Sonuç: değerleme açısından pahalı; mevcut pozisyon varsa gözden geçir.",
           "UZAK_DUR": "Sonuç: kalite/risk düşük; sermaye koruma açısından uzak dur.",
           "VERI_BEKLE": "Sonuç: karar için veri yetersiz: " + ", ".join(p["blockers"]) + "."}[p["decision"]]
    t.append(msg)
    return " ".join(t)


def main():
    mk, fd = jread("market.json"), jread("fundamentals.json")
    recs = [r for r in mk.get("records", []) if isinstance(r, dict) and r.get("ticker")]
    comp = fd.get("companies", {}) if isinstance(fd.get("companies"), dict) else {}
    now = datetime.now(timezone.utc)
    pre = {}
    for r in recs:
        t = r["ticker"]
        pre[t] = fin(comp.get(t), r.get("events"), t) if t in comp else None
    pes, pes_fin = [], []
    for r in recs:
        F, p = pre[r["ticker"]], num(r.get("price"))
        if F and p and p > 0 and F["ni"] and F["ni"] > 0 and F["cap"] and F["cap"] > 0:
            pe = p / (F["ni"] / F["cap"])
            if 1 <= pe <= 50: (pes_fin if F["fin"] else pes).append(pe)
    mpe = statistics.median(pes) if len(pes) >= MIN_PE_SAMPLE else None
    mpe_fin = statistics.median(pes_fin) if len(pes_fin) >= MIN_PE_SAMPLE_FIN else None
    qg = statistics.quantiles(pes, n=4) if len(pes) >= MIN_PE_SAMPLE else None
    qf = statistics.quantiles(pes_fin, n=4) if len(pes_fin) >= MIN_PE_SAMPLE_FIN else None
    AT = analyst_map()
    out = []
    for r in recs:
        t, F, p = r["ticker"], pre[r["ticker"]], num(r.get("price"))
        q, tm, rk = quality(F), timing(r), risk(r, F)
        w = set(r.get("warnings") or [])
        bl, wn = [], []
        if p is None or p <= 0: bl.append("FIYAT_EKSIK")
        if "ESKI_KAYIT" in w or r.get("stale"): bl.append("ESKI_KAYIT")
        if "HACIM_YOK" in w and "SABIT_FIYAT" in w: bl.append("VERI_BOZUK")
        try:
            age = (now - datetime.fromisoformat(r["quote_time"])).days if r.get("quote_time") else None
            if age is not None and age > STALE_DAYS: bl.append("FIYAT_ESKI")
        except (ValueError, TypeError):
            pass
        if q["score"] is None: bl.append("KALITE_VERISI_EKSIK")
        if tm["score"] is None: bl.append("TEKNIK_VERI_EKSIK")
        isfin = bool(F and F["fin"])
        ref = mpe_fin if isfin else mpe
        pe = fair = up = pb = lo = hi = None
        if F and p and p > 0 and F["cap"] and F["cap"] > 0:
            if F["eq"] and F["eq"] > 0: pb = p / (F["eq"] / F["cap"])
            if F["ni"] and F["ni"] > 0 and ref:
                eps = F["ni"] / F["cap"]; pe = p / eps
                if pe >= 2:
                    fair = eps * ref; up = (fair / p - 1) * 100
                    rq = qf if isfin else qg
                    if rq: lo, hi = round(eps * rq[0], 4), round(eps * rq[2], 4)
                else:
                    wn.append("SUPHELI_KAR")
        if up is not None and up > UPSIDE_EXTREME: wn.append("DEGERLEME_ASIRI_YUKSEK")
        at = AT.get(t)
        if fair and at and fair > at * ANALYST_RATIO_MAX: wn.append("DEGER_ANALIST_HEDEFINDEN_YUKSEK")
        if up is not None and up <= -25 and at and p and at > p: wn.append("DEGER_ANALISTLE_CELISIYOR")
        if not isfin and q.get("fcf") is not None and q["fcf"] <= 0 and q.get("cc") is not None and q["cc"] < .3:
            wn.append("NAKIT_AKISI_ZAYIF")
        if F and F.get("guess"): wn.append("SEKTOR_TAHMINI")
        av = num(r.get("avg_volume20"))
        if av is not None and p and av * p < MIN_TURNOVER_TL: wn.append("DUSUK_LIKIDITE")
        if F and F["basis"] == "ANNUALIZED": wn.append("KISA_GECMIS_BILANCO")
        qs, ts_, rs = q["score"], tm["score"], rk["score"]
        score = round(.35 * qs + .30 * ts_ + .35 * rs, 1) if None not in (qs, ts_, rs) else None
        dec = "VERI_BEKLE"
        if not bl:
            if qs < 30 or rs < 20: dec = "UZAK_DUR"
            elif up is not None and up >= 30 and qs >= 65 and ts_ >= 55 and rs >= 40 and not wn: dec = "AL_ADAYI"
            elif up is not None and up <= -25 and "DEGER_ANALISTLE_CELISIYOR" not in wn: dec = "SAT_INCELE"
            else: dec = "IZLE"
        R = dict(ticker=t, price=p, change_pct=num(r.get("change_pct")), decision=dec, score=score, q=qs, t=ts_, r=rs,
                 fair=fair, upside=up, pe=pe, pb=pb, roe=q.get("roe"), nde=q.get("nde"), conf="DUSUK" if fair else None,
                 fin=isfin, lo=lo, hi=hi, blockers=bl, warnings=sorted(wn + [x for x in w if x == "BOLUNME_DUZELTILDI"]),
                 reasons=q["reasons"] + tm["reasons"] + rk["reasons"], period=(comp.get(t) or {}).get("period"))
        R["motors"] = motors(R, q, tm, rk)
        R["motors"]["valuation"]["analyst_target"] = at
        R["yorum"] = yorum(R)
        out.append(R)
    dist = {}
    for x in out: dist[x["decision"]] = dist.get(x["decision"], 0) + 1
    (D / "analysis.json").write_text(json.dumps({
        "engine_version": VERSION, "generated_at": now.isoformat(), "market_generated_at": mk.get("generated_at"),
        "fundamentals_as_of": fd.get("as_of"), "bist_median_pe": mpe, "pe_sample": len(pes),
        "fin_median_pe": mpe_fin, "fin_pe_sample": len(pes_fin),
        "counts": {"total": len(out)}, "decision_distribution": dist, "records": out},
        ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    print("Motor", VERSION, "| hisse", len(out), "| medyan F/K", mpe and round(mpe, 2), "| finans F/K", mpe_fin and round(mpe_fin, 2),
          "| örnek", len(pes), "/", len(pes_fin), "|", dist)
    print("Analist hedefi okunan:", len(AT), "| eşleşen:", sum(1 for x in out if x["motors"]["valuation"].get("analyst_target")),
          "| analist uyarısı:", sum(1 for x in out if "DEGER_ANALIST_HEDEFINDEN_YUKSEK" in x["warnings"]),
          "| nakit uyarısı:", sum(1 for x in out if "NAKIT_AKISI_ZAYIF" in x["warnings"]),
          "| çelişki uyarısı:", sum(1 for x in out if "DEGER_ANALISTLE_CELISIYOR" in x["warnings"]))


if __name__ == "__main__":
    main()


#!/usr/bin/env python3
"""BIST analysis engine - verified inputs, no fabricated valuation."""
from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo
from pathlib import Path


def num(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def technical_motor(record):
    price = num(record.get("price"))
    if price is None or price <= 0:
        return {
            "score": None,
            "status": "VERI_EKSIK",
            "reasons": ["Geçerli fiyat bulunamadı"],
        }

    score = 50
    reasons = []

    for key, points, label in (
        ("ma20", 8, "MA20"),
        ("ma50", 8, "MA50"),
        ("ma200", 12, "MA200"),
    ):
        average = num(record.get(key))
        if average is not None and average > 0:
            if price > average:
                score += points
                reasons.append(f"Fiyat {label} üzerinde")
            else:
                score -= points
                reasons.append(f"Fiyat {label} altında")

    rsi = num(record.get("rsi"))
    if rsi is not None:
        if rsi < 30:
            score += 5
            reasons.append("RSI aşırı satım bölgesinde")
        elif rsi > 75:
            score -= 10
            reasons.append("RSI aşırı alım bölgesinde")
        elif 45 <= rsi <= 65:
            score += 5

    histogram = num(record.get("macd_histogram"))
    if histogram is not None:
        score += 5 if histogram > 0 else -5
        reasons.append(
            "MACD histogram pozitif"
            if histogram > 0 else "MACD histogram negatif"
        )

    return {
        "score": max(0, min(100, score)),
        "status": "HESAPLANDI",
        "reasons": reasons,
    }


def quality_motor(fundamentals):
    if not fundamentals:
        return {
            "score": None,
            "status": "TEMEL_VERI_YOK",
            "reasons": ["Finansal tablo bulunamadı"],
        }

    fields = (
        "net_income",
        "equity",
        "total_assets",
        "operating_cash_flow",
        "capex",
        "short_term_debt",
        "long_term_debt",
        "cash",
    )
    values = {key: num(fundamentals.get(key)) for key in fields}
    missing = [key for key, value in values.items() if value is None]

    if missing:
        return {
            "score": None,
            "status": "EKSIK_FINANSAL_VERI",
            "missing": missing,
            "reasons": ["Eksik finansal kalemlerle kalite puanı üretilmedi"],
        }

    ni = values["net_income"]
    equity = values["equity"]
    assets = values["total_assets"]
    ocf = values["operating_cash_flow"]
    capex = abs(values["capex"])
    debt = values["short_term_debt"] + values["long_term_debt"]
    cash = values["cash"]

    if equity <= 0 or assets <= 0:
        return {
            "score": 0,
            "status": "SERMAYE_RISKI",
            "reasons": ["Özkaynak veya aktif toplamı pozitif değil"],
        }

    roe = ni / equity * 100
    roa = ni / assets * 100
    fcf = ocf - capex
    net_debt = debt - cash

    score = 50
    score += 15 if roe >= 20 else 8 if roe >= 12 else -12 if roe < 5 else 0
    score += 10 if roa >= 8 else 4 if roa >= 4 else -8 if roa < 2 else 0
    score += 15 if fcf > 0 else -15

    net_debt_ratio = net_debt / equity
    score += (
        10 if net_debt <= 0
        else 4 if net_debt_ratio < 0.5
        else -10 if net_debt_ratio > 1.5
        else -3
    )

    reasons = [
        f"ROE %{roe:.2f} " + ("(güçlü)" if roe >= 20 else "(makul)" if roe >= 12 else "(zayıf)" if roe < 5 else "(orta)"),
        f"ROA %{roa:.2f} " + ("(güçlü)" if roa >= 8 else "(makul)" if roa >= 4 else "(zayıf)" if roa < 2 else "(orta)"),
        "Yatırım harcaması sonrası serbest nakit akışı pozitif"
        if fcf > 0 else "Serbest nakit akışı negatif",
        "Net nakit pozisyonu"
        if net_debt <= 0
        else f"Net borç/özkaynak %{net_debt_ratio * 100:.1f}"
    ]

    capital = num(fundamentals.get("paid_in_capital"))
    net_income_capital_pct = (
        ni / capital * 100 if capital is not None and capital > 0 else None
    )

    return {
        "score": max(0, min(100, score)),
        "status": "HESAPLANDI",
        "roe_pct": round(roe, 2),
        "roa_pct": round(roa, 2),
        "free_cash_flow": round(fcf, 2),
        "net_debt": round(net_debt, 2),
        "net_income_to_paid_in_capital_pct": (
            round(net_income_capital_pct, 2)
            if net_income_capital_pct is not None else None
        ),
        "reasons": reasons,
    }


def market_valuation_multiples(market, companies):
    multiples = []
    for record in market.get('records', []):
        f = companies.get(record.get('ticker')) or {}
        price, income, capital = num(record.get('price')), num(f.get('net_income')), num(f.get('paid_in_capital'))
        if not all(v is not None and v > 0 for v in (price, income, capital)):
            continue
        if not str(f.get('period') or '').endswith('-09-30'):
            continue
        eps_proxy = income / capital * (4 / 3)
        pe = price / eps_proxy if eps_proxy > 0 else None
        if pe is not None and 1.0 <= pe <= 50.0:
            multiples.append(pe)
    if len(multiples) < 30:
        return {'status':'REFERENCE_SAMPLE_TOO_SMALL','sample_count':len(multiples)}
    multiples.sort()
    def q(p):
        pos=(len(multiples)-1)*p; lo=int(math.floor(pos)); hi=int(math.ceil(pos))
        return multiples[lo] if lo==hi else multiples[lo]*(hi-pos)+multiples[hi]*(pos-lo)
    return {'status':'CALCULATED_BIST_WIDE','sample_count':len(multiples),'p25':round(q(.25),3),'median':round(q(.5),3),'p75':round(q(.75),3),'period':'2026/09'}

def valuation_motor(record, fundamentals, market_multiples=None):
    price=num(record.get('price'))
    if price is None or price<=0:
        return {'status':'VERI_YETERSIZ','fair_value':None,'discount_pct':None,'valuation_label':'Veri yetersiz','reasons':['Geçerli fiyat yok']}
    eps=num(fundamentals.get('reported_eps')); eps_source=fundamentals.get('reported_eps_source')
    pe=num(fundamentals.get('reference_pe')); pe_source=fundamentals.get('reference_pe_source')
    confidence='ORTA'; method='Doğrulanmış HBK × kaynaklı referans F/K'; low_pe=high_pe=None
    if eps is None or eps<=0 or pe is None or pe<=0 or not pe_source:
        income=num(fundamentals.get('net_income')); capital=num(fundamentals.get('paid_in_capital'))
        period=str(fundamentals.get('period') or '')
        if income is None or income<=0:
            return {'status':'KARLILIK_YOK_VEYA_EKSI','fair_value':None,'discount_pct':None,'valuation_label':'Veri yetersiz','reasons':['Pozitif net kâr yok; F/K yöntemi uygulanmadı.']}
        if capital is None or capital<=0 or not period.endswith('-09-30'):
            return {'status':'VERI_YETERSIZ','fair_value':None,'discount_pct':None,'valuation_label':'Veri yetersiz','reasons':['Ödenmiş sermaye veya karşılaştırılabilir 9 aylık dönem eksik.']}
        if not market_multiples or market_multiples.get('status')!='CALCULATED_BIST_WIDE':
            return {'status':'REFERANS_YETERSIZ','fair_value':None,'discount_pct':None,'valuation_label':'Referans yetersiz','reasons':['BIST karşılaştırma örneklemi yetersiz.']}
        eps=income/capital*(4/3); pe=num(market_multiples.get('median'))
        low_pe=num(market_multiples.get('p25')); high_pe=num(market_multiples.get('p75'))
        eps_source='İş Yatırım mali tablosu; 9 aylık net kâr/ödenmiş sermaye × 4/3 (tahmini HBK)'
        pe_source='Pozitif kârlı BIST evreninin medyan F/K'; confidence='DUSUK'
        method='Tahmini HBK × BIST evreni medyan F/K'
    if eps is None or eps<=0 or pe is None or pe<=0:
        return {'status':'VERI_YETERSIZ','fair_value':None,'discount_pct':None,'valuation_label':'Veri yetersiz','reasons':['HBK veya referans F/K geçersiz.']}
    low=eps*(low_pe if low_pe and low_pe>0 else pe*.8); base=eps*pe; high=eps*(high_pe if high_pe and high_pe>0 else pe*1.2)
    discount=(base-price)/base*100; upside=(base/price-1)*100
    label='Çok ucuz' if discount>=30 else 'İskontolu' if discount>=15 else 'Makul altı' if discount>=5 else 'Ederinde' if discount>-5 else 'Pahalı' if discount>-15 else 'Çok pahalı'
    return {'status':'HESAPLANDI_TAHMIN','fair_value':round(base,2),'range_low':round(low,2),'range_high':round(high,2),'discount_pct':round(discount,2),'upside_pct':round(upside,2),'valuation_label':label,'method':method,'confidence':confidence,'estimated_eps':round(eps,4),'reference_pe':round(pe,3),'reference_pe_low':round(low_pe,3) if low_pe else None,'reference_pe_high':round(high_pe,3) if high_pe else None,'eps_source':eps_source,'reference_pe_source':pe_source,'reference_sample_count':(market_multiples or {}).get('sample_count'),'financial_period':fundamentals.get('period'),'assumptions':['9 aylık net kâr 4/3 ile yıllıklandırıldı; mevsimsellik ve tek seferlik kalemler ayrıştırılmadı.','Tahmini HBK 1 TL nominal pay varsayımıyla net kâr/ödenmiş sermaye üzerinden hesaplandı; raporlanmış seyreltilmiş HBK değildir.','Referans çarpan sektör medyanı değil, BIST geneli medyanıdır.'],'reasons':[f'Tahmini HBK {eps:.4f} TL',f'Referans F/K {pe:.2f}x',f'Karşılaştırma örneklemi {(market_multiples or {}).get("sample_count",0)} şirket','Sonuç tahmindir; tek seferlik kâr ve sektör farkları ayrıca incelenmelidir.']}

def risk_motor(record, fundamentals):
    price = num(record.get("price"))
    atr_pct = num(record.get("atr_pct"))
    drawdown = num(record.get("drawdown252_pct"))
    volatility = num(record.get("volatility20_annualized_pct"))

    score = 50
    reasons = []

    if atr_pct is not None:
        score += -15 if atr_pct > 6 else -7 if atr_pct > 4 else 5 if atr_pct < 2.5 else 0
        if atr_pct > 4:
            reasons.append("ATR oranına göre oynaklık yüksek")

    if drawdown is not None:
        score += -15 if drawdown < -50 else -8 if drawdown < -30 else 3
        if drawdown < -30:
            reasons.append("252 günlük zirveden düşüş derin")

    if volatility is not None and volatility > 60:
        score -= 10
        reasons.append("Yıllıklandırılmış oynaklık yüksek")

    if fundamentals:
        equity = num(fundamentals.get("equity"))
        cash = num(fundamentals.get("cash"))
        short_debt = num(fundamentals.get("short_term_debt"))
        long_debt = num(fundamentals.get("long_term_debt"))

        if (
            None not in (equity, cash, short_debt, long_debt)
            and equity > 0
        ):
            ratio = (short_debt + long_debt - cash) / equity
            if ratio > 1.5:
                score -= 15
                reasons.append("Net borç/özkaynak 1,5 üzerinde")

    return {
        "score": max(0, min(100, score)),
        "status": "HESAPLANDI" if price is not None else "VERI_EKSIK",
        "reasons": reasons,
    }


def bist_session_open(now_utc=None):
    """Approximate BIST equity continuous session; official holidays are not modeled."""
    now_utc = now_utc or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    local = now_utc.astimezone(ZoneInfo("Europe/Istanbul"))
    return local.weekday() < 5 and time(10, 0) <= local.time().replace(tzinfo=None) <= time(18, 10)


def analyze(market, fundamentals, now_utc=None):
    companies = fundamentals.get("companies", {})
    if not isinstance(companies, dict):
        companies = {}

    results = []
    market_multiples = market_valuation_multiples(market, companies)

    for record in market.get("records", []):
        ticker = record.get("ticker")
        f = companies.get(ticker)

        quality = quality_motor(f)
        timing = technical_motor(record)
        valuation = valuation_motor(record, f or {}, market_multiples)
        risk = risk_motor(record, f)

        # Flow data is optional and never blocks the other motors.
        flow = {
            "score": None,
            "status": "VERI_YOK",
            "reasons": [
                "AKD/takas/kurum verisi bağlı değil.",
                "Bu eksiklik kalite, değerleme, zamanlama veya risk puanını bloke etmez.",
            ],
        }

        blockers = []

        if not f:
            blockers.append("Finansal tablo verisi yok")
        else:
            if not f.get("source_url") or not f.get("period"):
                blockers.append("Finansal tablo kaynak veya dönem bilgisi eksik")

        if quality.get("score") is None:
            blockers.append("Kalite puanı üretilemedi")

        if timing.get("score") is None:
            blockers.append("Teknik veri eksik")

        accepted_market_status = {
            "DELAYED_OR_END_OF_DAY",
            "15_MINUTE_INTRADAY_BEST_EFFORT",
            "MULTI_PROVIDER_DELAYED",
        }
        if market.get("market_data_status") not in accepted_market_status:
            blockers.append("Fiyat verisinin kaynağı/gecikme durumu doğrulanamadı")

        quote_age = num(record.get("quote_age_minutes"))
        quote_is_stale = (
            record.get("quote_interval") != "15m"
            or quote_age is None
            or quote_age > 240
            or record.get("quote_status") in {"STALE_LAST_KNOWN", "DELAYED_EOD_FALLBACK"}
        )
        session_open = bist_session_open(now_utc)
        quote_freshness = (
            "GECIKMIS_SEANS_ICI" if quote_is_stale and session_open
            else "SEANS_DISI_SON_FIYAT" if quote_is_stale
            else "GUNCEL_15DK"
        )
        if quote_is_stale and session_open:
            blockers.append("Seans açıkken 15 dakikalık fiyat akışı 4 saatten eski")
        # Outside the BIST session, a previous-session close is valid context
        # for analysis but cannot trigger a buy/sell signal. Keep it as a
        # freshness label, not a hard data blocker.

        try:
            reference_now = now_utc or datetime.now(timezone.utc)
            if reference_now.tzinfo is None:
                reference_now = reference_now.replace(tzinfo=timezone.utc)
            age = (reference_now.date() - date.fromisoformat(str(record.get("as_of"))[:10])).days
            if age < 0 or age > 5:
                blockers.append("Fiyat verisi 5 takvim gününden eski veya tarih hatalı")
        except (TypeError, ValueError):
            blockers.append("Fiyat verisinin tarihi okunamadı")

        if blockers:
            decision = "VERI_BEKLE"
        elif quality["score"] < 45 or risk["score"] < 30:
            decision = "UZAK_DUR"
        elif quote_is_stale:
            # Outside the session, stale quotes cannot trigger an actionable signal.
            decision = "IZLE_BEKLE"
        elif (
            valuation.get("discount_pct") is not None
            and valuation["discount_pct"] >= 30
            and quality["score"] >= 65
            and timing["score"] >= 55
        ):
            decision = "AL_ADAYI"
        elif (
            valuation.get("discount_pct") is not None
            and valuation["discount_pct"] <= -15
        ):
            decision = "SAT_INCELE"
        else:
            decision = "IZLE_BEKLE"

        results.append({
            "ticker": ticker,
            "price": record.get("price"),
            "as_of": record.get("as_of"),
            "decision": decision,
            "blockers": blockers,
            "quote_freshness": quote_freshness,
            "motors": {
                "quality": quality,
                "valuation": valuation,
                "timing": timing,
                "risk": risk,
                "flow": flow,
            },
        })

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "engine_version": "1.2.0",
        "source_market_generated_at": market.get("generated_at"),
        "market_data_status": market.get("market_data_status"),
        "fundamentals_as_of": fundamentals.get("as_of"),
        "valuation_reference": market_multiples,
        "record_count": len(results),
        "decision_policy": (
            "AKD/takas eksikliği kararları bloke etmez. "
            "Doğrulanmamış HBK veya referans F/K ile adil değer üretilmez. "
            "Eksik temel veri varsa AL/SAT kararı üretilmez."
        ),
        "records": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--fundamentals", default="data/fundamentals.json")
    parser.add_argument("--output", default="data/analysis.json")
    args = parser.parse_args()

    market = json.loads(
        Path(args.market).read_text(encoding="utf-8")
    )

    fundamentals_path = Path(args.fundamentals)
    fundamentals = (
        json.loads(fundamentals_path.read_text(encoding="utf-8"))
        if fundamentals_path.exists()
        else {"companies": {}, "as_of": None}
    )

    output = analyze(market, fundamentals)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    counts = {}
    for item in output["records"]:
        decision = item["decision"]
        counts[decision] = counts.get(decision, 0) + 1

    print(json.dumps({
        "output": args.output,
        "records": output["record_count"],
        "decisions": counts,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()


#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIST ANALİZ MERKEZİ PRO
Kalite | Gerçek Değer | Zamanlama | Risk | Piyasa Akışı

Veri ilkeleri:
- Eksik veri sıfır kabul edilmez.
- Kaynağı doğrulanmamış HBK ile doğrulanmış değer üretilmez.
- BIST geneli F/K yalnızca düşük güvenli tahmin olarak gösterilir.
- Günlük/gecikmeli fiyat canlı fiyat olarak etiketlenmez.
- AKD/takas verisi yoksa piyasa akışı VERI_YOK olarak kalır.
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ISTANBUL = ZoneInfo("Europe/Istanbul")


def num(value):
    """Geçerli sayıyı döndürür; eksik veya bozuk veriyi None yapar."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "."))
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def rounded(value, digits=2):
    value = num(value)
    return round(value, digits) if value is not None else None


def now_utc():
    return datetime.now(timezone.utc)


def parse_datetime(value):
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def parse_date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:10]).date()
    except (TypeError, ValueError):
        return None


def bist_session_open(moment=None):
    """Yaklaşık BIST pay piyasası seansı; resmi tatil takvimi içermez."""
    moment = moment or now_utc()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(ISTANBUL)

    if local.weekday() >= 5:
        return False

    current = local.hour * 60 + local.minute
    return 10 * 60 <= current <= 18 * 60 + 10


def quote_freshness(record, market=None, moment=None):
    """Fiyatın tazeliğini veri zamanına ve aralığına göre sınıflandırır."""
    market = market or {}
    moment = moment or now_utc()

    interval = str(
        record.get("quote_interval")
        or record.get("interval")
        or ""
    ).lower()

    status = str(
        record.get("quote_status")
        or market.get("quote_status")
        or market.get("market_data_status")
        or ""
    ).upper()

    age = num(record.get("quote_age_minutes"))
    quote_time = parse_datetime(
        record.get("quote_time")
        or record.get("price_time")
        or record.get("as_of")
    )

    if age is None and quote_time is not None:
        age = (moment - quote_time).total_seconds() / 60

    session_open = bist_session_open(moment)

    daily = (
        interval in ("1d", "1day", "d", "daily")
        or "EOD" in status
        or "END_OF_DAY" in status
        or "DELAYED_OR_END_OF_DAY" in status
        or "DELAYED_EOD" in status
    )

    stale_flag = (
        record.get("quote_stale") is True
        or record.get("is_stale") is True
        or "STALE" in status
    )

    if daily:
        return {
            "status": "GUNLUK_VEYA_GECIKMELI",
            "age_minutes": rounded(age, 1),
            "session_open": session_open,
            "usable_for_context": True,
            "usable_for_intraday_signal": False,
            "label": "Günlük veya gecikmeli fiyat",
        }

    if stale_flag:
        return {
            "status": "ESKI_FIYAT",
            "age_minutes": rounded(age, 1),
            "session_open": session_open,
            "usable_for_context": True,
            "usable_for_intraday_signal": False,
            "label": "Eski fiyat",
        }

    if age is None:
        return {
            "status": "ZAMAN_BILGISI_YOK",
            "age_minutes": None,
            "session_open": session_open,
            "usable_for_context": True,
            "usable_for_intraday_signal": False,
            "label": "Fiyat zamanı doğrulanamadı",
        }

    if age < -1:
        return {
            "status": "ZAMAN_HATASI",
            "age_minutes": rounded(age, 1),
            "session_open": session_open,
            "usable_for_context": False,
            "usable_for_intraday_signal": False,
            "label": "Fiyat zaman damgası hatalı",
        }

    if age <= 45:
        return {
            "status": "GUNCEL_GECIKMELI",
            "age_minutes": rounded(age, 1),
            "session_open": session_open,
            "usable_for_context": True,
            "usable_for_intraday_signal": True,
            "label": "Sağlayıcı zamanına göre güncel",
        }

    if not session_open:
        return {
            "status": "SEANS_DISI_SON_FIYAT",
            "age_minutes": rounded(age, 1),
            "session_open": False,
            "usable_for_context": True,
            "usable_for_intraday_signal": False,
            "label": "Seans dışı son fiyat",
        }

    return {
        "status": "GECIKMIS_SEANS_ICI",
        "age_minutes": rounded(age, 1),
        "session_open": True,
        "usable_for_context": False,
        "usable_for_intraday_signal": False,
        "label": "Seans içinde gecikmiş fiyat",
    }


def technical_motor(record):
    """Teknik görünüm; tek başına al/sat tavsiyesi değildir."""
    price = num(record.get("price"))
    ma20 = num(record.get("ma20"))
    ma50 = num(record.get("ma50"))
    ma200 = num(record.get("ma200"))
    rsi = num(record.get("rsi"))
    macd = num(record.get("macd_histogram"))

    if price is None or price <= 0:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "trend": "BELIRSIZ",
            "reasons": ["Geçerli fiyat verisi yok"],
        }

    score = 50
    reasons = []

    if ma20 is not None:
        if price > ma20:
            score += 8
            reasons.append("Fiyat MA20 üzerinde")
        else:
            score -= 8
            reasons.append("Fiyat MA20 altında")

    if ma50 is not None:
        if price > ma50:
            score += 10
            reasons.append("Fiyat MA50 üzerinde")
        else:
            score -= 10
            reasons.append("Fiyat MA50 altında")

    if ma200 is not None:
        if price > ma200:
            score += 12
            reasons.append("Fiyat MA200 üzerinde")
        else:
            score -= 12
            reasons.append("Fiyat MA200 altında")

    if rsi is not None:
        if 50 <= rsi <= 70:
            score += 8
            reasons.append("RSI pozitif bölgede")
        elif rsi > 70:
            score -= 3
            reasons.append("RSI aşırı alım bölgesinde")
        elif rsi < 30:
            score += 3
            reasons.append("RSI aşırı satım bölgesinde")
        else:
            reasons.append("RSI nötr bölgede")

    if macd is not None:
        if macd > 0:
            score += 8
            reasons.append("MACD histogram pozitif")
        elif macd < 0:
            score -= 8
            reasons.append("MACD histogram negatif")

    score = max(0, min(100, score))

    if score >= 70:
        trend = "GUCLU_YUKARI"
    elif score >= 55:
        trend = "YUKARI"
    elif score <= 30:
        trend = "GUCLU_ASAGI"
    elif score <= 45:
        trend = "ASAGI"
    else:
        trend = "YATAY"

    return {
        "status": "HESAPLANDI",
        "score": score,
        "trend": trend,
        "label": "Teknik trend değerlendirmesi; yatırım kararı değildir",
        "rsi": rounded(rsi),
        "macd_histogram": rounded(macd, 4),
        "reasons": reasons,
    }


def quality_motor(fundamental):
    """Finansal kaliteyi mevcut ve doğrulanabilir kalemlerle ölçer."""
    f = fundamental or {}

    ni = num(f.get("net_income"))
    equity = num(f.get("equity"))
    assets = num(f.get("total_assets"))
    ocf = num(f.get("operating_cash_flow"))
    capex = num(f.get("capex"))
    short_debt = num(f.get("short_term_debt"))
    long_debt = num(f.get("long_term_debt"))
    cash = num(f.get("cash"))

    metrics = {}
    reasons = []
    score = 50
    usable = 0

    if equity is not None:
        usable += 1
        if equity <= 0:
            return {
                "status": "SERMAYE_RISKI",
                "score": 0,
                "label": "Negatif veya sıfır özkaynak",
                "metrics": {"equity": rounded(equity)},
                "reasons": ["Özkaynak pozitif değil"],
            }
        if ni is not None:
            roe = ni / equity * 100
            metrics["roe_pct"] = rounded(roe)
            score += 15 if roe >= 20 else 8 if roe >= 12 else 0 if roe >= 5 else -12
            reasons.append("ROE hesaplandı")

    if assets is not None and assets > 0 and ni is not None:
        usable += 1
        roa = ni / assets * 100
        metrics["roa_pct"] = rounded(roa)
        score += 8 if roa >= 8 else 3 if roa >= 3 else -5
        reasons.append("ROA hesaplandı")

    if ocf is not None and capex is not None:
        usable += 1
        fcf = ocf - abs(capex)
        metrics["free_cash_flow"] = rounded(fcf)
        score += 12 if fcf > 0 else -12
        reasons.append("Yatırım harcamaları sonrası nakit akışı hesaplandı")

        if ni is not None and ni > 0:
            metrics["cash_conversion"] = rounded(ocf / ni, 2)
            if ocf >= ni:
                score += 5
            elif ocf < 0:
                score -= 8

    if short_debt is not None or long_debt is not None:
        usable += 1
        total_debt = (short_debt or 0) + (long_debt or 0)
        metrics["total_debt"] = rounded(total_debt)

        if cash is not None:
            net_debt = total_debt - cash
            metrics["net_debt"] = rounded(net_debt)
            if equity is not None and equity > 0:
                ratio = net_debt / equity * 100
                metrics["net_debt_equity_pct"] = rounded(ratio)
                score += 8 if ratio < 30 else 3 if ratio < 70 else -8 if ratio < 120 else -15

    if cash is not None and short_debt is not None and short_debt > 0:
        metrics["cash_short_debt_ratio"] = rounded(cash / short_debt, 2)

    score = max(0, min(100, score))

    if usable == 0:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "label": "Finansal veri yetersiz",
            "metrics": metrics,
            "reasons": ["Kalite puanı için yeterli finansal kalem yok"],
        }

    if usable < 2:
        status = "KISMI_VERI"
        label = "Sınırlı finansal veri"
    else:
        status = "HESAPLANDI"
        label = "Finansal kalite değerlendirmesi"

    return {
        "status": status,
        "score": score,
        "label": label,
        "metrics": metrics,
        "reasons": reasons,
        "period": f.get("period"),
        "as_of": f.get("as_of"),
        "source_url": f.get("source_url"),
    }


def market_valuation_multiples(market, fundamentals):
    """Pozitif kârlı şirketlerden düşük güvenli BIST geneli F/K referansı."""
    market_records = market.get("records", [])
    companies = fundamentals.get("companies", {})

    values = []

    for record in market_records:
        ticker = str(record.get("ticker", "")).upper()
        price = num(record.get("price"))
        f = companies.get(ticker, {})
        ni = num(f.get("net_income"))
        capital = num(f.get("paid_in_capital"))

        if price is None or price <= 0 or ni is None or ni <= 0:
            continue
        if capital is None or capital <= 0:
            continue

        # 9 aylık net kârın yıllıklandırılması kaba tahmindir.
        # Mevsimsellik ve tek seferlik gelirleri düzeltmez.
        estimated_eps = ni / capital * (4 / 3)
        if estimated_eps <= 0:
            continue

        pe = price / estimated_eps
        if 1 <= pe <= 50:
            values.append(pe)

    values.sort()

    if len(values) < 30:
        return {
            "status": "ORNEKLEM_YETERSIZ",
            "sample_count": len(values),
            "median_pe": None,
            "p25_pe": None,
            "p75_pe": None,
        }

    def percentile(data, fraction):
        index = (len(data) - 1) * fraction
        low = int(math.floor(index))
        high = int(math.ceil(index))
        if low == high:
            return data[low]
        return data[low] * (high - index) + data[high] * (index - low)

    return {
        "status": "CALCULATED_BIST_WIDE",
        "sample_count": len(values),
        "median_pe": rounded(percentile(values, 0.50), 2),
        "p25_pe": rounded(percentile(values, 0.25), 2),
        "p75_pe": rounded(percentile(values, 0.75), 2),
        "label": "Sektör ayrımı yapılmamış BIST geneli referansı",
    }


def valuation_motor(record, fundamental, market_multiples=None):
    """Kaynaklı HBK ve F/K ile değer; aksi halde açıkça tahmin."""
    f = fundamental or {}
    price = num(record.get("price"))

    reported_eps = num(f.get("reported_eps"))
    eps_source = f.get("reported_eps_source")
    reference_pe = num(f.get("reference_pe"))
    pe_source = f.get("reference_pe_source")

    if price is None or price <= 0:
        return {
            "status": "VERI_EKSIK",
            "fair_value": None,
            "discount_pct": None,
            "valuation_label": "Fiyat verisi yok",
            "confidence": "YOK",
        }

    if (
        reported_eps is not None
        and reported_eps > 0
        and eps_source
        and reference_pe is not None
        and reference_pe > 0
        and pe_source
    ):
        fair_value = reported_eps * reference_pe
        discount = (fair_value - price) / fair_value * 100

        return {
            "status": "HESAPLANDI_DOGRULANMIS_GIRDILER",
            "fair_value": rounded(fair_value),
            "discount_pct": rounded(discount),
            "valuation_label": "Kaynaklı HBK ve referans F/K ile hesaplandı",
            "confidence": "ORTA",
            "reported_eps": rounded(reported_eps, 4),
            "reference_pe": rounded(reference_pe, 2),
            "assumptions": [
                "HBK ve referans F/K için kaynak bilgisi mevcut",
                "Bu yöntem tek başına kesin yatırım değeri değildir",
            ],
        }

    # Doğrulanmamış EPS alanı gerçek HBK sayılmaz.
    # Yalnızca açıkça düşük güvenli BIST geneli tahmini yapılabilir.
    ni = num(f.get("net_income"))
    capital = num(f.get("paid_in_capital"))
    multiples = market_multiples or {}
    median_pe = num(multiples.get("median_pe"))

    if ni is not None and ni > 0 and capital is not None and capital > 0 and median_pe:
        estimated_eps = ni / capital * (4 / 3)

        if estimated_eps > 0:
            fair_value = estimated_eps * median_pe
            discount = (fair_value - price) / fair_value * 100

            return {
                "status": "CALCULATED_BIST_WIDE",
                "fair_value": rounded(fair_value),
                "discount_pct": rounded(discount),
                "valuation_label": "BIST geneli F/K ile düşük güvenli tahmin",
                "confidence": "DUSUK",
                "estimated_eps": rounded(estimated_eps, 4),
                "sample_count": multiples.get("sample_count"),
                "assumptions": [
                    "Bu HBK raporlanmış seyreltilmiş HBK değildir",
                    "9 aylık kâr 4/3 katsayısı ile yıllıklandırılmıştır",
                    "Mevsimsellik ve tek seferlik gelirler düzeltilmemiştir",
                    "BIST geneli F/K sektör farklarını yansıtmayabilir",
                ],
            }

    return {
        "status": "VERI_EKSIK",
        "fair_value": None,
        "discount_pct": None,
        "valuation_label": "Güvenilir değer hesabı için veri yetersiz",
        "confidence": "YOK",
        "assumptions": [
            "Kaynaklı HBK ve referans F/K bulunamadı",
            "Doğrulanmamış EPS tek başına değer hesabında kullanılmadı",
        ],
    }


def risk_motor(record, fundamental=None):
    f = fundamental or {}
    price = num(record.get("price"))
    atr = num(record.get("atr14"))
    high = num(record.get("high252"))
    volatility = num(record.get("volatility_annualized"))
    equity = num(f.get("equity"))
    cash = num(f.get("cash"))
    short_debt = num(f.get("short_term_debt"))
    long_debt = num(f.get("long_term_debt"))

    metrics = {}
    score = 50
    reasons = []

    if price is not None and price > 0 and atr is not None:
        atr_pct = atr / price * 100
        metrics["atr_pct"] = rounded(atr_pct)
        score += 8 if atr_pct < 2 else 0 if atr_pct < 4 else -10 if atr_pct < 6 else -18
        reasons.append("ATR bazlı fiyat oynaklığı hesaplandı")

    if price is not None and price > 0 and high is not None and high > 0:
        drawdown = (price / high - 1) * 100
        metrics["drawdown_from_high_pct"] = rounded(drawdown)
        if drawdown <= -40:
            score -= 10
        elif drawdown <= -20:
            score -= 5

    if volatility is not None:
        metrics["annualized_volatility_pct"] = rounded(volatility)
        score += 5 if volatility < 25 else 0 if volatility < 45 else -10

    if equity is not None and equity > 0:
        debt = (short_debt or 0) + (long_debt or 0)
        if short_debt is not None or long_debt is not None:
            net_debt = debt - (cash or 0)
            ratio = net_debt / equity * 100
            metrics["net_debt_equity_pct"] = rounded(ratio)
            score += 5 if ratio < 30 else 0 if ratio < 70 else -10 if ratio < 120 else -20

    score = max(0, min(100, score))

    return {
        "status": "HESAPLANDI" if metrics else "VERI_EKSIK",
        "score": score if metrics else None,
        "label": "Risk değerlendirmesi" if metrics else "Risk verisi yetersiz",
        "metrics": metrics,
        "reasons": reasons,
    }


def flow_motor(record, ownership=None):
    """AKD/takas/kurum akışı kaynağı yoksa sinyal üretmez."""
    data = ownership or {}
    ticker = str(record.get("ticker", "")).upper()
    item = data.get("companies", {}).get(ticker, {})

    if not item:
        return {
            "status": "VERI_YOK",
            "score": None,
            "label": "AKD/takas verisi bağlı değil",
            "reasons": ["Doğrulanmış kurum dağılımı veya takas verisi bulunamadı"],
        }

    score = num(item.get("score"))
    return {
        "status": "HESAPLANDI" if score is not None else "VERI_YOK",
        "score": max(0, min(100, score)) if score is not None else None,
        "label": "Piyasa akışı verisi" if score is not None else "Piyasa akışı puanı yok",
        "as_of": item.get("as_of"),
        "source_url": item.get("source_url"),
        "reasons": item.get("reasons", []),
    }


def analyze(market, fundamentals, ownership=None):
    """Bütün hisseleri analiz eder ve analysis.json şemasını üretir."""
    market = market or {}
    fundamentals = fundamentals or {}
    ownership = ownership or {}

    records = market.get("records", [])
    companies = fundamentals.get("companies", {})
    multiples = market_valuation_multiples(market, fundamentals)

    results = []
    counts = {
        "total": 0,
        "analyzed": 0,
        "waiting": 0,
        "buy_candidates": 0,
        "avoid": 0,
    }

    for record in records:
        ticker = str(record.get("ticker", "")).strip().upper()
        if not ticker:
            continue

        counts["total"] += 1
        price = num(record.get("price"))
        f = companies.get(ticker, {})

        quality = quality_motor(f)
        timing = technical_motor(record)
        valuation = valuation_motor(record, f, multiples)
        risk = risk_motor(record, f)
        flow = flow_motor(record, ownership)

        freshness = quote_freshness(record, market)

        blockers = []

        if price is None or price <= 0:
            blockers.append("GEÇERLİ_FİYAT_YOK")

        if quality.get("score") is None:
            blockers.append("KALİTE_VERİSİ_EKSİK")

        if timing.get("score") is None:
            blockers.append("TEKNİK_VERİ_EKSİK")

        if freshness["status"] == "GECIKMIS_SEANS_ICI":
            blockers.append("SEANS_AÇIKKEN_FİYAT_GECİKMİŞ")

        if freshness["status"] in ("ZAMAN_HATASI",):
            blockers.append("FİYAT_ZAMAN_DAMGASI_HATALI")

        q_score = quality.get("score")
        t_score = timing.get("score")
        r_score = risk.get("score")
        discount = valuation.get("discount_pct")

        if blockers:
            decision = "VERI_BEKLE"
        elif q_score is not None and q_score < 30:
            decision = "UZAK_DUR"
        elif r_score is not None and r_score < 20:
            decision = "UZAK_DUR"
        elif (
            valuation.get("confidence") in ("ORTA", "YUKSEK")
            and discount is not None
            and discount >= 30
            and q_score is not None
            and q_score >= 65
            and t_score is not None
            and t_score >= 55
            and (r_score is None or r_score >= 40)
            and freshness["usable_for_intraday_signal"]
        ):
            decision = "AL_ADAYI"
        elif discount is not None and discount <= -15:
            decision = "SAT_INCELE"
        else:
            decision = "IZLE"

        if decision == "VERI_BEKLE":
            counts["waiting"] += 1
        else:
            counts["analyzed"] += 1
        if decision == "AL_ADAYI":
            counts["buy_candidates"] += 1
        if decision == "UZAK_DUR":
            counts["avoid"] += 1

        results.append({
            "ticker": ticker,
            "price": price,
            "decision": decision,
            "blockers": blockers,
            "quote_freshness": freshness,
            "quality_score": q_score,
            "timing_score": t_score,
            "risk_score": r_score,
            "fair_value": valuation.get("fair_value"),
            "discount_pct": valuation.get("discount_pct"),
            "valuation_label": valuation.get("valuation_label"),
            "motors": {
                "quality": quality,
                "timing": timing,
                "valuation": valuation,
                "risk": risk,
                "flow": flow,
            },
        })

    return {
        "generated_at": now_utc().isoformat(),
        "source_market_generated_at": market.get("generated_at"),
        "source_fundamentals_as_of": fundamentals.get("as_of"),
        "market_data_status": market.get("market_data_status"),
        "valuation_reference": multiples,
        "counts": counts,
        "count": len(results),
        "records": results,
    }


def main():
    parser = argparse.ArgumentParser(description="BIST Analiz Merkezi PRO")
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--fundamentals", default="data/fundamentals.json")
    parser.add_argument("--ownership", default="data/ownership.json")
    parser.add_argument("--output", default="data/analysis.json")
    args = parser.parse_args()

    market_path = Path(args.market)
    fundamentals_path = Path(args.fundamentals)
    output_path = Path(args.output)

    if not market_path.exists():
        raise FileNotFoundError(f"Piyasa dosyası bulunamadı: {market_path}")

    market = json.loads(market_path.read_text(encoding="utf-8"))

    if fundamentals_path.exists():
        fundamentals = json.loads(
            fundamentals_path.read_text(encoding="utf-8")
        )
    else:
        fundamentals = {"companies": {}}

    ownership_path = Path(args.ownership)
    if ownership_path.exists():
        ownership = json.loads(
            ownership_path.read_text(encoding="utf-8")
        )
    else:
        ownership = {}

    result = analyze(market, fundamentals, ownership)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    temp_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temp_path.replace(output_path)

    print(
        "Analiz tamamlandı:",
        result["count"],
        "hisse |",
        "AL_ADAYI:",
        result["counts"]["buy_candidates"],
        "| VERI_BEKLE:",
        result["counts"]["waiting"],
    )


if __name__ == "__main__":
    main()

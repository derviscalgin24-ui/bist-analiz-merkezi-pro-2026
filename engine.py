
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
BIST ANALİZ MERKEZİ PRO
1. Kalite Motoru
2. Gerçek Değer Motoru
3. Zamanlama Motoru
4. Risk Kontrol Motoru
5. Piyasa Akışı Motoru

Eksik veri sıfır kabul edilmez.
Kaynağı olmayan HBK ile doğrulanmış değer üretilmez.
Gecikmeli fiyat canlı olarak etiketlenmez.
AKD/takas verisi yoksa piyasa akışı sinyali üretilmez.
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ISTANBUL = ZoneInfo("Europe/Istanbul")


# ---------------------------------------------------------
# GENEL YARDIMCILAR
# ---------------------------------------------------------

def num(value):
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


def bist_session_open(moment=None):
    moment = moment or datetime.now(timezone.utc)

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    local = moment.astimezone(ISTANBUL)

    if local.weekday() >= 5:
        return False

    minutes = local.hour * 60 + local.minute
    return 600 <= minutes <= 1090


def parse_datetime(value):
    if not value:
        return None

    try:
        text = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except (ValueError, TypeError):
        return None


def quote_freshness(record, market=None, moment=None):
    market = market or {}
    moment = moment or datetime.now(timezone.utc)

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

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
        or "END_OF_DAY" in status
        or "DELAYED_OR_END_OF_DAY" in status
        or "DELAYED_EOD" in status
        or "EOD" in status
    )

    stale = (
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

    if stale:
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


# ---------------------------------------------------------
# 1. TEKNİK ZAMANLAMA MOTORU
# ---------------------------------------------------------

def technical_motor(record):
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
            "reasons": ["Geçerli fiyat bulunamadı"],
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
        "label": "Teknik trend değerlendirmesi; tek başına alım sinyali değildir",
        "rsi": rounded(rsi),
        "macd_histogram": rounded(macd, 4),
        "reasons": reasons,
    }


# ---------------------------------------------------------
# 2. FİNANSAL KALİTE MOTORU
# ---------------------------------------------------------

def quality_motor(fundamental):
    f = fundamental or {}

    required_fields = (
        "net_income",
        "equity",
        "total_assets",
        "operating_cash_flow",
        "capex",
        "short_term_debt",
        "long_term_debt",
        "cash",
        "paid_in_capital",
    )

    missing_fields = [
        field for field in required_fields
        if num(f.get(field)) is None
    ]

    if missing_fields:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "label": "Finansal veri eksik",
            "missing_fields": missing_fields,
            "metrics": {},
            "reasons": [
                "Eksik finansal kalemler tamamlanmadan kalite puanı üretilmedi"
            ],
        }

    ni = num(f.get("net_income"))
    equity = num(f.get("equity"))
    assets = num(f.get("total_assets"))
    ocf = num(f.get("operating_cash_flow"))
    capex = num(f.get("capex"))
    short_debt = num(f.get("short_term_debt"))
    long_debt = num(f.get("long_term_debt"))
    cash = num(f.get("cash"))

    if equity <= 0:
        return {
            "status": "SERMAYE_RISKI",
            "score": 0,
            "label": "Negatif veya sıfır özkaynak",
            "metrics": {"equity": rounded(equity)},
            "reasons": ["Özkaynak pozitif değil"],
        }

    metrics = {}
    reasons = []
    score = 50

    if ni is not None:
        roe = ni / equity * 100
        metrics["roe_pct"] = rounded(roe)

        if roe >= 20:
            score += 15
        elif roe >= 12:
            score += 8
        elif roe >= 5:
            score += 0
        else:
            score -= 12

        reasons.append("ROE hesaplandı")

        if assets > 0:
            roa = ni / assets * 100
            metrics["roa_pct"] = rounded(roa)

            if roa >= 8:
                score += 8
            elif roa >= 3:
                score += 3
            else:
                score -= 5

            reasons.append("ROA hesaplandı")

    fcf = ocf - abs(capex)
    metrics["free_cash_flow"] = rounded(fcf)

    if fcf > 0:
        score += 12
    else:
        score -= 12

    reasons.append("Serbest nakit akışı hesaplandı")

    if ni > 0:
        metrics["cash_conversion"] = rounded(ocf / ni, 2)

        if ocf >= ni:
            score += 5
        elif ocf < 0:
            score -= 8

    total_debt = short_debt + long_debt
    net_debt = total_debt - cash

    metrics["total_debt"] = rounded(total_debt)
    metrics["net_debt"] = rounded(net_debt)
    metrics["net_debt_equity_pct"] = rounded(
        net_debt / equity * 100
    )

    ratio = net_debt / equity * 100

    if ratio < 30:
        score += 8
    elif ratio < 70:
        score += 3
    elif ratio < 120:
        score -= 8
    else:
        score -= 15

    metrics["cash_short_debt_ratio"] = (
        rounded(cash / short_debt, 2)
        if short_debt > 0 else None
    )

    score = max(0, min(100, score))

    return {
        "status": "HESAPLANDI",
        "score": score,
        "label": "Finansal kalite değerlendirmesi",
        "metrics": metrics,
        "reasons": reasons,
        "period": f.get("period"),
        "as_of": f.get("as_of"),
        "source_url": f.get("source_url"),
    }


# ---------------------------------------------------------
# 3. DEĞERLEME REFERANS MOTORU
# ---------------------------------------------------------

def market_valuation_multiples(market, fundamentals):
    records = market.get("records", [])

    # Hem {"companies": {...}} hem de doğrudan şirket sözlüğü kabul edilir.
    companies = fundamentals.get("companies", fundamentals)

    values = []

    for record in records:
        ticker = str(record.get("ticker", "")).upper()
        price = num(record.get("price"))

        f = companies.get(ticker, {})
        if not isinstance(f, dict):
            continue

        ni = num(f.get("net_income"))
        capital = num(f.get("paid_in_capital"))

        if price is None or price <= 0:
            continue

        if ni is None or ni <= 0:
            continue

        if capital is None or capital <= 0:
            continue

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

        return (
            data[low] * (high - index)
            + data[high] * (index - low)
        )

    return {
        "status": "CALCULATED_BIST_WIDE",
        "sample_count": len(values),
        "median_pe": rounded(percentile(values, 0.50)),
        "p25_pe": rounded(percentile(values, 0.25)),
        "p75_pe": rounded(percentile(values, 0.75)),
        "label": "Sektör ayrımı yapılmamış BIST geneli referansı",
    }


# ---------------------------------------------------------
# 4. GERÇEK DEĞER MOTORU
# ---------------------------------------------------------

def valuation_motor(record, fundamental, market_multiples=None):
    f = fundamental or {}
    price = num(record.get("price"))

    if price is None or price <= 0:
        return {
            "status": "VERI_EKSIK",
            "fair_value": None,
            "discount_pct": None,
            "valuation_label": "Veri yetersiz",
            "confidence": "YOK",
        }

    reported_eps = num(f.get("reported_eps"))
    eps_source = f.get("reported_eps_source")
    reference_pe = num(f.get("reference_pe"))
    pe_source = f.get("reference_pe_source")

    # Yalnızca kaynak bilgisi bulunan HBK ve F/K kullanılır.
    if (
        reported_eps is not None
        and reported_eps > 0
        and eps_source
        and reference_pe is not None
        and reference_pe > 0
        and pe_source
    ):
        fair_value = reported_eps * reference_pe

        # Test ve mevcut uygulama sözleşmesi:
        # Gerçek değer / mevcut fiyat - 1 = yükseliş potansiyeli.
        discount = (fair_value / price - 1) * 100

        return {
            "status": "HESAPLANDI_DOGRULANMIS_GIRDILER",
            "fair_value": rounded(fair_value),
            "discount_pct": rounded(discount),
            "valuation_label": "Kaynaklı HBK ve referans F/K ile hesaplandı",
            "confidence": "ORTA",
            "reported_eps": rounded(reported_eps, 4),
            "reference_pe": rounded(reference_pe),
            "assumptions": [
                "HBK ve referans F/K için kaynak bilgisi mevcut",
                "Bu yöntem tek başına kesin yatırım değeri değildir",
            ],
        }

    # Kaynaklı HBK yoksa ancak açıkça tahmini yöntem kullanılabilir.
    ni = num(f.get("net_income"))
    capital = num(f.get("paid_in_capital"))

    multiples = market_multiples or {}
    median_pe = num(multiples.get("median_pe"))

    if (
        ni is not None
        and ni > 0
        and capital is not None
        and capital > 0
        and median_pe is not None
        and median_pe > 0
    ):
        estimated_eps = ni / capital * (4 / 3)

        if estimated_eps > 0:
            fair_value = estimated_eps * median_pe
            discount = (fair_value / price - 1) * 100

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
        "valuation_label": "Veri yetersiz",
        "confidence": "YOK",
        "assumptions": [
            "Kaynaklı HBK ve referans F/K bulunamadı",
            "Doğrulanmamış EPS tek başına değer hesabında kullanılmadı",
        ],
    }


# ---------------------------------------------------------
# 5. RİSK MOTORU
# ---------------------------------------------------------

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
    reasons = []
    score = 50

    if price is not None and price > 0 and atr is not None:
        atr_pct = atr / price * 100
        metrics["atr_pct"] = rounded(atr_pct)

        if atr_pct < 2:
            score += 8
        elif atr_pct >= 6:
            score -= 18
        elif atr_pct >= 4:
            score -= 10

        reasons.append("ATR bazlı oynaklık hesaplandı")

    if price is not None and price > 0 and high is not None and high > 0:
        drawdown = (price / high - 1) * 100
        metrics["drawdown_from_high_pct"] = rounded(drawdown)

        if drawdown <= -40:
            score -= 10
        elif drawdown <= -20:
            score -= 5

    if volatility is not None:
        metrics["annualized_volatility_pct"] = rounded(volatility)

        if volatility < 25:
            score += 5
        elif volatility >= 45:
            score -= 10

    if equity is not None and equity > 0:
        if short_debt is not None or long_debt is not None:
            debt = (short_debt or 0) + (long_debt or 0)
            net_debt = debt - (cash or 0)
            ratio = net_debt / equity * 100

            metrics["net_debt_equity_pct"] = rounded(ratio)

            if ratio < 30:
                score += 5
            elif ratio >= 120:
                score -= 20
            elif ratio >= 70:
                score -= 10

    score = max(0, min(100, score))

    return {
        "status": "HESAPLANDI" if metrics else "VERI_EKSIK",
        "score": score if metrics else None,
        "label": "Risk değerlendirmesi" if metrics else "Risk verisi yetersiz",
        "metrics": metrics,
        "reasons": reasons,
    }


# ---------------------------------------------------------
# 6. PİYASA AKIŞI MOTORU
# ---------------------------------------------------------

def flow_motor(record, ownership=None):
    data = ownership or {}
    ticker = str(record.get("ticker", "")).upper()

    companies = data.get("companies", {})
    item = companies.get(ticker, {})

    if not item:
        return {
            "status": "VERI_YOK",
            "score": None,
            "label": "AKD/takas verisi bağlı değil",
            "reasons": [
                "Doğrulanmış kurum dağılımı veya takas verisi bulunamadı"
            ],
        }

    score = num(item.get("score"))

    return {
        "status": "HESAPLANDI" if score is not None else "VERI_YOK",
        "score": (
            max(0, min(100, score))
            if score is not None else None
        ),
        "label": "Piyasa akışı verisi" if score is not None else "Piyasa akışı puanı yok",
        "as_of": item.get("as_of"),
        "source_url": item.get("source_url"),
        "reasons": item.get("reasons", []),
    }


# ---------------------------------------------------------
# TÜM MOTORLARI ÇALIŞTIR
# ---------------------------------------------------------

def analyze(market, fundamentals, ownership=None, now_utc=None):
    market = market or {}
    fundamentals = fundamentals or {}
    ownership = ownership or {}

    moment = now_utc or datetime.now(timezone.utc)

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    records = market.get("records", [])
    companies = fundamentals.get("companies", {})

    multiples = market_valuation_multiples(
        market,
        fundamentals,
    )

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
        fundamental = companies.get(ticker, {})

        quality = quality_motor(fundamental)
        timing = technical_motor(record)
        valuation = valuation_motor(
            record,
            fundamental,
            multiples,
        )
        risk = risk_motor(record, fundamental)
        flow = flow_motor(record, ownership)

        freshness = quote_freshness(
            record,
            market,
            moment=moment,
        )

        blockers = []

        if price is None or price <= 0:
            blockers.append("GECERLI_FIYAT_YOK")

        if quality.get("score") is None:
            blockers.append("KALITE_VERISI_EKSIK")

        if timing.get("score") is None:
            blockers.append("TEKNIK_VERI_EKSIK")

        if freshness["status"] == "GECIKMIS_SEANS_ICI":
            blockers.append("SEANS_ACIKKEN_FIYAT_GECIKMIS")

        if freshness["status"] == "ZAMAN_HATASI":
            blockers.append("FIYAT_ZAMAN_DAMGASI_HATALI")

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
        "generated_at": moment.isoformat(),
        "source_market_generated_at": market.get("generated_at"),
        "source_fundamentals_as_of": fundamentals.get("as_of"),
        "market_data_status": market.get("market_data_status"),
        "valuation_reference": multiples,
        "counts": counts,
        "count": len(results),
        "records": results,
    }


# ---------------------------------------------------------
# KOMUT SATIRI
# ---------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="BIST Analiz Merkezi PRO"
    )

    parser.add_argument(
        "--market",
        default="data/market.json",
    )

    parser.add_argument(
        "--fundamentals",
        default="data/fundamentals.json",
    )

    parser.add_argument(
        "--ownership",
        default="data/ownership.json",
    )

    parser.add_argument(
        "--output",
        default="data/analysis.json",
    )

    args = parser.parse_args()

    market_path = Path(args.market)
    fundamentals_path = Path(args.fundamentals)
    ownership_path = Path(args.ownership)
    output_path = Path(args.output)

    if not market_path.exists():
        raise FileNotFoundError(
            f"Piyasa dosyası bulunamadı: {market_path}"
        )

    market = json.loads(
        market_path.read_text(encoding="utf-8")
    )

    if fundamentals_path.exists():
        fundamentals = json.loads(
            fundamentals_path.read_text(encoding="utf-8")
        )
    else:
        fundamentals = {"companies": {}}

    if ownership_path.exists():
        ownership = json.loads(
            ownership_path.read_text(encoding="utf-8")
        )
    else:
        ownership = {}

    result = analyze(
        market,
        fundamentals,
        ownership,
    )

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temp_path = output_path.with_suffix(
        output_path.suffix + ".tmp"
    )

    temp_path.write_text(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
        ),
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
        "| UZAK_DUR:",
        result["counts"]["avoid"],
    )


if __name__ == "__main__":
    main()


#!/usr/bin/env python3
"""BIST Analiz Merkezi PRO - Beş motorlu analiz çekirdeği."""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ISTANBUL = ZoneInfo("Europe/Istanbul")

ACCEPTED_MARKET_STATUSES = {
    "DELAYED_OR_END_OF_DAY",
    "15_MINUTE_INTRADAY_BEST_EFFORT",
    "MULTI_PROVIDER_DELAYED",
    "MULTI_PROVIDER_PARTIAL",
    "MULTI_PROVIDER_OK",
    "OK",
}


def num(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def rounded(value, digits=2):
    value = num(value)
    return round(value, digits) if value is not None else None


def bist_session_open(now_utc=None):
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    local = now.astimezone(ISTANBUL)

    if local.weekday() >= 5:
        return False

    minute = local.hour * 60 + local.minute
    return 10 * 60 <= minute <= 18 * 60 + 15


def quote_freshness(record, market, now_utc=None):
    interval = str(record.get("quote_interval") or "").lower()
    status = str(record.get("quote_status") or "").upper()
    age = num(record.get("quote_age_minutes"))
    session_open = bist_session_open(now_utc)

    if interval in {"1d", "1day", "daily"}:
        return "GUNLUK_GECIKMELI"

    if interval in {"15m", "15min", "15-minute"}:
        if age is not None and 0 <= age <= 45:
            return "GUNCEL_15DK"
        if not session_open:
            return "SEANS_DISI_SON_FIYAT"
        return "GECIKMIS_SEANS_ICI"

    if "STALE" in status or "PRESERVED" in status:
        return "ESKI_KORUNAN_FIYAT"

    market_status = str(
        market.get("market_data_status") or ""
    ).upper()

    if market_status in ACCEPTED_MARKET_STATUSES:
        return "GUNLUK_VEYA_GECIKMELI"

    return "ZAMAN_BILGISI_YOK"


def technical_motor(record):
    price = num(record.get("price"))
    rsi = num(record.get("rsi"))
    ma20 = num(record.get("ma20"))
    ma50 = num(record.get("ma50"))
    ma200 = num(record.get("ma200"))
    macd_hist = num(record.get("macd_histogram"))

    if price is None or price <= 0:
        return {
            "status": "VERI_YOK",
            "score": None,
            "trend": "BELIRSIZ",
            "reasons": ["Geçerli fiyat bulunamadı."],
        }

    score = 50
    reasons = []

    for ma, points, label in (
        (ma20, 8, "MA20"),
        (ma50, 10, "MA50"),
        (ma200, 12, "MA200"),
    ):
        if ma is not None:
            if price > ma:
                score += points
                reasons.append(f"Fiyat {label} üzerinde.")
            else:
                score -= points
                reasons.append(f"Fiyat {label} altında.")

    if rsi is not None:
        if 50 <= rsi <= 68:
            score += 8
            reasons.append("RSI pozitif bölgede.")
        elif rsi > 75:
            score -= 5
            reasons.append("RSI aşırı alım bölgesinde.")
        elif rsi < 30:
            score += 3
            reasons.append("RSI aşırı satım bölgesinde; dönüş teyidi gerekir.")
        elif rsi < 45:
            score -= 5
            reasons.append("RSI zayıf.")

    if macd_hist is not None:
        if macd_hist > 0:
            score += 8
            reasons.append("MACD histogramı pozitif.")
        elif macd_hist < 0:
            score -= 8
            reasons.append("MACD histogramı negatif.")

    score = max(0, min(100, score))

    if score >= 70:
        trend = "GUCLU_YUKARI"
    elif score >= 58:
        trend = "YUKARI"
    elif score <= 35:
        trend = "ASAGI"
    else:
        trend = "YATAY_KARISIK"

    return {
        "status": "HESAPLANDI",
        "score": score,
        "trend": trend,
        "reasons": reasons,
        "signal_scope": "TEKNIK_TREND; TEK BASINA AL/SAT TAVSIYESI DEGIL",
    }


def quality_motor(fundamentals):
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

    equity = values["equity"]

    if equity is not None and equity <= 0:
        return {
            "status": "SERMAYE_RISKI",
            "score": 0,
            "reasons": ["Özkaynak sıfır veya negatif."],
            "metrics": {"equity": equity},
            "missing_fields": missing,
        }

    if missing:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "reasons": ["Kalite puanı için gerekli finansal kalemler eksik."],
            "metrics": {},
            "missing_fields": missing,
        }

    net_income = values["net_income"]
    assets = values["total_assets"]
    ocf = values["operating_cash_flow"]
    capex = abs(values["capex"])
    short_debt = values["short_term_debt"]
    long_debt = values["long_term_debt"]
    cash = values["cash"]

    net_debt = short_debt + long_debt - cash
    fcf = ocf - capex
    roe = net_income / equity if equity else None
    roa = net_income / assets if assets and assets > 0 else None
    net_debt_equity = net_debt / equity if equity else None
    cash_debt = (
        cash / (short_debt + long_debt)
        if short_debt + long_debt > 0 else None
    )
    cash_conversion = ocf / net_income if net_income > 0 else None

    score = 50
    reasons = []

    if net_income > 0:
        score += 10
        reasons.append("Net kâr pozitif.")
    else:
        score -= 15
        reasons.append("Net zarar mevcut.")

    if roe is not None:
        if roe >= 0.20:
            score += 12
            reasons.append("Özkaynak kârlılığı güçlü.")
        elif roe >= 0.10:
            score += 6
            reasons.append("Özkaynak kârlılığı makul.")
        elif roe < 0:
            score -= 10
            reasons.append("Özkaynak kârlılığı negatif.")

    if roa is not None:
        if roa >= 0.08:
            score += 8
        elif roa < 0.02:
            score -= 5

    if fcf > 0:
        score += 10
        reasons.append("Serbest nakit akışı pozitif.")
    else:
        score -= 10
        reasons.append("Serbest nakit akışı negatif.")

    if net_debt_equity is not None:
        if net_debt_equity <= 0:
            score += 8
            reasons.append("Net nakit pozisyonu.")
        elif net_debt_equity <= 0.5:
            score += 5
            reasons.append("Net borç/özkaynak makul.")
        elif net_debt_equity > 1.5:
            score -= 10
            reasons.append("Net borç/özkaynak yüksek.")

    if cash_conversion is not None:
        if cash_conversion >= 1:
            score += 5
            reasons.append("Kâr nakit akışıyla destekleniyor.")
        elif cash_conversion < 0.5:
            score -= 5
            reasons.append("Kârın nakde dönüşümü zayıf.")

    score = max(0, min(100, score))

    return {
        "status": "HESAPLANDI",
        "score": score,
        "reasons": reasons,
        "missing_fields": [],
        "metrics": {
            "roe_pct": rounded(roe * 100),
            "roa_pct": rounded(roa * 100),
            "free_cash_flow": rounded(fcf),
            "net_debt": rounded(net_debt),
            "net_debt_equity": rounded(net_debt_equity),
            "cash_debt_ratio": rounded(cash_debt),
            "cash_conversion": rounded(cash_conversion),
        },
    }


def market_valuation_multiples(market, companies):
    multiples = []

    for record in market.get("records", []):
        ticker = str(record.get("ticker") or "").upper()
        price = num(record.get("price"))
        company = companies.get(ticker, {})

        net_income = num(company.get("net_income"))
        capital = num(company.get("paid_in_capital"))

        if (
            price is None or price <= 0
            or net_income is None or net_income <= 0
            or capital is None or capital <= 0
        ):
            continue

        estimated_eps = (net_income / capital) * (4 / 3)
        if estimated_eps <= 0:
            continue

        pe = price / estimated_eps
        if 1 <= pe <= 50:
            multiples.append(pe)

    if len(multiples) < 30:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "sample_count": len(multiples),
            "reference_pe": None,
            "reference_pe_source": None,
        }

    multiples.sort()
    middle = len(multiples) // 2

    if len(multiples) % 2:
        median = multiples[middle]
    else:
        median = (
            multiples[middle - 1] + multiples[middle]
        ) / 2

    return {
        "status": "CALCULATED_BIST_WIDE",
        "sample_count": len(multiples),
        "reference_pe": round(median, 4),
        "reference_pe_source": (
            "Mevcut analiz evreninin pozitif kârlı şirketlerinin "
            "BIST geneli medyan F/K değeri"
        ),
        "scope": "BIST_GENELI; SEKTOR_CARPANI_DEGIL",
    }


def valuation_motor(record, fundamentals, market_refs=None):
    price = num(record.get("price"))
    reported_eps = num(fundamentals.get("reported_eps"))
    eps_source = fundamentals.get("reported_eps_source")
    reference_pe = num(fundamentals.get("reference_pe"))
    pe_source = fundamentals.get("reference_pe_source")

    if (
        price is not None and price > 0
        and reported_eps is not None and reported_eps > 0
        and eps_source
        and reference_pe is not None and reference_pe > 0
        and pe_source
    ):
        fair_value = reported_eps * reference_pe
        discount = (fair_value / price - 1) * 100

        return {
            "status": "HESAPLANDI_RAPORLANMIS_HBK",
            "fair_value": rounded(fair_value),
            "discount_pct": rounded(discount),
            "valuation_label": (
                "Çok ucuz" if discount >= 40 else
                "Ucuz" if discount >= 20 else
                "Makul" if discount >= -10 else
                "Pahalı"
            ),
            "confidence": "KAYNAKLI",
            "estimated_eps": None,
            "assumptions": [
                "Raporlanmış HBK kullanıldı.",
                "Referans F/K kaynağı finansal veri içinde belirtilmiştir.",
                "Bu hesap tek başına yatırım kararı değildir.",
            ],
        }

    if market_refs and market_refs.get("status") == "CALCULATED_BIST_WIDE":
        net_income = num(fundamentals.get("net_income"))
        capital = num(fundamentals.get("paid_in_capital"))
        ref_pe = num(market_refs.get("reference_pe"))

        if (
            price is not None and price > 0
            and net_income is not None and net_income > 0
            and capital is not None and capital > 0
            and ref_pe is not None and ref_pe > 0
        ):
            estimated_eps = (net_income / capital) * (4 / 3)
            fair_value = estimated_eps * ref_pe
            discount = (fair_value / price - 1) * 100

            return {
                "status": "HESAPLANDI_TAHMIN",
                "fair_value": rounded(fair_value),
                "discount_pct": rounded(discount),
                "valuation_label": (
                    "Çok ucuz" if discount >= 40 else
                    "Ucuz" if discount >= 20 else
                    "Makul" if discount >= -10 else
                    "Pahalı"
                ),
                "confidence": "DUSUK",
                "estimated_eps": rounded(estimated_eps, 4),
                "reference_pe": rounded(ref_pe, 4),
                "sample_count": market_refs.get("sample_count"),
                "assumptions": [
                    "HBK, dönem net kârı / ödenmiş sermaye yaklaşımıyla tahmin edilmiştir.",
                    "9 aylık kâr 4/3 katsayısıyla yıllıklandırılmıştır.",
                    "Bu değer raporlanmış seyreltilmiş HBK değildir.",
                    "Referans çarpan BIST geneli medyan F/K değeridir; sektör çarpanı değildir.",
                    "Mevsimsellik ve tek seferlik gelirler tahmini bozabilir.",
                ],
            }

    return {
        "status": "VERI_YETERSIZ",
        "fair_value": None,
        "discount_pct": None,
        "valuation_label": "Veri yetersiz",
        "confidence": "YOK",
        "estimated_eps": None,
        "assumptions": [
            "Kaynağı doğrulanmış raporlanmış HBK ve referans çarpan bulunamadı.",
            "BIST geneli tahmini değerleme için yeterli örneklem veya finansal veri yok.",
        ],
    }


def risk_motor(record, fundamentals):
    price = num(record.get("price"))
    atr_pct = num(record.get("atr_pct"))
    drawdown = num(record.get("drawdown252_pct"))
    volatility = num(record.get("volatility20_annualized_pct"))

    equity = num(fundamentals.get("equity"))
    short_debt = num(fundamentals.get("short_term_debt"))
    long_debt = num(fundamentals.get("long_term_debt"))
    cash = num(fundamentals.get("cash"))

    score = 50
    reasons = []
    missing = []

    if price is None or price <= 0:
        missing.append("price")

    if atr_pct is None:
        missing.append("atr_pct")
    elif atr_pct > 6:
        score -= 15
        reasons.append("Günlük fiyat oynaklığı yüksek.")
    elif atr_pct < 2:
        score += 5

    if drawdown is None:
        missing.append("drawdown252_pct")
    elif drawdown <= -50:
        score -= 15
        reasons.append("252 günlük zirveye göre düşüş çok derin.")
    elif drawdown <= -25:
        score -= 8
        reasons.append("Zirveden düşüş yüksek.")

    if volatility is None:
        missing.append("volatility20_annualized_pct")
    elif volatility > 70:
        score -= 15
        reasons.append("Yıllıklandırılmış oynaklık yüksek.")
    elif volatility < 25:
        score += 5

    if equity is not None and equity > 0:
        if None not in (short_debt, long_debt, cash):
            net_debt_equity = (
                short_debt + long_debt - cash
            ) / equity
            if net_debt_equity > 1.5:
                score -= 10
                reasons.append("Net borç/özkaynak yüksek.")
    elif equity is not None and equity <= 0:
        score -= 20
        reasons.append("Özkaynak negatif veya sıfır.")

    score = max(0, min(100, score))

    return {
        "status": "HESAPLANDI" if not missing else "KISMEN_HESAPLANDI",
        "score": score if len(missing) < 4 else None,
        "reasons": reasons,
        "missing_fields": missing,
    }


def analyze(market, fundamentals, now_utc=None):
    records = market.get("records", [])
    companies = fundamentals.get("companies", {})

    if not isinstance(companies, dict):
        companies = {}

    market_status = str(
        market.get("market_data_status") or ""
    ).upper()

    refs = market_valuation_multiples(market, companies)
    output = []

    for record in records:
        ticker = str(record.get("ticker") or "").upper()
        company = companies.get(ticker, {})
        price = num(record.get("price"))

        quality = quality_motor(company)
        technical = technical_motor(record)
        valuation = valuation_motor(record, company, refs)
        risk = risk_motor(record, company)

        freshness = quote_freshness(record, market, now_utc)
        session_open = bist_session_open(now_utc)

        blockers = []

        if price is None or price <= 0:
            blockers.append("Geçerli fiyat verisi yok.")

        if (
            market_status
            and market_status not in ACCEPTED_MARKET_STATUSES
        ):
            blockers.append("Piyasa veri kaynağı veya durumu doğrulanamadı.")

        if quality["status"] == "VERI_EKSIK":
            blockers.append("Finansal kalite değerlendirmesi için veri eksik.")

        if technical["score"] is None:
            blockers.append("Teknik analiz için yeterli veri yok.")

        if freshness == "GECIKMIS_SEANS_ICI":
            blockers.append("Seans açıkken fiyat teklifi güncel değil.")

        if freshness in {"ESKI_KORUNAN_FIYAT", "ZAMAN_BILGISI_YOK"}:
            blockers.append("Fiyat zaman bilgisi doğrulanamadı.")

        if session_open and freshness in {
            "GUNLUK_GECIKMELI",
            "GUNLUK_VEYA_GECIKMELI",
            "SEANS_DISI_SON_FIYAT",
        }:
            blockers.append(
                "Seans içinde günlük veya gecikmeli fiyatla karar üretilemez."
            )

        flow = {
            "status": "VERI_YOK",
            "score": None,
            "reasons": ["Doğrulanmış AKD/takas verisi bağlı değil."],
        }

        decision = "IZLE"

        if blockers:
            decision = "VERI_BEKLE"

        elif freshness == "SEANS_DISI_SON_FIYAT":
            decision = "IZLE"

        elif (
            valuation.get("status") == "HESAPLANDI_RAPORLANMIS_HBK"
            and valuation.get("discount_pct") is not None
            and valuation["discount_pct"] >= 30
            and quality.get("score") is not None
            and quality["score"] >= 65
            and technical.get("score") is not None
            and technical["score"] >= 55
            and risk.get("score") is not None
            and risk["score"] >= 40
            and freshness == "GUNCEL_15DK"
        ):
            decision = "AL_ADAYI"

        elif (
            valuation.get("discount_pct") is not None
            and valuation["discount_pct"] <= -15
            and freshness == "GUNCEL_15DK"
        ):
            decision = "SAT_INCELE"

        output.append({
            "ticker": ticker,
            "price": price,
            "decision": decision,
            "blockers": blockers,
            "quote_freshness": freshness,
            "motors": {
                "quality": quality,
                "timing": technical,
                "valuation": valuation,
                "risk": risk,
                "flow": flow,
            },
        })

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_market_generated_at": market.get("generated_at"),
        "source_fundamentals_as_of": fundamentals.get("as_of"),
        "market_data_status": market_status,
        "record_count": len(output),
        "records": output,
    }


def main():
    parser = argparse.ArgumentParser(
        description="BIST PRO analiz motoru"
    )
    parser.add_argument("--market", default="data/market.json")
    parser.add_argument("--fundamentals", default="data/fundamentals.json")
    parser.add_argument("--output", default="data/analysis.json")
    args = parser.parse_args()

    market_path = Path(args.market)
    fundamentals_path = Path(args.fundamentals)
    output_path = Path(args.output)

    if not market_path.exists():
        raise FileNotFoundError(
            f"Piyasa dosyası bulunamadı: {market_path}"
        )

    if not fundamentals_path.exists():
        raise FileNotFoundError(
            f"Finansal veri dosyası bulunamadı: {fundamentals_path}"
        )

    market = json.loads(market_path.read_text(encoding="utf-8"))
    fundamentals = json.loads(
        fundamentals_path.read_text(encoding="utf-8")
    )

    result = analyze(market, fundamentals)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(result, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    temporary.replace(output_path)

    print("Analiz tamamlandı:", result["record_count"], "hisse")


if __name__ == "__main__":
    main()

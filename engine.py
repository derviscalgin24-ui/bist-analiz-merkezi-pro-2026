
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
BIST ANALİZ MERKEZİ PRO

1. Kalite Motoru
2. Gerçek Değer Motoru
3. Zamanlama Motoru
4. Risk Kontrol Motoru
5. Piyasa Akışı Motoru

İlkeler:
- Eksik veri sıfır kabul edilmez.
- Günlük veri canlı veri olarak gösterilmez.
- Tahmini değerleme doğrulanmış değerleme sayılmaz.
- Kaynağı olmayan finansal oran üretilmez.
- AL_ADAYI için kalite, değerleme, zamanlama ve risk koşulları birlikte aranır.
"""

import argparse
import json
import math
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path


ENGINE_VERSION = "2.0.0"

QUALITY_REQUIRED = (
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


# ---------------------------------------------------------
# GENEL YARDIMCILAR
# ---------------------------------------------------------

def num(value):
    """Sayıya güvenli dönüşüm. Eksik veya geçersiz veri None döner."""
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, (int, float)):
        result = float(value)
        return result if math.isfinite(result) else None

    text = str(value).strip()
    if not text or text.lower() in {
        "none", "null", "nan", "n/a", "-", "—", "veri yok"
    }:
        return None

    text = text.replace("₺", "").replace("TL", "").replace(" ", "")

    # Türkçe sayı biçimi: 1.234.567,89
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    elif text.count(".") > 1:
        parts = text.split(".")
        if all(len(part) == 3 for part in parts[1:]):
            text = "".join(parts)

    try:
        result = float(text)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def first_value(data, *keys):
    if not isinstance(data, dict):
        return None
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def get_number(data, *keys):
    return num(first_value(data, *keys))


def parse_datetime(value):
    if value is None:
        return None

    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (ValueError, OSError, OverflowError):
            return None

    text = str(value).strip()
    if not text:
        return None

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        pass

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y",
    ):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    return None


def utc_now():
    return datetime.now(timezone.utc)


def safe_ratio(numerator, denominator):
    a = num(numerator)
    b = num(denominator)
    if a is None or b is None or b == 0:
        return None
    return a / b


def clamp(value, low=0, high=100):
    if value is None:
        return None
    return max(low, min(high, value))


def median(values):
    valid = [num(x) for x in values]
    valid = [x for x in valid if x is not None]
    return statistics.median(valid) if valid else None


def normalize_ticker(record):
    return str(
        first_value(record, "ticker", "symbol", "code", "hisse") or ""
    ).upper().replace(".IS", "").strip()


def extract_records(market):
    if isinstance(market, list):
        return market
    if not isinstance(market, dict):
        return []

    records = market.get("records")
    if isinstance(records, list):
        return records

    stocks = market.get("stocks")
    if isinstance(stocks, list):
        return stocks

    return []


def extract_companies(fundamentals):
    if not isinstance(fundamentals, dict):
        return {}

    companies = fundamentals.get("companies")
    if isinstance(companies, dict):
        return companies

    return fundamentals


def find_company(companies, ticker):
    if not isinstance(companies, dict):
        return {}

    company = companies.get(ticker)
    if isinstance(company, dict):
        return company

    company = companies.get(ticker + ".IS")
    if isinstance(company, dict):
        return company

    for key, value in companies.items():
        if normalize_ticker({"ticker": key}) == ticker:
            if isinstance(value, dict):
                return value

    return {}


# ---------------------------------------------------------
# FİYAT VE VERİ GÜVENİLİRLİĞİ
# ---------------------------------------------------------

def quote_timestamp(record, market=None):
    market = market or {}

    value = first_value(
        record,
        "quote_time",
        "price_time",
        "last_price_time",
        "timestamp",
        "updated_at",
        "datetime",
    )

    if value is None:
        value = first_value(
            market,
            "quote_generated_at",
            "generated_at",
            "updated_at",
        )

    return parse_datetime(value)


def quote_interval(record):
    return str(
        first_value(record, "interval", "timeframe", "quote_interval") or ""
    ).lower()


def quote_status(record):
    return str(
        first_value(record, "quote_status", "status", "data_status") or ""
    ).upper()


def quote_freshness_details(record, market=None, moment=None):
    """
    Fiyatın güncelliğini belirler.

    Günlük kapanış:
        Günlük analiz için kullanılabilir, canlı sinyal değildir.

    Seans içi:
        En fazla 45 dakika yaşındaki veri güncel kabul edilir.

    Günlük sinyal:
        Son fiyat zamanı 72 saatten eski değilse kullanılabilir.
        Resmî tatil takvimi ayrıca doğrulanmadığı için bu bir
        teknik zaman kontrolüdür; tatil doğrulaması değildir.
    """
    market = market or {}
    moment = moment or utc_now()

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)

    interval = quote_interval(record)
    status = quote_status(record)

    daily = (
        interval in {"1d", "1day", "d", "daily"}
        or any(x in status for x in (
            "END_OF_DAY",
            "DELAYED_OR_END_OF_DAY",
            "DELAYED_EOD",
            "EOD",
            "DAILY",
        ))
    )

    stamp = quote_timestamp(record, market)

    if stamp is None:
        return {
            "status": "ZAMAN_BILGISI_YOK",
            "age_minutes": None,
            "usable_for_context": False,
            "usable_for_intraday_signal": False,
            "usable_for_daily_signal": False,
            "signal_basis": None,
            "reason": "Fiyat zaman damgası bulunamadı.",
        }

    age_minutes = (moment - stamp).total_seconds() / 60

    # Gelecek zaman damgası veri hatasıdır.
    if age_minutes < -5:
        return {
            "status": "ZAMAN_HATASI",
            "age_minutes": age_minutes,
            "usable_for_context": False,
            "usable_for_intraday_signal": False,
            "usable_for_daily_signal": False,
            "signal_basis": None,
            "reason": "Fiyat zaman damgası gelecekte görünüyor.",
        }

    age_minutes = max(0, age_minutes)

    if daily:
        daily_usable = age_minutes <= 72 * 60
        return {
            "status": "GUNLUK_VEYA_GECIKMELI",
            "age_minutes": age_minutes,
            "usable_for_context": True,
            "usable_for_intraday_signal": False,
            "usable_for_daily_signal": daily_usable,
            "signal_basis": "GUNLUK_KAPANIS" if daily_usable else None,
            "reason": (
                "Günlük kapanış verisi."
                if daily_usable
                else "Günlük fiyat 72 saatten eski."
            ),
        }

    if age_minutes <= 45:
        return {
            "status": "GUNCEL_GECIKMELI",
            "age_minutes": age_minutes,
            "usable_for_context": True,
            "usable_for_intraday_signal": True,
            "usable_for_daily_signal": True,
            "signal_basis": "SEANS_ICI",
            "reason": "Fiyat son 45 dakika içinde güncellenmiş.",
        }

    # Seans dışında eski son fiyat, anlık sinyal için kullanılamaz.
    return {
        "status": "SEANS_DISI_SON_FIYAT",
        "age_minutes": age_minutes,
        "usable_for_context": True,
        "usable_for_intraday_signal": False,
        "usable_for_daily_signal": age_minutes <= 72 * 60,
        "signal_basis": (
            "SON_KAPANIS" if age_minutes <= 72 * 60 else None
        ),
        "reason": "Seans içi güncellik şartı sağlanmıyor.",
    }


def quote_freshness(record, market=None, moment=None):
    return quote_freshness_details(record, market, moment)["status"]


# ---------------------------------------------------------
# 1. KALİTE MOTORU
# ---------------------------------------------------------

def quality_motor(company):
    company = company or {}

    values = {
        key: get_number(company, key)
        for key in QUALITY_REQUIRED
    }

    missing = [key for key, value in values.items() if value is None]

    ni = values["net_income"]
    equity = values["equity"]
    assets = values["total_assets"]
    ocf = values["operating_cash_flow"]
    capex = values["capex"]
    short_debt = values["short_term_debt"]
    long_debt = values["long_term_debt"]
    cash = values["cash"]
    capital = values["paid_in_capital"]

    roe = safe_ratio(ni, equity) if equity and equity > 0 else None
    roa = safe_ratio(ni, assets) if assets and assets > 0 else None

    # Capex işareti kaynaklara göre farklı gelebilir.
    fcf = None
    if ocf is not None and capex is not None:
        fcf = ocf - abs(capex)

    cash_conversion = safe_ratio(ocf, ni) if ni and ni > 0 else None

    net_debt = None
    net_debt_equity = None
    if (
        short_debt is not None
        and long_debt is not None
        and cash is not None
    ):
        net_debt = short_debt + long_debt - cash
        if equity is not None and equity > 0:
            net_debt_equity = net_debt / equity

    book_value_per_share = None
    if equity is not None and capital is not None and capital > 0:
        book_value_per_share = equity / capital

    metrics = {
        "roe": roe,
        "roa": roa,
        "free_cash_flow": fcf,
        "cash_conversion": cash_conversion,
        "net_debt": net_debt,
        "net_debt_equity": net_debt_equity,
        "book_value_per_share": book_value_per_share,
    }

    # Negatif özsermaye açık sermaye riski olarak işaretlenir.
    if equity is not None and equity <= 0:
        return {
            "status": "SERMAYE_RISKI",
            "score": 0,
            "metrics": metrics,
            "missing_fields": missing,
            "coverage": (
                len(QUALITY_REQUIRED) - len(missing)
            ) / len(QUALITY_REQUIRED),
            "reason": "Özsermaye sıfır veya negatif.",
        }

    # Tam veri yoksa puan üretme; hesaplanabilen oranları göster.
    if missing:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "metrics": metrics,
            "missing_fields": missing,
            "coverage": (
                len(QUALITY_REQUIRED) - len(missing)
            ) / len(QUALITY_REQUIRED),
            "reason": "Kalite puanı için gerekli finansal veriler eksik.",
        }

    score = 0
    reasons = []

    # ROE
    if roe is not None:
        if roe >= 0.25:
            score += 25
        elif roe >= 0.15:
            score += 20
        elif roe >= 0.08:
            score += 12
        elif roe > 0:
            score += 5
        else:
            reasons.append("Negatif ROE")

    # ROA
    if roa is not None:
        if roa >= 0.12:
            score += 15
        elif roa >= 0.06:
            score += 12
        elif roa > 0:
            score += 6
        else:
            reasons.append("Negatif ROA")

    # Serbest nakit akışı
    if fcf is not None:
        if fcf > 0:
            score += 15
        else:
            reasons.append("Serbest nakit akışı negatif")

    # Nakit dönüşümü
    if cash_conversion is not None:
        if cash_conversion >= 1:
            score += 15
        elif cash_conversion >= 0.7:
            score += 10
        elif cash_conversion >= 0.3:
            score += 5
        else:
            reasons.append("Nakit dönüşümü zayıf")

    # Net borç / özsermaye
    if net_debt_equity is not None:
        if net_debt_equity <= 0:
            score += 15
        elif net_debt_equity <= 0.3:
            score += 12
        elif net_debt_equity <= 0.7:
            score += 7
        elif net_debt_equity > 1.5:
            reasons.append("Net borç yüksek")

    # Kârın pozitif olması
    if ni is not None and ni > 0:
        score += 15
    else:
        reasons.append("Net kâr negatif veya sıfır")

    score = clamp(score)

    return {
        "status": "HESAPLANDI",
        "score": score,
        "metrics": metrics,
        "missing_fields": [],
        "coverage": 1.0,
        "reason": "; ".join(reasons) if reasons else "Finansal kalite koşulları olumlu.",
    }


# ---------------------------------------------------------
# 2. GERÇEK DEĞER MOTORU
# ---------------------------------------------------------

def market_valuation_multiples(market, fundamentals):
    """
    BIST genelindeki yaklaşık F/K dağılımını hesaplar.
    Bu yöntem sektör farklarını ve şirket özelindeki riskleri
    tam olarak yansıtmaz; yalnızca düşük güvenli referanstır.
    """
    records = extract_records(market)
    companies = extract_companies(fundamentals)

    pe_values = []

    for record in records:
        ticker = normalize_ticker(record)
        company = find_company(companies, ticker)

        price = get_number(record, "price", "last", "close")
        ni = get_number(company, "net_income")
        capital = get_number(company, "paid_in_capital")

        if (
            price is None or price <= 0
            or ni is None or ni <= 0
            or capital is None or capital <= 0
        ):
            continue

        # Fundamentals collector net_income alanını TTM olarak üretir.
        # Bu nedenle tekrar 4/3 ile yıllıklandırılmaz.
        estimated_eps = ni / capital

        if estimated_eps <= 0:
            continue

        pe = price / estimated_eps

        if 1 <= pe <= 50:
            pe_values.append(pe)

    if len(pe_values) < 30:
        return {
            "status": "VERI_EKSIK",
            "sample_size": len(pe_values),
            "median_pe": None,
            "p25": None,
            "p75": None,
        }

    return {
        "status": "HESAPLANDI_TAHMIN",
        "sample_size": len(pe_values),
        "median_pe": statistics.median(pe_values),
        "p25": sorted(pe_values)[int(len(pe_values) * 0.25)],
        "p75": sorted(pe_values)[int(len(pe_values) * 0.75)],
    }


def valuation_label_from_upside(upside):
    if upside is None:
        return "HESAPLANAMADI"
    if upside >= 50:
        return "ÇOK_UCUZ"
    if upside >= 30:
        return "UCUZ"
    if upside >= 10:
        return "İSKONTOLU"
    if upside > -10:
        return "MAKUL"
    if upside > -25:
        return "PAHALI"
    return "ÇOK_PAHALI"


def valuation_motor(record, company, market_multiples=None):
    company = company or {}
    market_multiples = market_multiples or {}

    price = get_number(record, "price", "last", "close")
    reported_eps = get_number(
        company,
        "reported_eps",
        "eps",
        "earnings_per_share",
        "ttm_eps",
    )
    reference_pe = get_number(
        company,
        "reference_pe",
        "sector_pe",
        "target_pe",
    )

    fair_value = None
    confidence = "YOK"
    status = "VERI_EKSIK"
    method = None

    # Kaynaklı HBK + kaynaklı referans F/K.
    if (
        reported_eps is not None
        and reported_eps > 0
        and reference_pe is not None
        and reference_pe > 0
    ):
        fair_value = reported_eps * reference_pe
        confidence = "ORTA"
        status = "HESAPLANDI_DOGRULANMIS_GIRDILER"
        method = "KAYNAKLI_HBK_X_REFERANS_FK"

    # BIST genel çarpanıyla tahmini değerleme.
    else:
        ni = get_number(company, "net_income")
        capital = get_number(company, "paid_in_capital")
        median_pe = num(market_multiples.get("median_pe"))

        if (
            ni is not None and ni > 0
            and capital is not None and capital > 0
            and median_pe is not None and median_pe > 0
        ):
            estimated_eps = ni / capital
            fair_value = estimated_eps * median_pe
            confidence = "DUSUK"
            status = "HESAPLANDI_TAHMIN"
            method = "TAHMINI_TTM_KAR_X_BIST_MEDYAN_FK"

    upside = None
    if (
        fair_value is not None
        and price is not None
        and price > 0
    ):
        upside = (fair_value / price - 1) * 100

    return {
        "status": status,
        "fair_value": fair_value,
        "current_price": price,
        "upside_pct": upside,
        "discount_pct": upside,
        "label": valuation_label_from_upside(upside),
        "confidence": confidence,
        "method": method,
        "note": (
            "Tahmini değerleme; sektör ve şirket risklerini tam yansıtmaz."
            if confidence == "DUSUK"
            else (
                "Kaynaklı girdilerle hesaplandı; yatırım tavsiyesi değildir."
                if fair_value is not None
                else "HBK veya referans çarpan verisi eksik."
            )
        ),
    }


# ---------------------------------------------------------
# 3. ZAMANLAMA MOTORU
# ---------------------------------------------------------

def timing_motor(record):
    rsi = get_number(record, "rsi", "RSI")
    macd = get_number(record, "macd", "MACD")
    macd_signal = get_number(record, "macd_signal", "signal")
    ma20 = get_number(record, "ma20", "sma20", "MA20")
    ma50 = get_number(record, "ma50", "sma50", "MA50")
    ma200 = get_number(record, "ma200", "sma200", "MA200")
    price = get_number(record, "price", "last", "close")

    score_parts = []
    reasons = []

    if rsi is not None:
        if rsi < 30:
            score_parts.append(20)
            reasons.append("RSI aşırı satım bölgesinde")
        elif rsi < 40:
            score_parts.append(15)
        elif rsi <= 60:
            score_parts.append(12)
        elif rsi <= 70:
            score_parts.append(7)
        else:
            score_parts.append(0)
            reasons.append("RSI aşırı alım bölgesinde")

    if macd is not None and macd_signal is not None:
        if macd > macd_signal:
            score_parts.append(20)
            reasons.append("MACD sinyali olumlu")
        else:
            score_parts.append(5)

    if price is not None and ma20 is not None:
        score_parts.append(15 if price > ma20 else 5)

    if ma20 is not None and ma50 is not None:
        score_parts.append(15 if ma20 > ma50 else 5)

    if price is not None and ma200 is not None:
        score_parts.append(15 if price > ma200 else 5)

    if not score_parts:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "reasons": ["Teknik gösterge verisi bulunamadı."],
        }

    # Eksik göstergeler sıfır puan gibi değerlendirilmez.
    score = sum(score_parts) / len(score_parts)
    return {
        "status": "HESAPLANDI",
        "score": round(clamp(score), 2),
        "reasons": reasons,
        "available_indicators": len(score_parts),
    }


# ---------------------------------------------------------
# 4. RİSK KONTROL MOTORU
# ---------------------------------------------------------

def risk_motor(record, company):
    company = company or {}

    price = get_number(record, "price", "last", "close")
    atr = get_number(record, "atr14", "atr", "ATR14")
    volatility = get_number(
        record, "annualized_volatility", "volatility"
    )
    drawdown = get_number(
        record, "drawdown_pct", "max_drawdown_pct"
    )

    short_debt = get_number(company, "short_term_debt")
    long_debt = get_number(company, "long_term_debt")
    cash = get_number(company, "cash")
    equity = get_number(company, "equity")

    atr_pct = None
    if atr is not None and price is not None and price > 0:
        atr_pct = atr / price * 100

    net_debt_equity = None
    net_debt = None

    # Eksik borç veya nakit verisini sıfır varsayma.
    if (
        short_debt is not None
        and long_debt is not None
        and cash is not None
        and equity is not None
        and equity > 0
    ):
        net_debt = short_debt + long_debt - cash
        net_debt_equity = net_debt / equity

    score = 100
    reasons = []

    if atr_pct is not None:
        if atr_pct > 8:
            score -= 35
            reasons.append("Çok yüksek günlük oynaklık")
        elif atr_pct > 5:
            score -= 25
            reasons.append("Yüksek günlük oynaklık")
        elif atr_pct > 3:
            score -= 12

    if volatility is not None:
        if volatility > 0.80:
            score -= 25
            reasons.append("Yıllık oynaklık çok yüksek")
        elif volatility > 0.50:
            score -= 15

    if drawdown is not None:
        if drawdown <= -50:
            score -= 25
            reasons.append("Derin düşüş")
        elif drawdown <= -30:
            score -= 15

    if net_debt_equity is not None:
        if net_debt_equity > 2:
            score -= 30
            reasons.append("Net borç / özsermaye çok yüksek")
        elif net_debt_equity > 1:
            score -= 20
            reasons.append("Net borç / özsermaye yüksek")
        elif net_debt_equity > 0.5:
            score -= 10
    else:
        reasons.append("Net borç oranı için finansal veri eksik")

    if equity is not None and equity <= 0:
        score = min(score, 10)
        reasons.append("Özsermaye negatif veya sıfır")

    score = clamp(score)

    return {
        "status": "HESAPLANDI",
        "score": score,
        "metrics": {
            "atr_pct": atr_pct,
            "annualized_volatility": volatility,
            "drawdown_pct": drawdown,
            "net_debt": net_debt,
            "net_debt_equity": net_debt_equity,
        },
        "reasons": reasons,
    }


# ---------------------------------------------------------
# 5. PİYASA AKIŞI MOTORU
# ---------------------------------------------------------

def flow_motor(record, ownership=None):
    ownership = ownership or {}
    ticker = normalize_ticker(record)

    data = ownership.get(ticker)
    if data is None:
        data = ownership.get(ticker + ".IS")

    if not isinstance(data, dict):
        return {
            "status": "VERI_YOK",
            "score": None,
            "foreign_ratio": None,
            "fund_ownership": None,
            "note": "AKD, takas ve fon sahipliği verisi bağlı değil.",
        }

    foreign_ratio = get_number(
        data, "foreign_ratio", "foreign_ownership", "yabanci_oran"
    )
    fund_ownership = get_number(
        data, "fund_ownership", "fund_ratio", "fon_oran"
    )
    net_flow = get_number(
        data, "net_flow", "net_institutional_flow"
    )

    available = any(
        x is not None
        for x in (foreign_ratio, fund_ownership, net_flow)
    )

    if not available:
        return {
            "status": "VERI_YOK",
            "score": None,
            "foreign_ratio": None,
            "fund_ownership": None,
            "note": "Akış verisi mevcut değil.",
        }

    score = 50

    if net_flow is not None:
        score += 20 if net_flow > 0 else -20 if net_flow < 0 else 0

    return {
        "status": "KISMI_VERI",
        "score": clamp(score),
        "foreign_ratio": foreign_ratio,
        "fund_ownership": fund_ownership,
        "net_flow": net_flow,
        "note": "Kısmi sahiplik/akış verisi; tam AKD ve takas değildir.",
    }


# ---------------------------------------------------------
# HİSSE ANALİZİ VE KARAR MOTORU
# ---------------------------------------------------------

def analyze_one(
    record,
    company,
    market,
    market_multiples,
    ownership=None,
    moment=None,
):
    ticker = normalize_ticker(record)
    price = get_number(record, "price", "last", "close")

    freshness = quote_freshness_details(record, market, moment)
    quality = quality_motor(company)
    valuation = valuation_motor(record, company, market_multiples)
    timing = timing_motor(record)
    risk = risk_motor(record, company)
    flow = flow_motor(record, ownership)

    blockers = []

    if price is None or price <= 0:
        blockers.append("FIYAT_EKSIK")

    if quality["score"] is None:
        blockers.append("KALITE_VERISI_EKSIK")

    if timing["score"] is None:
        blockers.append("TEKNIK_VERI_EKSIK")

    if freshness["status"] in {
        "ZAMAN_HATASI",
        "ZAMAN_BILGISI_YOK",
    }:
        blockers.append("FIYAT_ZAMANI_DOGRULANAMADI")

    # Varsayılan karar.
    decision = "IZLE"
    signal_basis = freshness.get("signal_basis")

    if blockers:
        decision = "VERI_BEKLE"

    elif quality["score"] < 30:
        decision = "UZAK_DUR"

    elif risk["score"] < 20:
        decision = "UZAK_DUR"

    else:
        upside = valuation.get("upside_pct")
        confidence = valuation.get("confidence")
        qscore = quality.get("score")
        tscore = timing.get("score")
        rscore = risk.get("score")

        # AL_ADAYI için günlük veya seans içi veri gerekir.
        # Günlük kapanış, seans içi canlı sinyal olarak etiketlenmez.
        signal_data_usable = (
            freshness.get("usable_for_intraday_signal", False)
            or freshness.get("usable_for_daily_signal", False)
        )

        valuation_verified_enough = confidence in {"ORTA", "YUKSEK"}

        if (
            valuation_verified_enough
            and upside is not None
            and upside >= 30
            and qscore is not None
            and qscore >= 65
            and tscore is not None
            and tscore >= 55
            and rscore is not None
            and rscore >= 40
            and signal_data_usable
        ):
            decision = "AL_ADAYI"

        elif upside is not None and upside <= -15:
            decision = "SAT_INCELE"

        else:
            decision = "IZLE"

    # Düşük güvenli tahmini değerleme, AL kararına engel olur.
    if (
        decision == "AL_ADAYI"
        and valuation.get("confidence") == "DUSUK"
    ):
        decision = "IZLE"

    return {
        "ticker": ticker,
        "price": price,
        "decision": decision,
        "signal_basis": signal_basis,
        "quote_freshness": freshness["status"],
        "quote_freshness_detail": freshness,
        "quality": quality,
        "valuation": valuation,
        "timing": timing,
        "risk": risk,
        "flow": flow,
        "blockers": blockers,
        "source": first_value(record, "source", "quote_source"),
        "price_time": first_value(
            record,
            "quote_time",
            "price_time",
            "last_price_time",
            "timestamp",
        ),
    }


def analyze(
    market,
    fundamentals,
    ownership=None,
    now_utc=None,
):
    ownership = ownership or {}
    moment = now_utc or utc_now()

    if isinstance(moment, str):
        moment = parse_datetime(moment) or utc_now()

    records = extract_records(market)
    companies = extract_companies(fundamentals)

    multiples = market_valuation_multiples(market, fundamentals)

    results = []

    for record in records:
        if not isinstance(record, dict):
            continue

        ticker = normalize_ticker(record)
        if not ticker:
            continue

        company = find_company(companies, ticker)

        try:
            result = analyze_one(
                record=record,
                company=company,
                market=market,
                market_multiples=multiples,
                ownership=ownership,
                moment=moment,
            )
            results.append(result)
        except Exception as exc:
            results.append({
                "ticker": ticker,
                "decision": "VERI_BEKLE",
                "blockers": ["ANALIZ_HATASI"],
                "error": str(exc),
            })

    decisions = {}
    for item in results:
        decision = item.get("decision", "KARAR_YOK")
        decisions[decision] = decisions.get(decision, 0) + 1

    counts = {
        "total": len(results),
        "analyzed": sum(
            1 for r in results
            if r.get("decision") != "VERI_BEKLE"
        ),
        "waiting": decisions.get("VERI_BEKLE", 0),
        "buy_candidates": decisions.get("AL_ADAYI", 0),
        "avoid": decisions.get("UZAK_DUR", 0),
    }

    return {
        "engine_version": ENGINE_VERSION,
        "generated_at": moment.astimezone(timezone.utc).isoformat(),
        "market_generated_at": first_value(
            market,
            "generated_at",
            "quote_generated_at",
        ),
        "fundamentals_as_of": first_value(
            fundamentals,
            "as_of",
            "collected_at",
        ),
        "market_valuation_multiples": multiples,
        "counts": counts,
        "decision_distribution": decisions,
        "records": results,
        "data_policy": {
            "missing_values_are_zero": False,
            "daily_prices_are_live": False,
            "estimated_valuation_is_verified": False,
            "intraday_freshness_minutes": 45,
            "daily_signal_max_age_hours": 72,
        },
    }


# ---------------------------------------------------------
# DOSYA OKUMA / YAZMA
# ---------------------------------------------------------

def read_json(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def write_json_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    temp_path = path.with_suffix(path.suffix + ".tmp")

    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )

    os.replace(temp_path, path)


def main():
    parser = argparse.ArgumentParser(
        description="BIST Analiz Merkezi PRO - Beş Motor"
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
        default=None,
    )
    parser.add_argument(
        "--output",
        default="data/analysis.json",
    )

    args = parser.parse_args()

    market = read_json(args.market)
    fundamentals = read_json(args.fundamentals)

    ownership = {}
    if args.ownership and Path(args.ownership).exists():
        ownership_data = read_json(args.ownership)
        if isinstance(ownership_data, dict):
            ownership = ownership_data.get(
                "companies",
                ownership_data,
            )

    result = analyze(
        market=market,
        fundamentals=fundamentals,
        ownership=ownership,
    )

    write_json_atomic(args.output, result)

    print("BIST ANALİZ MERKEZİ PRO")
    print("Motor sürümü:", ENGINE_VERSION)
    print("Toplam hisse:", result["counts"]["total"])
    print("Karar dağılımı:")

    for decision, count in sorted(
        result["decision_distribution"].items()
    ):
        print(f"{decision}: {count}")

    print("Değerleme örneklem sayısı:",
          result["market_valuation_multiples"]["sample_size"])
    print("Çıktı:", args.output)


if __name__ == "__main__":
    main()

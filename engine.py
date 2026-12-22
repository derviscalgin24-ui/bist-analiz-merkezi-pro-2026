
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import json
import math
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path

ENGINE_VERSION = "2.7.0"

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


def num(value):
    if value is None or isinstance(value, bool):
        return None

    try:
        if isinstance(value, str):
            value = (
                value.strip()
                .replace("₺", "")
                .replace("TL", "")
                .replace(" ", "")
            )

            if not value or value.lower() in {
                "none", "null", "nan", "n/a", "-", "—", "veri yok"
            }:
                return None

            if "," in value and "." in value:
                if value.rfind(",") > value.rfind("."):
                    value = value.replace(".", "").replace(",", ".")
                else:
                    value = value.replace(",", "")
            elif "," in value:
                value = value.replace(",", ".")

        result = float(value)
        return result if math.isfinite(result) else None

    except (ValueError, TypeError, OverflowError):
        return None


def first(data, *keys):
    if not isinstance(data, dict):
        return None

    for key in keys:
        value = data.get(key)
        if value is not None:
            return value

    return None


def get_number(data, *keys):
    return num(first(data, *keys))


def parse_time(value):
    if value is None:
        return None

    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)

        result = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    except (ValueError, TypeError, OSError, OverflowError):
        return None


def utc_now():
    return datetime.now(timezone.utc)


def now_utc():
    return utc_now()


def clamp(value, low=0, high=100):
    if value is None:
        return None
    return max(low, min(high, value))


def ticker_of(record):
    return str(
        first(record, "ticker", "symbol", "code", "hisse") or ""
    ).upper().replace(".IS", "").strip()


def records_of(market):
    """
    Piyasa verisini liste veya sembol anahtarlı sözlükten okur.
    """
    if isinstance(market, list):
        return [
            item for item in market
            if isinstance(item, dict)
        ]

    if not isinstance(market, dict):
        return []

    for key in ("records", "stocks", "data"):
        data = market.get(key)

        if isinstance(data, list):
            return [
                item for item in data
                if isinstance(item, dict)
            ]

        if isinstance(data, dict):
            result = []

            for ticker, record in data.items():
                if not isinstance(record, dict):
                    continue

                item = dict(record)

                if not ticker_of(item):
                    item["ticker"] = str(ticker)

                result.append(item)

            return result

    return []


def companies_of(fundamentals):
    if not isinstance(fundamentals, dict):
        return {}

    companies = fundamentals.get("companies")

    if isinstance(companies, dict):
        return companies

    records = fundamentals.get("records")

    if isinstance(records, dict):
        return records

    return fundamentals


def company_of(companies, ticker):
    if not isinstance(companies, dict):
        return {}

    for key, value in companies.items():
        normalized = (
            str(key).upper().replace(".IS", "").strip()
        )

        if normalized == ticker and isinstance(value, dict):
            return value

    return {}


def ratio(a, b):
    a = num(a)
    b = num(b)

    if a is None or b is None or b == 0:
        return None

    return a / b


def normalize_volatility(value):
    """
    Yüzde 32.81 veya oran 0.3281 biçimini oran biçimine dönüştürür.
    """
    value = num(value)

    if value is None or value < 0:
        return None

    if value > 3:
        return value / 100

    return value


def freshness(record, market, moment):
    age = get_number(record, "quote_age_minutes")

    stamp = parse_time(
        first(
            record,
            "quote_time",
            "price_time",
            "timestamp",
            "as_of",
            "datetime",
        )
    )

    # Yalnızca açıkça fiyat zamanı olarak tanımlanan piyasa alanı kullanılır.
    # Genel generated_at veya updated_at fiyat zamanı kabul edilmez.
    if stamp is None:
        stamp = parse_time(
            first(market, "quote_generated_at")
        )

    if age is None and stamp is not None:
        age = (moment - stamp).total_seconds() / 60

    interval = str(
        first(record, "quote_interval", "interval") or ""
    ).lower()

    status = str(
        first(
            record,
            "market_data_status",
            "quote_status",
            "status",
        )
        or first(
            market,
            "market_data_status",
            "status",
        )
        or ""
    ).upper()

    daily = (
        interval in {"1d", "1day", "d", "daily"}
        or any(
            x in status
            for x in (
                "EOD",
                "DAILY",
                "GUNLUK",
                "END_OF_DAY",
            )
        )
    )

    if age is None:
        return {
            "status": "ZAMAN_BILGISI_YOK",
            "age_minutes": None,
            "usable_for_intraday_signal": False,
            "usable_for_daily_signal": False,
            "usable_for_context": False,
            "signal_basis": None,
            "reason": "Fiyat zamanı bulunamadı.",
        }

    if age < -5:
        return {
            "status": "ZAMAN_HATASI",
            "age_minutes": age,
            "usable_for_intraday_signal": False,
            "usable_for_daily_signal": False,
            "usable_for_context": False,
            "signal_basis": None,
            "reason": "Fiyat zamanı gelecekte görünüyor.",
        }

    age = max(0, age)

    if daily:
        usable = age <= 4320

        return {
            "status": "GUNLUK_KAPANIS",
            "age_minutes": age,
            "usable_for_intraday_signal": False,
            "usable_for_daily_signal": usable,
            "usable_for_context": usable,
            "signal_basis": "GUNLUK",
            "reason": "Günlük kapanış verisi; canlı fiyat değildir.",
        }

    if age <= 15:
        return {
            "status": "GUNCEL_15DK",
            "age_minutes": age,
            "usable_for_intraday_signal": True,
            "usable_for_daily_signal": True,
            "usable_for_context": True,
            "signal_basis": "15DK",
            "reason": "Fiyat 15 dakika içinde güncellenmiş.",
        }

    # Türkiye seansı yaklaşık 10:00-18:00.
    utc_minute = moment.hour * 60 + moment.minute
    weekday = moment.weekday() < 5
    in_session = weekday and 420 <= utc_minute <= 900

    if in_session:
        return {
            "status": "GECIKMIS_SEANS_ICI",
            "age_minutes": age,
            "usable_for_intraday_signal": False,
            "usable_for_daily_signal": False,
            "usable_for_context": True,
            "signal_basis": None,
            "reason": "Seans sırasında fiyat güncel değil.",
        }

    usable = age <= 4320

    return {
        "status": "SEANS_DISI_SON_FIYAT",
        "age_minutes": age,
        "usable_for_intraday_signal": False,
        "usable_for_daily_signal": usable,
        "usable_for_context": usable,
        "signal_basis": "SON_FIYAT" if usable else None,
        "reason": "Seans dışı son fiyat; güncel işlem sinyali değildir.",
    }


def quality_motor(company):
    values = {
        key: get_number(company, key)
        for key in QUALITY_REQUIRED
    }

    missing = [
        key for key, value in values.items()
        if value is None
    ]

    ni = values["net_income"]
    equity = values["equity"]
    assets = values["total_assets"]
    ocf = values["operating_cash_flow"]
    capex = values["capex"]
    short_debt = values["short_term_debt"]
    long_debt = values["long_term_debt"]
    cash = values["cash"]
    capital = values["paid_in_capital"]

    roe = (
        ratio(ni, equity)
        if equity is not None and equity > 0
        else None
    )

    roa = (
        ratio(ni, assets)
        if assets is not None and assets > 0
        else None
    )

    fcf = (
        ocf - abs(capex)
        if ocf is not None and capex is not None
        else None
    )

    net_debt = (
        short_debt + long_debt - cash
        if None not in (short_debt, long_debt, cash)
        else None
    )

    net_debt_equity = (
        ratio(net_debt, equity)
        if net_debt is not None
        and equity is not None
        and equity > 0
        else None
    )

    cash_conversion = (
        ratio(ocf, ni)
        if ni is not None and ni > 0
        else None
    )

    book_value = (
        ratio(equity, capital)
        if equity is not None
        and capital is not None
        and capital > 0
        else None
    )

    metrics = {
        "roe": roe,
        "roe_pct": roe * 100 if roe is not None else None,
        "roa": roa,
        "roa_pct": roa * 100 if roa is not None else None,
        "free_cash_flow": fcf,
        "net_debt": net_debt,
        "net_debt_equity": net_debt_equity,
        "cash_conversion": cash_conversion,
        "book_value_per_share": book_value,
    }

    coverage = (
        (len(QUALITY_REQUIRED) - len(missing))
        / len(QUALITY_REQUIRED)
    )

    if equity is not None and equity <= 0:
        return {
            "status": "SERMAYE_RISKI",
            "score": 0,
            "metrics": metrics,
            **metrics,
            "missing_fields": missing,
            "coverage": round(coverage, 4),
            "available_weight": None,
            "component_scores": {},
            "reasons": [
                "Özsermaye negatif veya sıfır."
            ],
        }

    if missing:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "metrics": metrics,
            **metrics,
            "missing_fields": missing,
            "coverage": round(coverage, 4),
            "available_weight": None,
            "component_scores": {},
            "reasons": [
                "Zorunlu finansal alanlar eksik.",
                "Eksik veriler tamamlanmadan kalite puanı üretilmedi.",
            ],
        }

    roe_score = (
        25 if roe >= .25
        else 20 if roe >= .15
        else 12 if roe >= .08
        else 5 if roe > 0
        else 0
    )

    roa_score = (
        15 if roa >= .12
        else 12 if roa >= .06
        else 6 if roa > 0
        else 0
    )

    fcf_score = 15 if fcf > 0 else 0

    cash_score = (
        15 if cash_conversion is not None and cash_conversion >= 1
        else 10 if cash_conversion is not None and cash_conversion >= .7
        else 5 if cash_conversion is not None and cash_conversion >= .3
        else 0
    )

    debt_score = (
        15 if net_debt_equity <= 0
        else 12 if net_debt_equity <= .3
        else 7 if net_debt_equity <= .7
        else 0
    )

    profit_score = 15 if ni > 0 else 0

    component_scores = {
        "roe": roe_score,
        "roa": roa_score,
        "free_cash_flow": fcf_score,
        "cash_conversion": cash_score,
        "debt": debt_score,
        "profitability": profit_score,
    }

    score = sum(component_scores.values())

    reasons = []

    if roe <= 0:
        reasons.append("Negatif ROE")

    if roa <= 0:
        reasons.append("Negatif ROA")

    if fcf <= 0:
        reasons.append("Serbest nakit akışı pozitif değil")

    if cash_conversion is None:
        reasons.append("Nakit dönüşümü hesaplanamadı")
    elif cash_conversion < .3:
        reasons.append("Nakit dönüşümü zayıf")

    if net_debt_equity > 1.5:
        reasons.append("Net borç yüksek")

    if not reasons:
        reasons.append("Temel finansal göstergeler olumlu.")

    # KRİTİK DÜZELTME:
    # Önceki dosyada bu return eksikti. Tam veri bulunduğunda
    # kalite motoru artık hesaplanan puanı geri döndürür.
    return {
        "status": "HESAPLANDI",
        "score": round(clamp(score), 2),
        "metrics": metrics,
        **metrics,
        "missing_fields": [],
        "coverage": round(coverage, 4),
        "available_weight": 100,
        "component_scores": component_scores,
        "reasons": reasons,
    }


def market_valuation_multiples(market, fundamentals):
    companies = companies_of(fundamentals)
    values = []

    for record in records_of(market):
        ticker = ticker_of(record)
        company = company_of(companies, ticker)

        price = get_number(record, "price", "last", "close")
        ni = get_number(company, "net_income")
        capital = get_number(company, "paid_in_capital")

        if (
            price is None or price <= 0
            or ni is None or ni <= 0
            or capital is None or capital <= 0
        ):
            continue

        # Net kâr / ödenmiş sermaye raporlanmış HBK değildir.
        eps_proxy = ni / capital

        if eps_proxy <= 0:
            continue

        pe = price / eps_proxy

        if 1 <= pe <= 50:
            values.append(pe)

    if len(values) < 30:
        return {
            "status": "INSUFFICIENT_DATA",
            "sample_count": len(values),
            "median_pe": None,
            "p25": None,
            "p75": None,
            "confidence": "YOK",
            "warning": "Yeterli örneklem bulunamadı.",
        }

    values.sort()

    return {
        "status": "CALCULATED_BIST_WIDE",
        "sample_count": len(values),
        "median_pe": statistics.median(values),
        "p25": values[int(len(values) * .25)],
        "p75": values[int(len(values) * .75)],
        "confidence": "DUSUK",
        "method": "BIST genel örneklem medyan F/K",
        "warning": (
            "Sektör medyanı değildir. "
            "HBK yerine net kâr/ödenmiş sermaye vekili kullanılır. "
            "Tek başına doğrulanmış gerçek değer değildir."
        ),
    }


def market_multiples(market, fundamentals):
    return market_valuation_multiples(market, fundamentals)


def valuation_motor(record, company, multiples=None):
    multiples = multiples or {}

    price = get_number(record, "price", "last", "close")

    eps = get_number(
        company,
        "reported_eps",
        "eps",
        "earnings_per_share",
        "ttm_eps",
    )

    eps_source = first(
        company,
        "reported_eps_source",
        "eps_source",
    )

    reference_pe = get_number(
        company,
        "reference_pe",
        "sector_pe",
        "target_pe",
    )

    pe_source = first(
        company,
        "reference_pe_source",
        "sector_pe_source",
    )

    fair = None
    method = None
    confidence = "YOK"
    status = "VERI_EKSIK"
    assumptions = []
    missing_inputs = []
    estimated_eps = None

    if price is None or price <= 0:
        return {
            "status": status,
            "fair_value": None,
            "current_price": price,
            "upside_pct": None,
            "discount_pct": None,
            "valuation_label": "Veri yetersiz",
            "confidence": "YOK",
            "method": None,
            "assumptions": [],
            "missing_inputs": ["price"],
            "estimated_eps": None,
        }

    if (
        eps is not None
        and eps > 0
        and eps_source
        and reference_pe is not None
        and reference_pe > 0
        and pe_source
    ):
        fair = eps * reference_pe
        method = "KAYNAKLI_HBK_X_REFERANS_FK"
        confidence = "ORTA"
        status = "HESAPLANDI_DOGRULANMIS_GIRDILER"

    elif (
        get_number(company, "net_income") is not None
        and get_number(company, "net_income") > 0
        and get_number(company, "paid_in_capital") is not None
        and get_number(company, "paid_in_capital") > 0
        and multiples.get("status") == "CALCULATED_BIST_WIDE"
        and num(multiples.get("median_pe")) is not None
        and num(multiples.get("median_pe")) > 0
        and num(multiples.get("sample_count")) is not None
        and num(multiples.get("sample_count")) >= 30
    ):
        estimated_eps = (
            get_number(company, "net_income")
            / get_number(company, "paid_in_capital")
        )

        fair = estimated_eps * num(multiples.get("median_pe"))
        method = "BIST_MEDYAN_FK_ILE_TAHMINI"
        confidence = "DUSUK"
        status = "HESAPLANDI_TAHMIN"

        assumptions = [
            "Raporlanmış HBK yerine net kâr / ödenmiş sermaye vekili kullanıldı.",
            "Bu değer raporlanmış seyreltilmiş HBK değildir.",
            "BIST geneli medyan F/K kullanıldı; sektör çarpanı değildir.",
            "Bu sonuç doğrulanmış gerçek değer değildir, düşük güvenli tahmindir.",
        ]

    else:
        if eps is None or eps <= 0:
            missing_inputs.append("Pozitif raporlanmış HBK")

        if not eps_source:
            missing_inputs.append("HBK kaynak bilgisi")

        if reference_pe is None or reference_pe <= 0:
            missing_inputs.append("Kaynaklı referans F/K")

        if not pe_source:
            missing_inputs.append("Referans F/K kaynak bilgisi")

        if (
            get_number(company, "net_income") is None
            or get_number(company, "paid_in_capital") is None
        ):
            missing_inputs.append("Net kâr veya ödenmiş sermaye")

    upside = (
        (fair / price - 1) * 100
        if fair is not None and fair > 0
        else None
    )

    discount = (
        (fair - price) / price * 100
        if fair is not None and fair > 0
        else None
    )

    label = (
        "Veri yetersiz" if upside is None
        else "Çok ucuz" if upside >= 50
        else "Ucuz" if upside >= 30
        else "İskontolu" if upside >= 10
        else "Makul" if upside > -10
        else "Pahalı" if upside > -25
        else "Çok pahalı"
    )

    return {
        "status": status,
        "fair_value": fair,
        "current_price": price,
        "upside_pct": upside,
        "discount_pct": discount,
        "valuation_label": label,
        "confidence": confidence,
        "method": method,
        "assumptions": assumptions,
        "reported_eps_source": eps_source,
        "reference_pe_source": pe_source,
        "estimated_eps": estimated_eps,
        "missing_inputs": missing_inputs if fair is None else [],
        "market_median_pe_context": num(
            multiples.get("median_pe")
        ),
    }


def timing_motor(record):
    rsi = get_number(record, "rsi", "RSI")
    macd = get_number(record, "macd", "MACD")
    signal = get_number(record, "macd_signal", "signal")

    histogram = get_number(
        record,
        "macd_histogram",
        "macd_hist",
        "histogram",
    )

    ma20 = get_number(record, "ma20", "sma20", "MA20")
    ma50 = get_number(record, "ma50", "sma50", "MA50")
    ma200 = get_number(record, "ma200", "sma200", "MA200")

    price = get_number(record, "price", "last", "close")

    parts = []
    reasons = []

    if rsi is not None:
        parts.append(
            20 if rsi < 30
            else 15 if rsi < 40
            else 12 if rsi <= 60
            else 7 if rsi <= 70
            else 0
        )

        if rsi < 30:
            reasons.append("RSI aşırı satım")
        elif rsi > 70:
            reasons.append("RSI aşırı alım")

    if macd is not None and signal is not None:
        parts.append(20 if macd > signal else 5)

        reasons.append(
            "MACD olumlu"
            if macd > signal
            else "MACD olumsuz"
        )

    elif histogram is not None:
        parts.append(15 if histogram > 0 else 5)

        reasons.append(
            "MACD histogram pozitif"
            if histogram > 0
            else "MACD histogram negatif"
        )

    if price is not None and ma20 is not None:
        parts.append(15 if price > ma20 else 5)

    if ma20 is not None and ma50 is not None:
        parts.append(15 if ma20 > ma50 else 5)

    if price is not None and ma200 is not None:
        parts.append(15 if price > ma200 else 5)

    if not parts:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "reasons": ["Teknik veri yok"],
            "available_indicators": 0,
        }

    return {
        "status": "HESAPLANDI",
        "score": round(sum(parts) / len(parts), 2),
        "reasons": reasons,
        "available_indicators": len(parts),
    }


def risk_motor(record, company):
    price = get_number(record, "price", "last", "close")
    atr = get_number(record, "atr14", "atr", "ATR14")

    volatility = normalize_volatility(
        get_number(
            record,
            "annualized_volatility",
            "volatility",
        )
    )

    drawdown = get_number(
        record,
        "drawdown_pct",
        "max_drawdown_pct",
    )

    short_debt = get_number(company, "short_term_debt")
    long_debt = get_number(company, "long_term_debt")
    cash = get_number(company, "cash")
    equity = get_number(company, "equity")

    atr_pct = (
        atr / price * 100
        if atr is not None
        and price is not None
        and price > 0
        else None
    )

    net_debt = (
        short_debt + long_debt - cash
        if None not in (short_debt, long_debt, cash)
        else None
    )

    net_debt_equity = (
        ratio(net_debt, equity)
        if net_debt is not None
        and equity is not None
        and equity > 0
        else None
    )

    score = 50
    reasons = []
    available = 0

    if atr_pct is not None:
        available += 1

        if atr_pct > 8:
            score -= 25
            reasons.append("Çok yüksek ATR")
        elif atr_pct > 5:
            score -= 18
            reasons.append("Yüksek ATR")
        elif atr_pct > 3:
            score -= 10

    if volatility is not None:
        available += 1

        if volatility > .8:
            score -= 20
            reasons.append("Çok yüksek yıllık oynaklık")
        elif volatility > .5:
            score -= 12
            reasons.append("Yüksek yıllık oynaklık")
        elif volatility > .35:
            score -= 5

    if drawdown is not None:
        available += 1

        if drawdown <= -50:
            score -= 20
            reasons.append("Derin düşüş")
        elif drawdown <= -30:
            score -= 12
            reasons.append("Yüksek zirve kaybı")
        elif drawdown <= -20:
            score -= 5

    if net_debt_equity is not None:
        available += 1

        if net_debt_equity > 2:
            score -= 25
            reasons.append("Çok yüksek net borç")
        elif net_debt_equity > 1:
            score -= 18
            reasons.append("Yüksek net borç")
        elif net_debt_equity > .5:
            score -= 10
        elif net_debt_equity < 0:
            score += 5
            reasons.append("Net nakit pozisyonu")

    else:
        reasons.append(
            "Net borç verisi eksik; borç riski puanlanamadı."
        )

    if equity is not None and equity <= 0:
        score = min(score, 10)
        reasons.append("Özsermaye negatif veya sıfır")

        return {
            "status": "SERMAYE_RISKI",
            "score": round(clamp(score), 2),
            "metrics": {
                "atr_pct": atr_pct,
                "annualized_volatility": volatility,
                "annualized_volatility_pct": (
                    volatility * 100
                    if volatility is not None
                    else None
                ),
                "drawdown_pct": drawdown,
                "net_debt": net_debt,
                "net_debt_equity": None,
            },
            "reasons": reasons,
            "available_indicators": available,
        }

    if available == 0:
        status = "VERI_EKSIK"
        final_score = None
        reasons.append("Risk hesaplaması için yeterli veri yok.")

    else:
        status = (
            "KISMI_VERI"
            if net_debt_equity is None or available < 4
            else "HESAPLANDI"
        )

        final_score = round(clamp(score), 2)

    return {
        "status": status,
        "score": final_score,
        "metrics": {
            "atr_pct": atr_pct,
            "annualized_volatility": volatility,
            "annualized_volatility_pct": (
                volatility * 100
                if volatility is not None
                else None
            ),
            "drawdown_pct": drawdown,
            "net_debt": net_debt,
            "net_debt_equity": net_debt_equity,
        },
        "reasons": reasons,
        "available_indicators": available,
    }


def flow_motor(record, ownership):
    ticker = ticker_of(record)

    if not isinstance(ownership, dict):
        ownership = {}

    data = ownership.get(
        ticker,
        ownership.get(ticker + ".IS"),
    )

    if not isinstance(data, dict):
        return {
            "status": "VERI_YOK",
            "score": None,
            "foreign_ratio": None,
            "fund_ownership": None,
            "note": "Fon ve yabancı sahiplik verisi bağlı değil.",
        }

    foreign = get_number(
        data,
        "foreign_ratio",
        "foreign_ownership",
        "yabanci_oran",
    )

    funds = get_number(
        data,
        "fund_ownership",
        "fund_ratio",
        "fon_oran",
    )

    net = get_number(
        data,
        "net_flow",
        "net_institutional_flow",
    )

    if all(x is None for x in (foreign, funds, net)):
        return {
            "status": "VERI_YOK",
            "score": None,
            "foreign_ratio": None,
            "fund_ownership": None,
            "note": "Akış verisi bulunamadı.",
        }

    score = 50

    if net is not None:
        score += (
            20 if net > 0
            else -20 if net < 0
            else 0
        )

    return {
        "status": "KISMI_VERI",
        "score": clamp(score),
        "foreign_ratio": foreign,
        "fund_ownership": funds,
        "net_flow": net,
        "note": "Kısmi veri; tam AKD/takas değildir.",
    }


def analyze_one(record, company, market, multiples, ownership, moment):
    ticker = ticker_of(record)
    price = get_number(record, "price", "last", "close")

    fresh = freshness(record, market, moment)

    quality = quality_motor(company)
    valuation = valuation_motor(record, company, multiples)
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

    if fresh["status"] in {
        "ZAMAN_BILGISI_YOK",
        "ZAMAN_HATASI",
        "GECIKMIS_SEANS_ICI",
    }:
        blockers.append("FIYAT_GUNCELLIGI_YETERSIZ")

    # Günlük kapanış verisi canlı AL sinyali oluşturamaz.
    # AKD/takas ve yabancı sahiplik eksikliği diğer motorları durdurmaz.

    decision = "VERI_BEKLE"

    if not blockers:
        if (
            quality["score"] < 30
            or (
                risk["score"] is not None
                and risk["score"] < 20
            )
        ):
            decision = "UZAK_DUR"

        else:
            upside = valuation.get("upside_pct")

            if (
                valuation.get("confidence") in {"ORTA", "YUKSEK"}
                and upside is not None
                and upside >= 30
                and quality["score"] >= 65
                and timing["score"] >= 55
                and risk["score"] is not None
                and risk["score"] >= 40
                and fresh["usable_for_intraday_signal"]
            ):
                decision = "AL_ADAYI"

            elif upside is not None and upside <= -15:
                decision = "SAT_INCELE"

            else:
                decision = "IZLE"

    motors = {
        "quality": quality,
        "timing": timing,
        "valuation": valuation,
        "risk": risk,
        "flow": flow,
    }

    return {
        "ticker": ticker,
        "price": price,
        "decision": decision,
        "motors": motors,
        "quality": quality,
        "timing": timing,
        "valuation": valuation,
        "risk": risk,
        "flow": flow,
        "fair_value": valuation.get("fair_value"),
        "valuation_label": valuation.get("valuation_label"),
        "upside_pct": valuation.get("upside_pct"),
        "discount_pct": valuation.get("discount_pct"),
        "quote_freshness": fresh["status"],
        "quote_freshness_detail": fresh,
        "blockers": blockers,
        "source": first(record, "source", "quote_source"),
        "price_time": first(
            record,
            "quote_time",
            "price_time",
            "timestamp",
            "as_of",
        ),
    }


def analyze(market, fundamentals, ownership=None, now=None, now_utc=None):
    supplied_time = (
        now_utc if now_utc is not None else now
    )

    moment = (
        parse_time(supplied_time)
        if supplied_time is not None
        else utc_now()
    )

    moment = moment or utc_now()

    ownership = ownership or {}
    companies = companies_of(fundamentals)

    multiples = market_valuation_multiples(
        market,
        fundamentals,
    )

    results = []

    for record in records_of(market):
        if not isinstance(record, dict):
            continue

        ticker = ticker_of(record)

        if not ticker:
            continue

        company = company_of(companies, ticker)

        try:
            results.append(
                analyze_one(
                    record,
                    company,
                    market,
                    multiples,
                    ownership,
                    moment,
                )
            )

        except Exception as exc:
            results.append({
                "ticker": ticker,
                "price": get_number(
                    record,
                    "price",
                    "last",
                    "close",
                ),
                "decision": "VERI_BEKLE",
                "blockers": ["ANALIZ_HATASI"],
                "error": str(exc),
                "motors": {},
            })

    distribution = {}

    for item in results:
        key = item.get("decision", "KARAR_YOK")
        distribution[key] = distribution.get(key, 0) + 1

    counts = {
        "total": len(results),
        "analyzed": sum(
            1 for item in results
            if item.get("decision") != "VERI_BEKLE"
        ),
        "waiting": distribution.get("VERI_BEKLE", 0),
        "buy_candidates": distribution.get("AL_ADAYI", 0),
        "avoid": distribution.get("UZAK_DUR", 0),
    }

    return {
        "engine_version": ENGINE_VERSION,
        "generated_at": moment.isoformat(),
        "market_generated_at": first(
            market,
            "generated_at",
            "quote_generated_at",
        ),
        "fundamentals_as_of": first(
            fundamentals,
            "as_of",
            "collected_at",
        ),
        "market_valuation_multiples": multiples,
        "counts": counts,
        "decision_distribution": distribution,
        "records": results,
        "data_policy": {
            "missing_values_are_zero": False,
            "daily_prices_are_live": False,
            "estimated_valuation_is_verified": False,
            "bist_median_pe_is_sector_pe": False,
            "intraday_max_age_minutes": 15,
            "ownership_data_blocks_other_motors": False,
            "valuation_requires_sourced_eps_and_pe": True,
            "volatility_internal_format": "ratio",
            "generic_generated_at_is_quote_time": False,
        },
    }


def read_json(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    temp = path.with_suffix(path.suffix + ".tmp")

    with open(temp, "w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )

    os.replace(temp, path)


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
        raw = read_json(args.ownership)

        if isinstance(raw, dict):
            ownership = raw.get(
                "companies",
                raw.get("records", raw),
            )

    result = analyze(
        market,
        fundamentals,
        ownership=ownership,
    )

    write_json(args.output, result)

    print("BIST ANALİZ MERKEZİ PRO")
    print("Motor:", ENGINE_VERSION)
    print("Toplam hisse:", result["counts"]["total"])
    print("Karar dağılımı:", result["decision_distribution"])
    print(
        "Çarpan örneklemi:",
        result["market_valuation_multiples"]["sample_count"],
    )
    print("Çıktı:", args.output)


if __name__ == "__main__":
    main()

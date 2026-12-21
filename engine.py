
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

    roe = ratio(ni, equity) if equity is not None and equity > 0 else None
    roa = ratio(ni, assets) if assets is not None and assets > 0 else None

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
        if net_debt is not None and equity is not None and equity > 0
        else None
    )

    cash_conversion = (
        ratio(ocf, ni)
        if ni is not None and ni > 0
        else None
    )

    book_value = (
        ratio(equity, capital)
        if equity is not None and capital is not None and capital > 0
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
            "coverage": coverage,
            "reasons": ["Özsermaye negatif veya sıfır."],
        }

    # Zorunlu finansal alanlardan biri eksikse güvenilir kalite
    # puanı üretilmez. Eksik alan sıfır kabul edilmez.
    if missing:
        return {
            "status": "VERI_EKSIK",
            "score": None,
            "metrics": metrics,
            **metrics,
            "missing_fields": missing,
            "coverage": round(coverage, 4),
            "available_weight": None,
            "reasons": [
                "Zorunlu finansal alanlar eksik.",
                "Eksik veriler tamamlanmadan kalite puanı üretilmedi.",
            ],
        }

    components = []
    reasons = []

    score = (
        25 if roe >= .25
        else 20 if roe >= .15
        else 12 if roe >= .08
        else 5 if roe > 0
        else 0
    )
    components.append((score, 25))
    if roe <= 0:
        reasons.append("Negatif ROE")

    score = (
        15 if roa >= .12
        else 12 if roa >= .06
        else 6 if roa > 0
        else 0
    )
    components.append((score, 15))
    if roa <= 0:
        reasons.append("Negatif ROA")

    components.append((15 if fcf > 0 else 0, 15))
    if fcf <= 0:
        reasons.append("Serbest nakit akışı pozitif değil")

    score = (
        15 if cash_conversion >= 1
        else 10 if cash_conversion >= .7
        else 5 if cash_conversion >= .3
        else 0
    )
    components.append((score, 15))
    if cash_conversion < .3:
        reasons.append("Nakit dönüşümü zayıf")

    score = (
        15 if net_debt_equity <= 0
        else 12 if net_debt_equity <= .3
        else 7 if net_debt_equity <= .7
        else 0
    )
    components.append((score, 15))
    if net_debt_equity > 1.5:
        reasons.append("Net borç yüksek")

    components.append((15 if ni > 0 else 0, 15))
    if ni <= 0:
        reasons.append("Net kâr negatif veya sıfır")

    available_weight = sum(weight for _, weight in components)
    raw_score = sum(score for score, _ in components)

    normalized_score = raw_score / available_weight * 100

    return {
        "status": "HESAPLANDI",
        "score": round(clamp(normalized_score), 2),
        "metrics": metrics,
        **metrics,
        "missing_fields": [],
        "coverage": 1.0,
        "available_weight": available_weight,
        "reasons": reasons,
    }

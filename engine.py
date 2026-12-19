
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

    eps_source = first_value(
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

    pe_source = first_value(
        company,
        "reference_pe_source",
        "sector_pe_source",
    )

    fair_value = None
    estimated_eps = None
    confidence = "YOK"
    status = "VERI_EKSIK"
    method = None
    assumptions = []

    if price is None or price <= 0:
        return {
            "status": "VERI_EKSIK",
            "fair_value": None,
            "current_price": price,
            "upside_pct": None,
            "discount_pct": None,
            "estimated_eps": None,
            "valuation_label": "Veri yetersiz",
            "label": "Veri yetersiz",
            "confidence": "YOK",
            "method": None,
            "assumptions": [],
            "note": "Geçerli fiyat olmadan değerleme yapılamaz.",
        }

    # Kaynaklı HBK ve kaynaklı referans F/K birlikte gerekir.
    if (
        reported_eps is not None
        and reported_eps > 0
        and eps_source
        and reference_pe is not None
        and reference_pe > 0
        and pe_source
    ):
        fair_value = reported_eps * reference_pe
        confidence = "ORTA"
        status = "HESAPLANDI_DOGRULANMIS_GIRDILER"
        method = "KAYNAKLI_HBK_X_REFERANS_FK"

    else:
        # Tahmini değerleme ayrı ve düşük güvenli tutulur.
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

            assumptions = [
                "HBK, net dönem kârının ödenmiş sermayeye bölünmesiyle tahmin edilmiştir.",
                "Bu hesaplama raporlanmış seyreltilmiş HBK değildir.",
                "BIST geneli medyan F/K kullanılmıştır; sektör çarpanı değildir.",
                "Net kârın dönemsel veya tek seferlik etkiler içermesi tahmini yanıltabilir.",
                "Tahmini değer doğrulanmış hedef fiyat olarak değerlendirilmemelidir.",
            ]

    upside = None
    discount = None

    if fair_value is not None and fair_value > 0:
        upside = (fair_value / price - 1) * 100
        discount = (fair_value / price - 1) * 100

    label = valuation_label_from_upside(upside)

    return {
        "status": status,
        "fair_value": fair_value,
        "current_price": price,
        "upside_pct": upside,
        "discount_pct": discount,
        "estimated_eps": estimated_eps,
        "valuation_label": label,
        "label": label,
        "confidence": confidence,
        "method": method,
        "reported_eps": reported_eps,
        "reported_eps_source": eps_source,
        "reference_pe": reference_pe,
        "reference_pe_source": pe_source,
        "assumptions": assumptions,
        "note": (
            "Tahmini değerleme; doğrulanmış hedef fiyat değildir."
            if confidence == "DUSUK"
            else (
                "Kaynaklı girdilerle hesaplandı."
                if fair_value is not None
                else "Doğrulanmış HBK veya referans F/K kaynağı eksik."
            )
        ),
    }

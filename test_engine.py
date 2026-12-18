
from datetime import datetime, timezone

from engine import (
    analyze,
    quality_motor,
    valuation_motor,
    market_valuation_multiples,
)


def sample_market():
    return {
        "market_data_status": "DELAYED_OR_END_OF_DAY",
        "records": [{
            "ticker": "TEST",
            "price": 10,
            "as_of": "2026-12-17",
            "rsi": 55,
            "ma20": 9,
            "ma50": 8,
            "ma200": 7,
            "macd_histogram": 1,
        }],
    }


def sample_fundamentals():
    return {
        "as_of": "2026-09-30",
        "companies": {
            "TEST": {
                "net_income": 100,
                "equity": 500,
                "total_assets": 1000,
                "operating_cash_flow": 150,
                "capex": 30,
                "short_term_debt": 100,
                "long_term_debt": 50,
                "cash": 80,
                "paid_in_capital": 100,
                "period": "2026-09-30",
                "source_url": "https://example.com/financials",
                "eps": 1,
            }
        },
    }


def test_missing_fundamentals_blocks_buy():
    out = analyze(
        sample_market(),
        {"as_of": None, "companies": {}},
    )["records"][0]

    assert out["decision"] == "VERI_BEKLE"
    assert out["motors"]["flow"]["status"] == "VERI_YOK"


def test_flow_data_does_not_block_stock():
    out = analyze(
        sample_market(),
        sample_fundamentals(),
    )["records"][0]

    assert not any(
        "AKD" in x or "takas" in x.lower()
        for x in out["blockers"]
    )
    assert out["motors"]["flow"]["status"] == "VERI_YOK"
    assert out["motors"]["quality"]["score"] is not None
    assert out["motors"]["timing"]["score"] is not None


def test_unverified_eps_does_not_create_fair_value():
    result = valuation_motor(
        {"price": 10},
        {"eps": 2, "reference_pe": 10},
    )

    assert result["fair_value"] is None
    assert result["valuation_label"] == "Veri yetersiz"


def test_negative_eps_no_valuation():
    result = valuation_motor(
        {"price": 10},
        {
            "reported_eps": -1,
            "reference_pe": 10,
            "reference_pe_source": "test",
        },
    )

    assert result["fair_value"] is None


def test_missing_reference_pe_does_not_use_default():
    result = valuation_motor(
        {"price": 10},
        {
            "reported_eps": 2,
            "reported_eps_source": "test",
        },
    )

    assert result["fair_value"] is None
    assert result["valuation_label"] == "Veri yetersiz"


def test_discount_formula_and_labels():
    result = valuation_motor(
        {"price": 10},
        {
            "reported_eps": 2,
            "reported_eps_source": "test",
            "reference_pe": 10,
            "reference_pe_source": "test source",
        },
    )

    assert result["fair_value"] == 20
    assert result["discount_pct"] == 100
    assert result["valuation_label"] == "Çok ucuz"


def test_negative_equity_not_good_quality():
    fundamentals = sample_fundamentals()["companies"]["TEST"].copy()
    fundamentals["equity"] = -10

    assert quality_motor(fundamentals)["status"] == "SERMAYE_RISKI"


def test_intraday_market_status_is_accepted():
    market = sample_market()
    market["market_data_status"] = "15_MINUTE_INTRADAY_BEST_EFFORT"
    market["records"][0]["price"] = 11
    market["records"][0]["quote_interval"] = "15m"
    market["records"][0]["quote_age_minutes"] = 30

    out = analyze(market, sample_fundamentals())["records"][0]

    assert out["price"] == 11
    assert out["decision"] != "VERI_BEKLE"


def test_stale_quote_outside_session_never_signals_trade():
    market = sample_market()
    market["market_data_status"] = "15_MINUTE_INTRADAY_BEST_EFFORT"
    market["records"][0].update({
        "quote_interval": "15m",
        "quote_age_minutes": 500,
    })

    now = datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc)
    out = analyze(
        market,
        sample_fundamentals(),
        now_utc=now,
    )["records"][0]

    assert out["quote_freshness"] == "SEANS_DISI_SON_FIYAT"
    assert out["decision"] not in {"AL_ADAYI", "SAT_INCELE"}


def test_stale_quote_during_session_blocks_analysis():
    market = sample_market()
    market["market_data_status"] = "15_MINUTE_INTRADAY_BEST_EFFORT"
    market["records"][0].update({
        "quote_interval": "15m",
        "quote_age_minutes": 500,
    })

    now = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    out = analyze(
        market,
        sample_fundamentals(),
        now_utc=now,
    )["records"][0]

    assert out["decision"] == "VERI_BEKLE"
    assert out["quote_freshness"] == "GECIKMIS_SEANS_ICI"


def test_bist_wide_valuation_is_explicitly_estimated():
    market = {
        "records": [
            {"ticker": f"S{i}", "price": 10 + i / 10}
            for i in range(40)
        ]
    }

    companies = {
        f"S{i}": {
            "net_income": 100 + i,
            "paid_in_capital": 100,
            "period": "2026-09-30",
        }
        for i in range(40)
    }

    refs = market_valuation_multiples(market, companies)

    assert refs["status"] == "CALCULATED_BIST_WIDE"
    assert refs["sample_count"] == 40

    result = valuation_motor(
        {"price": 10},
        companies["S0"],
        refs,
    )

    assert result["status"] == "HESAPLANDI_TAHMIN"
    assert result["confidence"] == "DUSUK"
    assert result["estimated_eps"] > 0
    assert any(
        "raporlanmış seyreltilmiş HBK değildir" in item
        for item in result["assumptions"]
    )


def test_missing_financial_fields_are_not_zero():
    fundamentals = sample_fundamentals()["companies"]["TEST"].copy()
    fundamentals.pop("cash")

    result = quality_motor(fundamentals)

    assert result["status"] == "VERI_EKSIK"
    assert result["score"] is None
    assert "cash" in result["missing_fields"]


def test_zero_price_never_creates_valuation():
    result = valuation_motor(
        {"price": 0},
        {
            "reported_eps": 2,
            "reported_eps_source": "test",
            "reference_pe": 10,
            "reference_pe_source": "test",
        },
    )

    assert result["fair_value"] is None

import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pro_engine.engine import analyze, quality_motor, valuation_motor


def test_missing_fundamentals_blocks_buy():
    market={'market_data_status':'DELAYED_OR_END_OF_DAY','records':[{'ticker':'TEST','price':10,'rsi':25,'ma20':9,'ma50':8,'ma200':7,'macd_histogram':1}]}
    out=analyze(market,{'companies':{}})['records'][0]
    assert out['decision']=='VERI_BEKLE'
    assert out['motors']['flow']['status']=='VERI_YOK'


def test_negative_equity_not_good_quality():
    f={'net_income':5,'equity':-10,'total_assets':100,'operating_cash_flow':10,'capex':2,'short_term_debt':1,'long_term_debt':1,'cash':2}
    assert quality_motor(f)['status']=='SERMAYE_RISKI'


def test_negative_eps_no_pe_valuation():
    assert valuation_motor({'price':10},{'eps':-1})['fair_value'] is None

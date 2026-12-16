#!/usr/bin/env python3
"""BIST decision engine. Fails closed when fundamental/flow evidence is absent."""
from __future__ import annotations
import json, math, argparse
from datetime import datetime, timezone, date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def pct_change(a, b):
    return ((a / b) - 1) * 100 if a is not None and b not in (None, 0) else None


def technical_motor(r):
    price, ma20, ma50, ma200 = (num(r.get(k)) for k in ('price','ma20','ma50','ma200'))
    rsi, hist = num(r.get('rsi')), num(r.get('macd_histogram'))
    score, reasons = 50, []
    if price is None: return {'score': None, 'status':'VERI_EKSIK', 'reasons':['Fiyat yok']}
    if ma20 is not None:
        if price > ma20: score += 8; reasons.append('Fiyat MA20 üzerinde')
        else: score -= 8; reasons.append('Fiyat MA20 altında')
    if ma50 is not None:
        if price > ma50: score += 8
        else: score -= 8
    if ma200 is not None:
        if price > ma200: score += 12; reasons.append('Uzun trend pozitif')
        else: score -= 12; reasons.append('Uzun trend negatif')
    if rsi is not None:
        if rsi < 30: score += 5; reasons.append('RSI aşırı satım bölgesinde; tek başına al sinyali değil')
        elif rsi > 75: score -= 10; reasons.append('RSI aşırı alım bölgesinde')
        elif 45 <= rsi <= 65: score += 5
    if hist is not None:
        score += 5 if hist > 0 else -5
    return {'score':max(0,min(100,score)), 'status':'HESAPLANDI', 'reasons':reasons}


def quality_motor(f):
    if not f: return {'score':None,'status':'TEMEL_VERI_YOK','reasons':['KAP finansal verisi sisteme alınmadı']}
    fields = ['net_income','equity','total_assets','operating_cash_flow','capex','short_term_debt','long_term_debt','cash']
    missing = [k for k in fields if num(f.get(k)) is None]
    if missing: return {'score':None,'status':'EKSIK_FINANSAL_VERI','missing':missing,'reasons':['Eksik kalemlerle kalite puanı üretilmedi']}
    ni, eq, assets, ocf, capex, std, ltd, cash = [num(f[k]) for k in fields]
    if eq <= 0 or assets <= 0: return {'score':0,'status':'SERMAYE_RISKI','reasons':['Özkaynak veya aktif toplamı pozitif değil']}
    roe = ni/eq*100
    roa = ni/assets*100
    fcf = ocf - abs(capex)
    net_debt = std + ltd - cash
    score, reasons = 50, []
    score += 15 if roe >= 20 else 8 if roe >= 12 else -12 if roe < 5 else 0
    score += 10 if roa >= 8 else 4 if roa >= 4 else -8 if roa < 2 else 0
    score += 15 if fcf > 0 else -15
    score += 10 if net_debt <= 0 else 4 if net_debt/eq < .5 else -10 if net_debt/eq > 1.5 else -3
    if fcf > 0: reasons.append('Yatırım harcaması sonrası serbest nakit akışı pozitif')
    else: reasons.append('Serbest nakit akışı negatif')
    if net_debt <= 0: reasons.append('Net nakit pozisyonu')
    elif net_debt/eq > 1.5: reasons.append('Net borç/özkaynak yüksek')
    return {'score':max(0,min(100,score)),'status':'HESAPLANDI','roe_pct':round(roe,2),'roa_pct':round(roa,2),'free_cash_flow':round(fcf,2),'net_debt':round(net_debt,2),'reasons':reasons}


def valuation_motor(r, f):
    if not f: return {'status':'TEMEL_VERI_YOK','fair_value':None,'reasons':['Adil değer için doğrulanmış finansal tablo gerekli']}
    price, eps, bvps = num(r.get('price')), num(f.get('eps')), num(f.get('book_value_per_share'))
    if eps is None or price is None or eps <= 0:
        return {'status':'HESAPLANAMADI','fair_value':None,'reasons':['Pozitif ve doğrulanmış HBK ile fiyat gerekli; negatif kârda F/K hedefi kullanılmadı']}
    # Transparent scenario range; assumptions are estimates, not facts.
    sector_pe = num(f.get('reference_pe')) or 10.0
    low, base, high = eps*max(5,sector_pe*.75), eps*sector_pe, eps*sector_pe*1.25
    mid = (low+base+high)/3
    return {'status':'KAZANC_CARPANI_TAHMINI','fair_value':round(mid,2),'range_low':round(low,2),'range_high':round(high,2),'upside_pct':round(pct_change(mid,price),2),'method':'HBK × referans F/K; varsayımlar tahmindir','reference_pe':sector_pe,'reasons':['Bu değer kesin hedef fiyat değildir; sektör ve sürdürülebilir kâr doğrulaması gerekir']}


def risk_motor(r, f):
    price, atrp, dd, vol = (num(r.get(k)) for k in ('price','atr_pct','drawdown252_pct','volatility20_annualized_pct'))
    reasons=[]; score=50
    if atrp is not None:
        score += -15 if atrp > 6 else -7 if atrp > 4 else 5 if atrp < 2.5 else 0
        if atrp > 4: reasons.append('Günlük oynaklık yüksek (ATR)')
    if dd is not None:
        score += -15 if dd < -50 else -8 if dd < -30 else 3
        if dd < -30: reasons.append('252 günlük zirveden düşüş derin')
    if vol is not None and vol > 60: score -= 10; reasons.append('Yıllıklandırılmış oynaklık yüksek')
    if f:
        eq, cash, st, lt = (num(f.get(k)) for k in ('equity','cash','short_term_debt','long_term_debt'))
        if None not in (eq,cash,st,lt) and eq > 0 and (st+lt-cash)/eq > 1.5:
            score -= 15; reasons.append('Net borç/özkaynak 1,5 üzerinde')
    return {'score':max(0,min(100,score)),'status':'HESAPLANDI' if price is not None else 'VERI_EKSIK','reasons':reasons}


def analyze(market, fundamentals):
    f_map = fundamentals.get('companies', {}) if isinstance(fundamentals,dict) else {}
    results=[]
    for r in market.get('records',[]):
        ticker=r.get('ticker')
        f=f_map.get(ticker)
        q=quality_motor(f); t=technical_motor(r); v=valuation_motor(r,f); risk=risk_motor(r,f)
        flow={'score':None,'status':'VERI_YOK','reasons':['AKD/takas/kurum verisi bağlı değil; bu motor karar puanına katılmadı']}
        blockers=[]
        if not f: blockers.append('Finansal tablo verisi yok')
        elif not f.get('source_url') or not f.get('period') or not fundamentals.get('as_of'):
            blockers.append('Finansal tablo kaynak/dönem/tarih bilgisi eksik')
        if q.get('score') is None: blockers.append('Kalite puanı üretilemedi')
        if v.get('fair_value') is None: blockers.append('Adil değer üretilemedi')
        if t.get('score') is None: blockers.append('Teknik veri eksik')
        if market.get('market_data_status') != 'DELAYED_OR_END_OF_DAY': blockers.append('Fiyat verisi durumu doğrulanamadı')
        try:
            age = (date.today() - date.fromisoformat(str(r.get('as_of'))[:10])).days
            if age < 0 or age > 5: blockers.append('Fiyat verisi tarihi güncel değil (5 takvim gününden eski veya gelecek tarih)')
        except (TypeError, ValueError):
            blockers.append('Fiyat verisinin tarihi yok veya okunamadı')
        blockers.append('AKD/takas verisi bağlı değil; beş motor tamamlanmadı')
        if blockers: decision='VERI_BEKLE'
        elif q['score'] < 45 or risk['score'] < 30: decision='UZAK_DUR'
        elif v.get('upside_pct',-999) >= 25 and q['score'] >= 65 and t['score'] >= 55: decision='AL_ADAYI'
        elif v.get('upside_pct',-999) < -10: decision='SAT_INCELE'
        else: decision='IZLE_BEKLE'
        results.append({'ticker':ticker,'price':r.get('price'),'as_of':r.get('as_of'),'decision':decision,'blockers':blockers,'motors':{'quality':q,'valuation':v,'timing':t,'risk':risk,'flow':flow}})
    return {'generated_at':datetime.now(timezone.utc).isoformat(),'engine_version':'1.0.0','source_market_generated_at':market.get('generated_at'),'market_data_status':market.get('market_data_status'),'fundamentals_as_of':fundamentals.get('as_of') if isinstance(fundamentals,dict) else None,'record_count':len(results),'decision_policy':'Eksik temel veri varsa AL/SAT kararı üretme; VERI_BEKLE. AKD/takas verisi yoksa akış motorunu puanlama dışı tut.','records':results}


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--market',default='data/market.json'); ap.add_argument('--fundamentals',default='data/fundamentals.json'); ap.add_argument('--output',default='data/analysis.json')
    a=ap.parse_args(); market=json.loads(Path(a.market).read_text(encoding='utf-8'))
    fp=Path(a.fundamentals); fundamentals=json.loads(fp.read_text(encoding='utf-8')) if fp.exists() else {'companies':{},'as_of':None}
    out=analyze(market,fundamentals); Path(a.output).parent.mkdir(parents=True,exist_ok=True); Path(a.output).write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
    counts={}
    for x in out['records']: counts[x['decision']]=counts.get(x['decision'],0)+1
    print(json.dumps({'output':a.output,'records':out['record_count'],'decisions':counts},ensure_ascii=False))
if __name__=='__main__': main()

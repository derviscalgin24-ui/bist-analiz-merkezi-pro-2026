#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Çoklu ajan özeti: data/analysis.json -> data/agents.json (motor 3.1 `motors` alanını okur)."""
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
SOURCE, OUTPUT = DATA_DIR / "analysis.json", DATA_DIR / "agents.json"
AGENTS = {"quality": "Kalite Ajanı", "valuation": "Gerçek Değer Ajanı", "timing": "Zamanlama Ajanı",
          "risk": "Risk Ajanı", "flow": "Kurum-Piyasa Ajanı"}


def read_json(path):
    if not path.exists():
        raise FileNotFoundError(f"Dosya bulunamadı: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def agent_result(name, m):
    if not isinstance(m, dict):
        return {"name": name, "status": "VERI_YOK", "score": None, "reasons": []}
    return {"name": name, "status": m.get("status", "VERI_YOK"), "score": m.get("score"),
            "fair_value": m.get("fair_value"), "upside_pct": m.get("upside_pct"),
            "confidence": m.get("confidence"), "reasons": m.get("reasons", [])}


def main():
    src = read_json(SOURCE)
    records = src.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("Analiz kayıtları boş veya geçersiz.")
    results = []
    for r in records:
        if not isinstance(r, dict) or not r.get("ticker"):
            continue
        motors = r.get("motors") or {}
        results.append({"ticker": r["ticker"], "price": r.get("price"), "decision": r.get("decision", "VERI_BEKLE"),
                        "score": r.get("score"), "yorum": r.get("yorum"),
                        "agents": {k: agent_result(n, motors.get(k)) for k, n in AGENTS.items()}})
    if not results:
        raise ValueError("Geçerli hisse kaydı bulunamadı.")
    if all(a["status"] == "VERI_YOK" for x in results for k, a in x["agents"].items() if k != "flow"):
        raise ValueError("Hiçbir kayıtta ajan verisi yok; analysis.json 'motors' alanı içermiyor (motor 3.1 gerekli).")
    kap = DATA_DIR / "kap_events.json"
    dist = Counter(x["decision"] for x in results)
    out = {"version": "1.2.0", "generated_at": datetime.now(timezone.utc).isoformat(),
           "source_generated_at": src.get("generated_at"), "source_engine_version": src.get("engine_version"),
           "universe_size": len(results), "agent_count": len(AGENTS), "ml_status": "EGITILMEDI",
           "kap_status": "BAGLI" if kap.exists() else "BAGLI_DEGIL", "mcp_status": "BAGLI_DEGIL",
           "decision_distribution": dict(dist), "records": results}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    tmp.replace(OUTPUT)
    print(f"İşlenen hisse: {len(results)} | ajan: {len(AGENTS)} | {dict(dist)} | {OUTPUT.stat().st_size} bayt")


if __name__ == "__main__":
    main()

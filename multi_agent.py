#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter

DATA_DIR = Path("data")
SOURCE = DATA_DIR / "analysis.json"
OUTPUT = DATA_DIR / "agents.json"

AGENTS = {
    "quality": "Kalite Ajanı",
    "valuation": "Gerçek Değer Ajanı",
    "timing": "Zamanlama Ajanı",
    "risk": "Risk Ajanı",
    "flow": "Kurum-Piyasa Ajanı",
}


def read_json(path):
    if not path.exists():
        raise FileNotFoundError(f"Dosya bulunamadı: {path}")

    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def agent_result(name, motor):
    if not isinstance(motor, dict):
        return {
            "name": name,
            "status": "VERI_YOK",
            "score": None,
            "reasons": []
        }

    return {
        "name": name,
        "status": motor.get("status", "VERI_YOK"),
        "score": motor.get("score"),
        "fair_value": motor.get("fair_value"),
        "upside_pct": motor.get("upside_pct"),
        "confidence": motor.get("confidence"),
        "reasons": motor.get("reasons", [])
    }


def main():
    print("BIST çoklu ajan analizi başlatıldı.")

    source = read_json(SOURCE)
    records = source.get("records")

    if not isinstance(records, list) or not records:
        raise ValueError("Analiz kayıtları boş veya geçersiz.")

    results = []

    for record in records:
        if not isinstance(record, dict):
            continue

        ticker = record.get("ticker")
        if not ticker:
            continue

        motors = record.get("motors", {})

        agents = {
            key: agent_result(name, motors.get(key))
            for key, name in AGENTS.items()
        }

        results.append({
            "ticker": ticker,
            "price": record.get("price"),
            "decision": record.get("decision", "VERI_BEKLE"),
            "agents": agents
        })

    if not results:
        raise ValueError("Geçerli hisse kaydı bulunamadı.")

    distribution = Counter(
        item["decision"] for item in results
    )

    output = {
        "version": "1.1.0",
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "source_generated_at": source.get(
            "generated_at"
        ),
        "source_engine_version": source.get(
            "engine_version"
        ),
        "universe_size": len(results),
        "agent_count": len(AGENTS),
        "ml_status": "EGITILMEDI",
        "kap_status": "BAGLI_DEGIL",
        "mcp_status": "BAGLI_DEGIL",
        "decision_distribution": dict(distribution),
        "records": results
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    temporary = OUTPUT.with_suffix(".tmp")

    with temporary.open("w", encoding="utf-8") as file:
        json.dump(
            output,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False
        )

    temporary.replace(OUTPUT)

    print(f"İşlenen hisse: {len(results)}")
    print(f"Ajan sayısı: {len(AGENTS)}")

    for decision, count in distribution.items():
        print(f"{decision}: {count}")

    print(f"Çıktı oluşturuldu: {OUTPUT}")
    print(f"Dosya boyutu: {OUTPUT.stat().st_size} byte")


if __name__ == "__main__":
    main()

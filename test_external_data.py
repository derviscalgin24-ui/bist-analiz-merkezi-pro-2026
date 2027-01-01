import sys, json
from datetime import datetime, timezone, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import external_data as ed

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def test_cross_checked():
    r = ed.merge_target(100, {"mean": 150, "low": 120, "high": 180, "count": 10}, {"mean": 160})
    assert r["status"] == "CAPRAZ_DOGRULANDI" and r["average_target"] == 150 and r["fair_value"] == 150


def test_conflict_no_average():
    r = ed.merge_target(100, {"mean": 150}, {"mean": 250})
    assert r["status"] == "UYUSMAZLIK" and "average_target" not in r


def test_single_source_and_sanity():
    assert ed.merge_target(100, {"mean": 140}, None)["status"] == "TEK_KAYNAK"
    assert ed.merge_target(100, {"mean": 900}, None) is None
    assert ed.merge_target(100, {"mean": -5}, {"mean": None}) is None


def test_build_foreign_range_and_prune():
    y = lambda t: {"mean": 120, "count": 5}
    b = lambda t: {"mean": 118, "foreign_pct": 37.5} if t == "A" else {"mean": 118, "foreign_pct": 140}
    old_t = {"OLD": {"as_of": (NOW - timedelta(days=3)).isoformat(), "average_target": 1},
             "STALE": {"as_of": (NOW - timedelta(days=40)).isoformat(), "average_target": 1}}
    t, o, st = ed.build(["A", "B"], {"A": 100, "B": 100}, y, b, old_t, {}, NOW)
    assert o["A"]["foreign_custody_pct"] == 37.5 and "B" not in o
    assert "OLD" in t and "STALE" not in t and t["A"]["average_target"] == 120


def test_source_errors_do_not_crash():
    def y(t): raise RuntimeError("ag hatasi")
    t, o, st = ed.build(["A"], {"A": 100}, y, None, {}, {}, NOW)
    assert t == {} and st["yahoo_err"] == 1


def test_pick_tickers_orders_by_turnover_and_skips_zero_volume():
    m = {"records": [{"ticker": "X", "price": 10, "volume": 100}, {"ticker": "Y", "price": 50, "volume": 100},
                     {"ticker": "Z", "price": 5, "volume": 0}]}
    assert ed.pick_tickers(m, 0) == ["Y", "X"] and ed.pick_tickers(m, 1) == ["Y"]

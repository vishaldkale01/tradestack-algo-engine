from datetime import datetime, timedelta

from scripts.research_entry_quality_replay import immediate_quality_reason


def _candles(closes):
    start = datetime(2026, 10, 16, 9, 0)
    rows = []
    for index, (open_, high, low, close) in enumerate(closes):
        rows.append({"timestamp": start + timedelta(minutes=index), "open": open_, "high": high,
                     "low": low, "close": close, "volume": 1})
    return rows


def test_immediate_gate_detects_bearish_exhaustion_without_future_candle():
    seed = [(100 - i, 101 - i, 98 - i, 99 - i) for i in range(55)]
    seed.extend([(45, 46, 35, 36), (36, 38, 30, 34)])
    assert immediate_quality_reason(_candles(seed), "BUY_PUT") == "RESEARCH_1M_EXHAUSTION_REJECTION"


def test_immediate_gate_does_not_reject_new_bearish_turn_after_bullish_candle():
    seed = [(100 - i * 0.2, 101 - i * 0.2, 99 - i * 0.2, 100.5 - i * 0.2) for i in range(55)]
    seed.extend([(90, 96, 89, 95), (95, 96, 89, 90)])
    assert immediate_quality_reason(_candles(seed), "BUY_PUT") is None

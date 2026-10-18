"""Replay-only entry-quality experiments.

This module monkey-patches the analyzer only for the lifetime of this research
process.  It never changes the paper/live configuration or persistence paths.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.analyzer.indicators import compute_indicators, resample_to_5min
from app.analyzer.trend_analyzer import TrendAnalyzer
from scripts.run_session_backtest import build_session_time_bounds, run_parquet_backtest


def _neutralize(result: dict, reason: str, variant: str) -> dict:
    original = result.get("signal")
    blocked = dict(result)
    blocked.update({
        "signal": "NEUTRAL",
        "decision": "REJECTED",
        "original_signal": original,
        "rejection_reason": reason,
        "reason": reason,
        "research_variant": variant,
    })
    return blocked


def immediate_quality_reason(candles: list[dict], direction: str) -> str | None:
    """Threshold-free 1-minute reversal evidence available at decision time."""
    if len(candles) < 55 or direction not in {"BUY_CALL", "BUY_PUT"}:
        return None
    frame = compute_indicators(candles)
    if len(frame) < 2:
        return None
    current, previous = frame.iloc[-1], frame.iloc[-2]
    candle, prior = candles[-1], candles[-2]
    body = abs(float(candle["close"]) - float(candle["open"]))
    prior_body = abs(float(prior["close"]) - float(prior["open"]))
    ema5_slope = float(current["ema5"] - previous["ema5"])
    macdh_slope = float(current["macdh"] - previous["macdh"])

    if direction == "BUY_PUT":
        same_direction = prior["close"] < prior["open"] and candle["close"] < candle["open"]
        adverse_wick = float(candle["close"]) - float(candle["low"])
        exhaustion = same_direction and body < prior_body and adverse_wick > body
        momentum_conflict = ema5_slope >= 0 or macdh_slope >= 0
    else:
        same_direction = prior["close"] > prior["open"] and candle["close"] > candle["open"]
        adverse_wick = float(candle["high"]) - float(candle["close"])
        exhaustion = same_direction and body < prior_body and adverse_wick > body
        momentum_conflict = ema5_slope <= 0 or macdh_slope <= 0

    if exhaustion:
        return "RESEARCH_1M_EXHAUSTION_REJECTION"
    if momentum_conflict:
        return "RESEARCH_1M_MOMENTUM_DETERIORATION"
    return None


def completed_5m_reason(candles: list[dict], direction: str) -> str | None:
    """Require the last fully completed 5-minute candle and EMA21 to agree."""
    if len(candles) < 55 or direction not in {"BUY_CALL", "BUY_PUT"}:
        return None
    frame = resample_to_5min(candles)
    if frame.empty:
        return None
    current_ts = pd.Timestamp(candles[-1]["timestamp"])
    decision_time = current_ts + timedelta(minutes=1)
    completed = frame[(frame.index + pd.Timedelta(minutes=5)) <= decision_time].copy()
    if len(completed) < 3:
        return None
    completed["ema21"] = completed["close"].ewm(span=21, adjust=False).mean()
    bar = completed.iloc[-1]
    if direction == "BUY_PUT":
        aligned = bar["close"] < bar["open"] and bar["close"] < bar["ema21"]
    else:
        aligned = bar["close"] > bar["open"] and bar["close"] > bar["ema21"]
    return None if aligned else "RESEARCH_COMPLETED_5M_NOT_ALIGNED"


def install_gate(variant: str):
    original = TrendAnalyzer.process_tick

    def gated(self, instrument_key, candle, is_index=False):
        result = original(self, instrument_key, candle, is_index)
        if not isinstance(result, dict) or result.get("signal") not in {"BUY_CALL", "BUY_PUT"}:
            return result
        candles = self._get_state(instrument_key).candles
        reason = (
            immediate_quality_reason(candles, result["signal"])
            if variant == "immediate_1m"
            else completed_5m_reason(candles, result["signal"])
        )
        return _neutralize(result, reason, variant) if reason else result

    TrendAnalyzer.process_tick = gated
    return original


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=("immediate_1m", "completed_5m"), required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--session-id")
    parser.add_argument("--start-time")
    parser.add_argument("--end-time")
    parser.add_argument("--output-dir", default="reports/research/immediate_1m_gate")
    args = parser.parse_args()
    start_iso, end_iso = build_session_time_bounds(args.date, args.start_time, args.end_time)
    original = install_gate(args.variant)
    try:
        asyncio.run(run_parquet_backtest(
            session_date=args.date,
            speed_multiplier=0.0,
            lots=1,
            start_time_iso=start_iso,
            end_time_iso=end_iso,
            session_id=args.session_id,
            research_analyzer_overrides={"RESEARCH_ENTRY_GATE": args.variant},
        ))
    finally:
        TrendAnalyzer.process_tick = original

    window = f"_{args.start_time.replace(':', '')}_{args.end_time.replace(':', '')}" if args.start_time and args.end_time else ""
    run_id = f"_{args.session_id}" if args.session_id else ""
    source = Path("scratch/backtest_reports") / f"{args.date}{run_id}{window}.json"
    destination = Path(args.output_dir) / f"{args.date}{run_id}{window}_{args.variant}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    metadata = {"variant": args.variant, "source_report": str(source), "report": str(destination)}
    print("[RESEARCH REPORT] " + json.dumps(metadata, sort_keys=True))


if __name__ == "__main__":
    main()

"""Controlled reconstruction using the shared replay engine, never live services.

Example: python scripts/research_morning_replay.py --variant baseline
Broker-refetched history is not an original live warmup snapshot.
"""
import argparse
import asyncio
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.run_session_backtest import run_parquet_backtest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=("baseline", "rsi_exception"), required=True)
    parser.add_argument("--history", default="scratch/recovered_broker_history_2026-09-29_2026-10-08.json")
    args = parser.parse_args()
    asyncio.run(run_parquet_backtest(
        session_date="2026-10-09", lots=1,
        session_id="a0639abf3aa348a5b944756c03cadb3d",
        start_time_iso="2026-10-09T09:15:00+05:30",
        end_time_iso="2026-10-09T10:15:00+05:30",
        research_history_file=args.history,
        research_analyzer_overrides={
            "ENABLE_OPENING_RANGE_ENTRY": False,
            "ENABLE_OPENING_TREND_RSI_EXCEPTION": args.variant == "rsi_exception",
        },
    ))
    source = Path("scratch/backtest_reports/2026-10-09_a0639abf3aa348a5b944756c03cadb3d_091500_101500.json")
    shutil.copy2(source, Path(f"scratch/morning_reconstruction_{args.variant}_2026-10-09.json"))


if __name__ == "__main__":
    main()

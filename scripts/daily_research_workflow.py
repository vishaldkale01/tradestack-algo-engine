"""Dry-run daily post-session research workflow.

This command only validates recordings and writes research artifacts under the
report root. MongoDB persistence is an explicit follow-up operation; routine
execution is intentionally not enabled by this script.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.analytics.research_workflow import build_backlog
from scripts.run_session_backtest import ReplayPreflightError, preflight_replay_session


def dry_run(data_root: str, report_root: str, dates: list[str]) -> dict:
    root = Path(report_root)
    root.mkdir(parents=True, exist_ok=True)
    reports = []
    for date in dates:
        report = {"schema_version": 1, "date": date, "valid": False, "dry_run": True}
        try:
            preflight = preflight_replay_session(data_root, date)
            report.update({"valid": True, "session_id": preflight["session_start"].get("session_id"),
                           "recording": {"parquet_files": len(preflight["parquet_files"]),
                                         "parquet_rows": preflight["parquet_rows"],
                                         "contract_count": preflight["contract_count"],
                                         "run_scope": preflight["run_scope"]},
                           "checks": ["clean metadata", "manifest start/stop", "effective config", "option-chain snapshots", "Parquet schema and row count"]})
        except (ReplayPreflightError, OSError, ValueError) as exc:
            report["error"] = str(exc)
        (root / f"{date}.json").write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
        reports.append(report)
    backlog = build_backlog(reports)
    (root / "research_backlog.json").write_text(json.dumps(backlog, indent=2) + "\n", encoding="utf-8")
    return {"reports": reports, "backlog": backlog}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dates", nargs="+", default=["2026-10-19", "2026-10-21", "2026-10-22"])
    parser.add_argument("--data-root", default="data/market_data")
    parser.add_argument("--report-root", default="scratch/daily_research")
    args = parser.parse_args()
    print(json.dumps(dry_run(args.data_root, args.report_root, args.dates), indent=2))


if __name__ == "__main__":
    main()

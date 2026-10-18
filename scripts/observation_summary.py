"""Read-only summary of the strategy-v2026.10.15 observation cohort."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def summarize(report_root: Path, target: int = 15) -> dict:
    reports = []
    for path in sorted(report_root.glob("*.json")):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if "date" in report:
            reports.append(report)
    valid = [r for r in reports if r.get("valid") is True]
    invalid = [r for r in reports if r.get("valid") is not True]
    return {
        "strategy_version": "strategy-v2026.10.15",
        "target_sessions": target,
        "valid_session_count": len(valid),
        "invalid_session_count": len(invalid),
        "remaining_sessions": max(0, target - len(valid)),
        "complete": len(valid) >= target,
        "sessions": [{"date": r.get("date"),
                       "session_id": next((s.get("session_id") for s in r.get("sessions", []) if s.get("valid")), None),
                       "valid": bool(r.get("valid")),
                       "reasons": r.get("reasons", []) or [reason for s in r.get("sessions", []) for reason in s.get("reasons", [])]}
                      for r in reports],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report-root", default="scratch/observation_reports")
    parser.add_argument("--output")
    args = parser.parse_args()
    summary = summarize(Path(args.report_root))
    text = json.dumps(summary, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()

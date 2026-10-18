"""Validate one paper-session recording for the 15-session observation period.

Read-only: this script inspects local metadata/manifests and writes a report
outside the recording directory. Incomplete sessions are never counted valid.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def validate(root: Path, session_date: str) -> dict:
    folder = root / session_date
    metadata_files = sorted(folder.glob("session_metadata_*.json"))
    manifests = sorted(folder.glob("session_manifest_*.jsonl"))
    result = {"date": session_date, "valid": False, "reasons": [], "sessions": []}
    if not metadata_files:
        result["reasons"].append("missing session metadata")
        return result
    for metadata_path in metadata_files:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        session_id = None
        events = []
        manifest_candidates = []
        for manifest in manifests:
            rows = []
            for line in manifest.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            starts = [r for r in rows if r.get("event") == "session_start"]
            if starts:
                manifest_candidates.append((len(rows), manifest.name, rows))
        if manifest_candidates:
            _, _, events = max(manifest_candidates, key=lambda item: item[0])
            session_id = next((r.get("session_id") for r in events if r.get("event") == "session_start"), None)
        reasons = []
        if metadata.get("status") != "COMPLETED_CLEAN" or not metadata.get("is_valid_session"):
            reasons.append("recording is not COMPLETED_CLEAN")
        if int(metadata.get("events_dropped", metadata.get("records_dropped", 0)) or 0):
            reasons.append("recording has dropped events")
        if not session_id:
            reasons.append("manifest session_start/session_id missing")
        stop = [r for r in events if r.get("event") == "session_stop"]
        if not stop:
            reasons.append("manifest session_stop missing")
        decisions = [r for r in events if r.get("event") == "decision"]
        identifiers_missing = sum(1 for r in decisions if not r.get("session_id") or not r.get("strategy_version"))
        if identifiers_missing:
            reasons.append(f"{identifiers_missing} decision records missing identity")
        result["sessions"].append({"metadata": metadata_path.name, "session_id": session_id,
            "events": len(events), "decisions": len(decisions),
            "decision_counts": dict(Counter((r.get("decision") or r.get("signal_data", {}).get("decision") or "UNKNOWN") for r in decisions)),
            "reasons": reasons, "valid": not reasons})
    result["valid"] = any(s["valid"] for s in result["sessions"])
    if not result["valid"]:
        result["reasons"].append("no complete valid session found")
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--data-root", default="data/market_data")
    parser.add_argument("--output", help="write validation result outside the recording directory")
    args = parser.parse_args()
    report = validate(Path(args.data_root), args.date)
    text = json.dumps(report, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()

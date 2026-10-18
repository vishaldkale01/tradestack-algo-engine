"""
MongoDB Diagnostics and Timeline Reconstruction Tool.
Read-Only Query Engine for diagnosing historical gaps, verifying persistence evidence,
and auditing trades, signals, snapshots, and audit logs.
"""

import argparse
import asyncio
from datetime import datetime, time, date as dt_date, timezone
import json
import os
import sys
from typing import Dict, List, Optional, Any
from zoneinfo import ZoneInfo

# Add project root to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

from app.database import get_database

IST = ZoneInfo("Asia/Kolkata")


class MongoGapDiagnostics:
    """
    Read-only diagnostic analyzer that queries MongoDB collections to reconstruct
    the operational timeline around system gaps and audit data integrity.
    """

    def __init__(self, db=None):
        self._db = db

    async def _get_db(self):
        if self._db is not None:
            return self._db
        return await get_database()

    @staticmethod
    def parse_ist_datetime(date_str: str, time_str: str) -> datetime:
        """Parse date and time strings into a timezone-naive IST datetime."""
        d = datetime.strptime(date_str, "%Y-%m-%d").date()
        t_parts = list(map(int, time_str.split(":")))
        if len(t_parts) == 2:
            t = time(t_parts[0], t_parts[1], 0)
        else:
            t = time(t_parts[0], t_parts[1], t_parts[2])
        return datetime.combine(d, t)

    @staticmethod
    def normalize_dt(dt_val: Any) -> Optional[datetime]:
        """
        Convert various datetime representations (aware UTC, aware IST, naive, ISO strings, epoch)
        to a consistent naive datetime in IST.
        """
        if dt_val is None:
            return None
        if isinstance(dt_val, str):
            try:
                # Handle trailing Z or timezone offsets
                dt_obj = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
            except Exception:
                try:
                    dt_obj = datetime.strptime(dt_val, "%Y-%m-%d %H:%M:%S")
                except Exception:
                    return None
        elif isinstance(dt_val, (int, float)):
            # Epoch milliseconds or seconds
            dt_obj = datetime.fromtimestamp(dt_val / 1000 if dt_val > 1e11 else dt_val, tz=timezone.utc)
        elif isinstance(dt_val, datetime):
            dt_obj = dt_val
        else:
            return None

        # Convert timezone-aware datetimes to naive IST
        if dt_obj.tzinfo is not None:
            dt_ist = dt_obj.astimezone(IST)
            return dt_ist.replace(tzinfo=None)
        return dt_obj

    async def analyze_gap(
        self,
        target_date: str = "2026-09-29",
        gap_start_str: str = "11:18:39",
        gap_end_str: str = "12:53:10",
        user_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Reconstruct the timeline around the specified gap window using strictly read-only queries.
        """
        db = await self._get_db()

        day_start = self.parse_ist_datetime(target_date, "00:00:00")
        day_end = self.parse_ist_datetime(target_date, "23:59:59")
        gap_start = self.parse_ist_datetime(target_date, gap_start_str)
        gap_end = self.parse_ist_datetime(target_date, gap_end_str)

        # ------------------------------------------------------------------
        # 1. Fetch db.trades (Read-Only)
        # ------------------------------------------------------------------
        db_errors = []
        trade_filter = {}
        if user_id:
            trade_filter["user_id"] = user_id

        raw_trades = []
        try:
            raw_trades = await db.trades.find(trade_filter).to_list(length=1000)
        except Exception as e:
            db_errors.append(f"trades: {str(e)}")
            raw_trades = []

        trades_for_day = []
        active_trades_in_gap = []

        for t in raw_trades:
            created = self.normalize_dt(t.get("created_at") or t.get("entry", {}).get("time"))
            updated = self.normalize_dt(t.get("updated_at"))
            exit_time = self.normalize_dt(t.get("exit", {}).get("time"))

            if created and day_start <= created <= day_end:
                t_record = {
                    "id": str(t.get("id") or t.get("_id")),
                    "user_id": t.get("user_id"),
                    "symbol": t.get("symbol"),
                    "label": t.get("label"),
                    "trade_type": str(t.get("trade_type")),
                    "status": str(t.get("status")),
                    "mode": t.get("mode"),
                    "created_at": created.isoformat() if created else None,
                    "updated_at": updated.isoformat() if updated else None,
                    "entry_price": t.get("entry", {}).get("price"),
                    "entry_time": created.isoformat() if created else None,
                    "exit_price": t.get("exit", {}).get("price"),
                    "exit_time": exit_time.isoformat() if exit_time else None,
                    "exit_reason": t.get("exit", {}).get("reason"),
                    "pnl": t.get("pnl", {}).get("absolute", t.get("pnl", {}).get("realized", t.get("exit", {}).get("pnl_amount"))),
                    "trailing_sl": t.get("risk_params", {}).get("trailing_sl"),
                    "initial_sl": t.get("risk_params", {}).get("initial_sl"),
                    "target": t.get("risk_params", {}).get("target"),
                }
                trades_for_day.append(t_record)

                # Overlap calculation
                is_open_in_gap = False
                if created <= gap_start:
                    if exit_time is None or exit_time >= gap_end or (updated and updated >= gap_end):
                        is_open_in_gap = True
                elif gap_start <= created <= gap_end:
                    is_open_in_gap = True

                if is_open_in_gap:
                    active_trades_in_gap.append(t_record)

        # ------------------------------------------------------------------
        # 2. Fetch db.signals (Read-Only)
        # ------------------------------------------------------------------
        signal_filter = {}
        if user_id:
            signal_filter["user_id"] = user_id

        raw_signals = []
        try:
            raw_signals = await db.signals.find(signal_filter).to_list(length=10000)
        except Exception as e:
            db_errors.append(f"signals: {str(e)}")
            raw_signals = []

        signals_before_gap = []
        signals_during_gap = []
        signals_after_gap = []

        for s in raw_signals:
            sig_ts = self.normalize_dt(s.get("timestamp") or s.get("candle", {}).get("timestamp"))
            if sig_ts and day_start <= sig_ts <= day_end:
                s_record = {
                    "id": str(s.get("_id")),
                    "timestamp": sig_ts,
                    "instrument": s.get("instrument"),
                    "signal": s.get("signal_data", {}).get("signal"),
                    "setup": s.get("signal_data", {}).get("setup"),
                    "score": s.get("signal_data", {}).get("confidence", s.get("signal_data", {}).get("score")),
                    "candle_close": s.get("candle", {}).get("close"),
                }
                if sig_ts < gap_start:
                    signals_before_gap.append(s_record)
                elif gap_start <= sig_ts <= gap_end:
                    signals_during_gap.append(s_record)
                else:
                    signals_after_gap.append(s_record)

        signals_before_gap.sort(key=lambda x: x["timestamp"])
        signals_during_gap.sort(key=lambda x: x["timestamp"])
        signals_after_gap.sort(key=lambda x: x["timestamp"])

        # ------------------------------------------------------------------
        # 3. Fetch db.snapshots (Read-Only)
        # ------------------------------------------------------------------
        snapshot_filter = {}
        if user_id:
            snapshot_filter["user_id"] = user_id

        raw_snapshots = []
        try:
            raw_snapshots = await db.snapshots.find(snapshot_filter).to_list(length=5000)
        except Exception as e:
            db_errors.append(f"snapshots: {str(e)}")
            raw_snapshots = []

        snapshots_before_gap = []
        snapshots_during_gap = []
        snapshots_after_gap = []

        for snap in raw_snapshots:
            snap_ts = self.normalize_dt(snap.get("timestamp"))
            if snap_ts and day_start <= snap_ts <= day_end:
                snap_rec = {
                    "id": str(snap.get("_id")),
                    "timestamp": snap_ts,
                    "spot_price": snap.get("spot_price"),
                    "pcr": snap.get("pcr"),
                    "indicators_stale": snap.get("indicators", {}).get("indicators_stale"),
                    "indicators_age_seconds": snap.get("indicators", {}).get("indicators_age_seconds"),
                    "rejection_reason": snap.get("rejection_reason"),
                }
                if snap_ts < gap_start:
                    snapshots_before_gap.append(snap_rec)
                elif gap_start <= snap_ts <= gap_end:
                    snapshots_during_gap.append(snap_rec)
                else:
                    snapshots_after_gap.append(snap_rec)

        snapshots_before_gap.sort(key=lambda x: x["timestamp"])
        snapshots_during_gap.sort(key=lambda x: x["timestamp"])
        snapshots_after_gap.sort(key=lambda x: x["timestamp"])

        # ------------------------------------------------------------------
        # 4. Fetch db.audit_logs (Read-Only)
        # ------------------------------------------------------------------
        raw_audits = []
        try:
            raw_audits = await db.audit_logs.find({}).to_list(length=5000)
        except Exception as e:
            db_errors.append(f"audit_logs: {str(e)}")
            raw_audits = []

        audits_before_gap = []
        audits_during_gap = []
        audits_after_gap = []

        for a in raw_audits:
            a_ts = self.normalize_dt(a.get("timestamp"))
            if a_ts and day_start <= a_ts <= day_end:
                a_rec = {
                    "id": str(a.get("_id")),
                    "timestamp": a_ts,
                    "event_type": a.get("event_type", a.get("event")),
                    "user_id": a.get("user_id"),
                    "details": a.get("details"),
                }
                if a_ts < gap_start:
                    audits_before_gap.append(a_rec)
                elif gap_start <= a_ts <= gap_end:
                    audits_during_gap.append(a_rec)
                else:
                    audits_after_gap.append(a_rec)

        audits_before_gap.sort(key=lambda x: x["timestamp"])
        audits_during_gap.sort(key=lambda x: x["timestamp"])
        audits_after_gap.sort(key=lambda x: x["timestamp"])

        # ------------------------------------------------------------------
        # 5. Determine Boundary Events
        # ------------------------------------------------------------------
        all_before_events = []
        if signals_before_gap:
            all_before_events.append(("signals", signals_before_gap[-1]["timestamp"], signals_before_gap[-1]))
        if snapshots_before_gap:
            all_before_events.append(("snapshots", snapshots_before_gap[-1]["timestamp"], snapshots_before_gap[-1]))
        if audits_before_gap:
            all_before_events.append(("audit_logs", audits_before_gap[-1]["timestamp"], audits_before_gap[-1]))

        last_before_event = max(all_before_events, key=lambda x: x[1]) if all_before_events else None

        all_after_events = []
        if signals_after_gap:
            all_after_events.append(("signals", signals_after_gap[0]["timestamp"], signals_after_gap[0]))
        if snapshots_after_gap:
            all_after_events.append(("snapshots", snapshots_after_gap[0]["timestamp"], snapshots_after_gap[0]))
        if audits_after_gap:
            all_after_events.append(("audit_logs", audits_after_gap[0]["timestamp"], audits_after_gap[0]))

        first_after_event = min(all_after_events, key=lambda x: x[1]) if all_after_events else None

        silence_duration_seconds = 0.0
        if last_before_event and first_after_event:
            silence_duration_seconds = (first_after_event[1] - last_before_event[1]).total_seconds()

        # ------------------------------------------------------------------
        # 6. Rigorous Persistence & Diagnostic Assessment
        # ------------------------------------------------------------------
        total_signals = len(signals_before_gap) + len(signals_during_gap) + len(signals_after_gap)
        total_snapshots = len(snapshots_before_gap) + len(snapshots_during_gap) + len(snapshots_after_gap)
        total_trades = len(trades_for_day)
        total_audits = len(audits_before_gap) + len(audits_during_gap) + len(audits_after_gap)

        has_snapshots_during = len(snapshots_during_gap) > 0
        has_signals_during = len(signals_during_gap) > 0

        # Nuanced Classification
        if len(db_errors) == 4:
            nature_of_gap = f"DATABASE_UNREACHABLE (Failed to query MongoDB collections: {'; '.join(db_errors)})"
            status = "DATABASE_ERROR"
        elif total_signals == 0 and total_snapshots == 0 and total_trades == 0 and total_audits <= 1:
            nature_of_gap = "INCONCLUSIVE_FROM_MONGODB_ALONE (Application-wide telemetry absent in this MongoDB instance; verify runtime logs / replay database)"
            status = "NO_TELEMETRY_FOR_DATE"
        elif has_snapshots_during and not has_signals_during:
            nature_of_gap = "EVALUATION_GAP_ONLY (MongoDB persistence active; snapshots written periodically, but signal evaluation skipped or gated)"
            status = "EVALUATION_GAP"
        elif has_signals_during and not has_snapshots_during:
            nature_of_gap = "SNAPSHOT_PERSISTENCE_GAP (Signals evaluated and saved, but periodic option chain snapshots missing)"
            status = "SNAPSHOT_GAP"
        elif not has_snapshots_during and not has_signals_during:
            nature_of_gap = "FEED_OR_PERSISTENCE_SILENCE (Both signal evaluations and periodic snapshots ceased during the gap window)"
            status = "FEED_AND_EVALUATION_GAP"
        else:
            nature_of_gap = "HEALTHY_TELEMETRY (Records present across all categories during the window)"
            status = "HEALTHY"

        report = {
            "target_date": target_date,
            "status": status,
            "gap_window": {
                "start": gap_start.isoformat(),
                "end": gap_end.isoformat(),
                "expected_duration_seconds": (gap_end - gap_start).total_seconds(),
            },
            "last_event_before_gap": {
                "collection": last_before_event[0] if last_before_event else "NONE",
                "timestamp": last_before_event[1].isoformat() if last_before_event else None,
                "summary": str(last_before_event[2]) if last_before_event else None,
            },
            "first_event_after_gap": {
                "collection": first_after_event[0] if first_after_event else "NONE",
                "timestamp": first_after_event[1].isoformat() if first_after_event else None,
                "summary": str(first_after_event[2]) if first_after_event else None,
            },
            "measured_silence_seconds": silence_duration_seconds,
            "counts": {
                "trades_total_for_day": len(trades_for_day),
                "trades_active_during_gap": len(active_trades_in_gap),
                "signals_before_gap": len(signals_before_gap),
                "signals_during_gap": len(signals_during_gap),
                "signals_after_gap": len(signals_after_gap),
                "snapshots_before_gap": len(snapshots_before_gap),
                "snapshots_during_gap": len(snapshots_during_gap),
                "snapshots_after_gap": len(snapshots_after_gap),
                "audits_before_gap": len(audits_before_gap),
                "audits_during_gap": len(audits_during_gap),
                "audits_after_gap": len(audits_after_gap),
            },
            "active_trades_during_gap": active_trades_in_gap,
            "trades_for_day": trades_for_day,
            "persistence_assessment": {
                "mongodb_accessible": len(db_errors) == 0,
                "db_errors": db_errors,
                "snapshots_written_during_gap": len(snapshots_during_gap),
                "signals_written_during_gap": len(signals_during_gap),
                "nature_of_gap": nature_of_gap,
            },
            "evidence_classification": {
                "confirmed_mongodb_evidence": [
                    f"Read-only query of collections 'trades' ({len(trades_for_day)} docs), 'signals' ({total_signals} docs), 'snapshots' ({total_snapshots} docs), 'audit_logs' ({total_audits} docs)",
                    f"Active trades overlapping gap window in DB: {len(active_trades_in_gap)}",
                    f"Signals recorded during gap window: {len(signals_during_gap)}",
                    f"Snapshots recorded during gap window: {len(snapshots_during_gap)}",
                ],
                "inferred_likely_causes": [
                    "Active-trade evaluation bypass in trading_manager.py (pre-Task 3) skipping TrendAnalyzer.process_tick() during open positions",
                    "Database write timeouts / network unreachability (as corroborated by runtime error logs during Atlas connection dropouts)",
                ],
                "unavailable_or_missing_evidence": [
                    "Dedicated watchdog heartbeat telemetry in MongoDB prior to Task 4 implementation",
                    "Real-time broker transport TCP frames during disconnects (unless captured in Parquet sidecar stream)",
                ],
            },
        }

        return report

    def format_report_text(self, report: Dict[str, Any]) -> str:
        """Format the diagnostic report into a readable text report."""
        lines = []
        lines.append("=" * 80)
        lines.append(f"  MONGODB GAP & PERSISTENCE DIAGNOSTICS REPORT — {report['target_date']}")
        lines.append("=" * 80)
        lines.append("")
        lines.append(f"Status:            {report['status']}")
        lines.append(f"Target Gap Window: {report['gap_window']['start']} to {report['gap_window']['end']} IST")
        lines.append(f"Expected Duration: {report['gap_window']['expected_duration_seconds']:.1f}s (~{report['gap_window']['expected_duration_seconds']/60:.1f} minutes)")
        lines.append(f"Measured Silence:  {report['measured_silence_seconds']:.1f}s (~{report['measured_silence_seconds']/60:.1f} minutes)")
        lines.append("")

        lines.append("--- 1. BOUNDARY EVENTS AROUND GAP ---")
        lines.append(f"  Last Event Before Gap: [{report['last_event_before_gap']['collection']}] at {report['last_event_before_gap']['timestamp']}")
        lines.append(f"  First Event After Gap:  [{report['first_event_after_gap']['collection']}] at {report['first_event_after_gap']['timestamp']}")
        lines.append("")

        lines.append("--- 2. ACTIVITY BREAKDOWN ACROSS COLLECTIONS ---")
        c = report["counts"]
        lines.append(f"  {'Collection':<15} | {'Before Gap':<12} | {'During Gap':<12} | {'After Gap':<12}")
        lines.append("  " + "-" * 57)
        lines.append(f"  {'signals':<15} | {c['signals_before_gap']:<12} | {c['signals_during_gap']:<12} | {c['signals_after_gap']:<12}")
        lines.append(f"  {'snapshots':<15} | {c['snapshots_before_gap']:<12} | {c['snapshots_during_gap']:<12} | {c['snapshots_after_gap']:<12}")
        lines.append(f"  {'audit_logs':<15} | {c['audits_before_gap']:<12} | {c['audits_during_gap']:<12} | {c['audits_after_gap']:<12}")
        lines.append("")

        lines.append("--- 3. ACTIVE TRADE STATE DURING GAP ---")
        active = report["active_trades_during_gap"]
        if active:
            lines.append(f"  Found {len(active)} active trade(s) overlapping the gap:")
            for t in active:
                lines.append(f"    - ID: {t['id']} | Symbol: {t['symbol']} ({t['label']}, {t['trade_type']})")
                lines.append(f"      Status: {t['status']} | Mode: {t['mode']}")
                lines.append(f"      Entry: Rs.{t['entry_price']} @ {t['entry_time']}")
                lines.append(f"      Exit:  Rs.{t['exit_price']} @ {t['exit_time']} (Reason: {t['exit_reason']}, PnL: Rs.{t['pnl']})")
                lines.append(f"      Updated At: {t['updated_at']}")
        else:
            lines.append("  No active trades found overlapping the gap window in MongoDB.")
        lines.append("")

        lines.append("--- 4. PERSISTENCE ASSESSMENT ---")
        pa = report["persistence_assessment"]
        lines.append(f"  MongoDB Accessible:               {pa['mongodb_accessible']}")
        lines.append(f"  Snapshots Written During Gap:     {pa['snapshots_written_during_gap']}")
        lines.append(f"  Signals Written During Gap:       {pa['signals_written_during_gap']}")
        lines.append(f"  Assessment:                       {pa['nature_of_gap']}")
        lines.append("")

        lines.append("--- 5. EVIDENCE CLASSIFICATION ---")
        lines.append("  [A] Confirmed MongoDB Evidence:")
        for item in report["evidence_classification"]["confirmed_mongodb_evidence"]:
            lines.append(f"      * {item}")
        lines.append("  [B] Inferred / Likely Causes:")
        for item in report["evidence_classification"]["inferred_likely_causes"]:
            lines.append(f"      * {item}")
        lines.append("  [C] Unavailable / Missing Evidence:")
        for item in report["evidence_classification"]["unavailable_or_missing_evidence"]:
            lines.append(f"      * {item}")
        lines.append("=" * 80)

        return "\n".join(lines)


async def main():
    parser = argparse.ArgumentParser(description="MongoDB Gap and Persistence Diagnostics")
    parser.add_argument("--date", default="2026-09-29", help="Target session date (YYYY-MM-DD)")
    parser.add_argument("--gap-start", default="11:18:39", help="Gap start time (HH:MM:SS)")
    parser.add_argument("--gap-end", default="12:53:10", help="Gap end time (HH:MM:SS)")
    parser.add_argument("--user-id", default=None, help="Optional user ID filter")
    parser.add_argument("--json", action="store_true", help="Output raw JSON instead of text report")

    args = parser.parse_args()

    diagnostics = MongoGapDiagnostics()
    report = await diagnostics.analyze_gap(
        target_date=args.date,
        gap_start_str=args.gap_start,
        gap_end_str=args.gap_end,
        user_id=args.user_id,
    )

    if args.json:
        def default_serializer(obj):
            if isinstance(obj, (datetime, dt_date)):
                return obj.isoformat()
            return str(obj)
        print(json.dumps(report, indent=2, default=default_serializer))
    else:
        print(diagnostics.format_report_text(report))


if __name__ == "__main__":
    asyncio.run(main())

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest

from scripts.mongodb_diagnostics import MongoGapDiagnostics


class TestMongoGapDiagnostics:
    """
    Comprehensive regression test suite for MongoGapDiagnostics read-only analyzer.
    Validates timeline reconstruction, gap classification, active trade tracking,
    exception handling, timezone normalization, and strict read-only guarantees.
    """

    def test_01_empty_trading_day_telemetry_inconclusive(self):
        """1. Completely empty trading-day telemetry -> NO_TELEMETRY_FOR_DATE / INCONCLUSIVE."""
        async def _test():
            target_date = "2026-09-29"
            gap_start = "11:18:39"
            gap_end = "12:53:10"

            db_mock = MagicMock()
            db_mock.trades.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.signals.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.snapshots.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.audit_logs.find.return_value.to_list = AsyncMock(return_value=[])

            diag = MongoGapDiagnostics(db=db_mock)
            report = await diag.analyze_gap(target_date, gap_start, gap_end)

            assert report["status"] == "NO_TELEMETRY_FOR_DATE"
            assert "INCONCLUSIVE_FROM_MONGODB_ALONE" in report["persistence_assessment"]["nature_of_gap"]
            assert report["counts"]["trades_total_for_day"] == 0
            assert report["counts"]["signals_during_gap"] == 0
            assert report["counts"]["snapshots_during_gap"] == 0
            assert report["last_event_before_gap"]["collection"] == "NONE"
            assert report["first_event_after_gap"]["collection"] == "NONE"

        asyncio.run(_test())

    def test_02_snapshot_gap_with_continuing_signals(self):
        """2. Missing snapshots with continuing signals -> SNAPSHOT_GAP."""
        async def _test():
            target_date = "2026-09-29"
            gap_start = "11:18:39"
            gap_end = "12:53:10"

            db_mock = MagicMock()
            # Signal occurring right inside gap window at 11:45:00
            sig_gap = {
                "_id": "sig_mid",
                "timestamp": datetime(2026, 9, 29, 11, 45, 0),
                "instrument": "NSE_INDEX|Nifty Bank",
                "signal_data": {"signal": "NEUTRAL", "setup": "RANGE_WAIT", "score": 3},
                "candle": {"close": 54050.0}
            }
            db_mock.signals.find.return_value.to_list = AsyncMock(return_value=[sig_gap])
            db_mock.snapshots.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.trades.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.audit_logs.find.return_value.to_list = AsyncMock(return_value=[])

            diag = MongoGapDiagnostics(db=db_mock)
            report = await diag.analyze_gap(target_date, gap_start, gap_end)

            assert report["status"] == "SNAPSHOT_GAP"
            assert "SNAPSHOT_PERSISTENCE_GAP" in report["persistence_assessment"]["nature_of_gap"]
            assert report["counts"]["signals_during_gap"] == 1
            assert report["counts"]["snapshots_during_gap"] == 0

        asyncio.run(_test())

    def test_03_evaluation_gap_with_continuing_snapshots(self):
        """3. Missing signals with continuing snapshots -> EVALUATION_GAP."""
        async def _test():
            target_date = "2026-09-29"
            gap_start = "11:18:39"
            gap_end = "12:53:10"

            db_mock = MagicMock()
            snap1 = {"_id": "snap_1", "timestamp": datetime(2026, 9, 29, 11, 25, 0), "spot_price": 54000.0, "pcr": 1.1, "indicators": {}}
            snap2 = {"_id": "snap_2", "timestamp": datetime(2026, 9, 29, 11, 30, 0), "spot_price": 54020.0, "pcr": 1.1, "indicators": {}}

            db_mock.snapshots.find.return_value.to_list = AsyncMock(return_value=[snap1, snap2])
            db_mock.signals.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.trades.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.audit_logs.find.return_value.to_list = AsyncMock(return_value=[])

            diag = MongoGapDiagnostics(db=db_mock)
            report = await diag.analyze_gap(target_date, gap_start, gap_end)

            assert report["status"] == "EVALUATION_GAP"
            assert "EVALUATION_GAP_ONLY" in report["persistence_assessment"]["nature_of_gap"]
            assert report["counts"]["snapshots_during_gap"] == 2
            assert report["counts"]["signals_during_gap"] == 0

        asyncio.run(_test())

    def test_04_overlapping_active_trade_detection(self):
        """4. Overlapping active trade during diagnostic window."""
        async def _test():
            target_date = "2026-09-29"
            gap_start = "11:18:39"
            gap_end = "12:53:10"

            db_mock = MagicMock()
            overlapping_trade = {
                "_id": "trade_gap_1",
                "id": "trade_gap_1",
                "user_id": "test_user",
                "symbol": "NSE_FO|54100PE",
                "label": "54100_PE",
                "trade_type": "PUT",
                "mode": "PAPER",
                "status": "CLOSED",
                "created_at": datetime(2026, 9, 29, 11, 18, 0),
                "updated_at": datetime(2026, 9, 29, 12, 53, 10),
                "entry": {
                    "price": 314.55,
                    "time": datetime(2026, 9, 29, 11, 18, 0),
                    "index_price": 53863.5
                },
                "exit": {
                    "price": 345.0,
                    "time": datetime(2026, 9, 29, 12, 53, 10),
                    "reason": "STOP_LOSS",
                    "pnl_amount": 913.5
                },
                "risk_params": {"initial_sl": 53900.0, "trailing_sl": 53880.0, "target": 53700.0}
            }

            db_mock.trades.find.return_value.to_list = AsyncMock(return_value=[overlapping_trade])
            db_mock.signals.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.snapshots.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.audit_logs.find.return_value.to_list = AsyncMock(return_value=[])

            diag = MongoGapDiagnostics(db=db_mock)
            report = await diag.analyze_gap(target_date, gap_start, gap_end)

            assert report["counts"]["trades_total_for_day"] == 1
            assert report["counts"]["trades_active_during_gap"] == 1
            active_t = report["active_trades_during_gap"][0]
            assert active_t["symbol"] == "NSE_FO|54100PE"
            assert active_t["entry_price"] == 314.55
            assert active_t["exit_price"] == 345.0
            assert active_t["exit_reason"] == "STOP_LOSS"
            assert active_t["trailing_sl"] == 53880.0
            assert active_t["target"] == 53700.0

        asyncio.run(_test())

    def test_05_db_query_exception_handling_resilience(self):
        """5. Database query exception handling (e.g., ServerSelectionTimeoutError)."""
        async def _test():
            target_date = "2026-09-29"
            gap_start = "11:18:39"
            gap_end = "12:53:10"

            db_mock = MagicMock()
            # Simulate network/timeout error across queries
            db_mock.trades.find.return_value.to_list = AsyncMock(side_effect=Exception("Connection timeout"))
            db_mock.signals.find.return_value.to_list = AsyncMock(side_effect=Exception("Connection timeout"))
            db_mock.snapshots.find.return_value.to_list = AsyncMock(side_effect=Exception("Connection timeout"))
            db_mock.audit_logs.find.return_value.to_list = AsyncMock(side_effect=Exception("Connection timeout"))

            diag = MongoGapDiagnostics(db=db_mock)
            report = await diag.analyze_gap(target_date, gap_start, gap_end)

            assert report["status"] == "DATABASE_ERROR"
            assert report["persistence_assessment"]["mongodb_accessible"] is False
            assert len(report["persistence_assessment"]["db_errors"]) == 4
            assert "DATABASE_UNREACHABLE" in report["persistence_assessment"]["nature_of_gap"]

        asyncio.run(_test())

    def test_06_timezone_boundary_and_format_normalization(self):
        """6. UTC/IST timezone boundary handling (UTC ISO with Z, IST offset, naive, epoch ms/sec)."""
        # UTC string with Z (05:48:39 UTC == 11:18:39 IST)
        dt1 = MongoGapDiagnostics.normalize_dt("2026-09-29T05:48:39Z")
        assert dt1 == datetime(2026, 9, 29, 11, 18, 39)

        # IST string with offset +05:30
        dt2 = MongoGapDiagnostics.normalize_dt("2026-09-29T11:18:39+05:30")
        assert dt2 == datetime(2026, 9, 29, 11, 18, 39)

        # Timezone-aware UTC datetime object
        dt_aware = datetime(2026, 9, 29, 5, 48, 39, tzinfo=timezone.utc)
        dt3 = MongoGapDiagnostics.normalize_dt(dt_aware)
        assert dt3 == datetime(2026, 9, 29, 11, 18, 39)

        # Naive datetime object (already IST)
        dt_naive = datetime(2026, 9, 29, 11, 18, 39)
        dt4 = MongoGapDiagnostics.normalize_dt(dt_naive)
        assert dt4 == datetime(2026, 9, 29, 11, 18, 39)

        # Epoch milliseconds (1790660919000 corresponds to 2026-09-29 05:48:39 UTC)
        epoch_ms = int(datetime(2026, 9, 29, 5, 48, 39, tzinfo=timezone.utc).timestamp() * 1000)
        dt5 = MongoGapDiagnostics.normalize_dt(epoch_ms)
        assert dt5 == datetime(2026, 9, 29, 11, 18, 39)

        # Epoch seconds (float)
        epoch_sec = datetime(2026, 9, 29, 5, 48, 39, tzinfo=timezone.utc).timestamp()
        dt6 = MongoGapDiagnostics.normalize_dt(epoch_sec)
        assert dt6 == datetime(2026, 9, 29, 11, 18, 39)

        # Invalid formats return None gracefully
        assert MongoGapDiagnostics.normalize_dt(None) is None
        assert MongoGapDiagnostics.normalize_dt("invalid-date-string") is None
        assert MongoGapDiagnostics.normalize_dt([]) is None

    def test_07_strict_read_only_verification_no_writes(self):
        """7. Strict read-only verification (assert zero write calls on any collection)."""
        async def _test():
            db_mock = MagicMock()
            db_mock.trades.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.signals.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.snapshots.find.return_value.to_list = AsyncMock(return_value=[])
            db_mock.audit_logs.find.return_value.to_list = AsyncMock(return_value=[])

            diag = MongoGapDiagnostics(db=db_mock)
            await diag.analyze_gap("2026-09-29")

            # Verify zero write calls on any collection
            for col_name in ["trades", "signals", "snapshots", "audit_logs"]:
                col = getattr(db_mock, col_name)
                assert not col.insert_one.called
                assert not col.insert_many.called
                assert not col.update_one.called
                assert not col.update_many.called
                assert not col.replace_one.called
                assert not col.delete_one.called
                assert not col.delete_many.called
                assert not col.bulk_write.called

        asyncio.run(_test())

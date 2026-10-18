"""
tests/test_fill_simulator.py
----------------------------
Isolated unit test suite for OrderBookFillSimulator and IndianDerivativesFeeEngine.
Validates exact mathematical fill prices, depth sweep VWAP, market impact penalties,
latency injection adverse selection, queue tracking, and itemized fees.
"""

import unittest
import asyncio
from datetime import datetime

from app.utils.clock import SimulationClock
from app.services.fill_simulator import (
    OrderBookFillSimulator,
    IndianDerivativesFeeEngine,
    OrderBookState,
    BookLevel
)


class TestOrderBookFillSimulator(unittest.TestCase):

    def test_01_thin_vs_thick_book_hand_computed_vwap(self):
        """
        Synthetic 5-level book with hand-computed expected fill price:
        Asks:
          Level 1: 20 qty @ Rs. 100.0
          Level 2: 30 qty @ Rs. 101.0
          Level 3: 50 qty @ Rs. 102.5
        Order: BUY 60 qty @ MARKET
        Expected Fill:
          - 20 @ 100.0 = 2000.0
          - 30 @ 101.0 = 3030.0
          - 10 @ 102.5 = 1025.0
          Total Cost = 6055.0
          VWAP = 6055.0 / 60 = 100.9166667
        """
        sim = OrderBookFillSimulator(latency_ms=0.0)
        ikey = "NSE_FO|69760"

        depth_quotes = [
            {"bp": 99.5, "bq": 50, "ap": 100.0, "aq": 20},
            {"bp": 99.0, "bq": 50, "ap": 101.0, "aq": 30},
            {"bp": 98.5, "bq": 50, "ap": 102.5, "aq": 50},
            {"bp": 98.0, "bq": 50, "ap": 103.0, "aq": 100},
            {"bp": 97.5, "bq": 50, "ap": 104.0, "aq": 100}
        ]
        sim.update_book(ikey, depth_quotes, ltp=100.0, recv_ts=1727500000.0)

        # Place MARKET BUY 60
        res = asyncio.run(sim.place_order(ikey, "BUY", quantity=60, order_type="MARKET"))
        fill = res.get("fill")

        self.assertIsNotNone(fill)
        self.assertEqual(fill.status, "FILLED")
        self.assertEqual(fill.filled_qty, 60)
        self.assertAlmostEqual(fill.avg_fill_price, 6055.0 / 60, places=5)
        self.assertFalse(fill.impact_penalty_applied)

        # Verify book depth decremented properly
        book = sim.get_or_create_book(ikey)
        self.assertEqual(book.asks[0].quantity, 0)  # Level 1 exhausted
        self.assertEqual(book.asks[1].quantity, 0)  # Level 2 exhausted
        self.assertEqual(book.asks[2].quantity, 40) # Level 3 reduced from 50 to 40

    def test_02_depth_exhaustion_market_impact_penalty(self):
        """
        Order size > total 5-level depth:
        Total Ask Depth = 10 + 10 + 10 + 10 + 10 = 50 qty across levels 100, 101, 102, 103, 104.
        Order: BUY 80 qty @ MARKET (Exceeds depth by 30 qty).
        
        Depth Cost = (10*100) + (10*101) + (10*102) + (10*103) + (10*104) = 5100.0
        Last Level Price = 104.0
        Total Depth = 50.0
        Unfilled Remainder = 30.0
        Overrun Ratio = 30 / 50 = 0.60
        Impact Penalty Rate = 0.01 (1.0%)
        Penalty Price = 104.0 * (1 + 0.01 * 0.60) = 104.0 * 1.006 = 104.624
        Remainder Cost = 30 * 104.624 = 3138.72
        Total Cost = 5100.0 + 3138.72 = 8238.72
        Expected VWAP = 8238.72 / 80 = 102.984
        """
        sim = OrderBookFillSimulator(latency_ms=0.0, market_impact_penalty_pct=0.01)
        ikey = "NSE_FO|69761"

        depth_quotes = [
            {"bp": 99.0, "bq": 20, "ap": 100.0, "aq": 10},
            {"bp": 98.5, "bq": 20, "ap": 101.0, "aq": 10},
            {"bp": 98.0, "bq": 20, "ap": 102.0, "aq": 10},
            {"bp": 97.5, "bq": 20, "ap": 103.0, "aq": 10},
            {"bp": 97.0, "bq": 20, "ap": 104.0, "aq": 10}
        ]
        sim.update_book(ikey, depth_quotes, ltp=100.0, recv_ts=1727500000.0)

        res = asyncio.run(sim.place_order(ikey, "BUY", quantity=80, order_type="MARKET"))
        fill = res.get("fill")

        self.assertIsNotNone(fill)
        self.assertEqual(fill.filled_qty, 80)
        self.assertTrue(fill.impact_penalty_applied)
        self.assertAlmostEqual(fill.avg_fill_price, 8238.72 / 80, places=3)

    def test_03_latency_injection_adverse_selection(self):
        """
        Order placed at T=100.0s with 100ms latency (Arrival at T=100.100s).
        Book at placement: Ask 1 = Rs. 200.0 (50 qty)
        During latency window (at T=100.050s), an adverse tick arrives moving Ask 1 to Rs. 205.0.
        Order arrives at T=100.120s and MUST fill at 205.0, NOT 200.0.
        """
        clock = SimulationClock()
        clock.set_from_recv_ts(100.0)

        sim = OrderBookFillSimulator(clock=clock, latency_ms=100.0)
        ikey = "NSE_FO|69762"

        # 1. Initial book at T=100.0
        depth_t0 = [{"bp": 199.0, "bq": 50, "ap": 200.0, "aq": 50}]
        sim.update_book(ikey, depth_t0, ltp=200.0, recv_ts=100.0)

        # 2. Place order at T=100.0
        res = asyncio.run(sim.place_order(ikey, "BUY", quantity=30, order_type="MARKET"))
        ord_id = res["data"]["order_id"]
        self.assertEqual(len(sim.in_flight_orders), 1)

        # 3. Adverse book shift at T=100.050 (50ms later)
        depth_t1 = [{"bp": 204.0, "bq": 50, "ap": 205.0, "aq": 50}]
        clock.set_from_recv_ts(100.050)
        sim.update_book(ikey, depth_t1, ltp=205.0, recv_ts=100.050)
        self.assertEqual(len(sim.in_flight_orders), 1) # Still in-flight

        # 4. Advance time to T=100.120 (120ms later) -> Order reaches book
        depth_t2 = [{"bp": 204.5, "bq": 50, "ap": 205.5, "aq": 50}]
        clock.set_from_recv_ts(100.120)
        sim.update_book(ikey, depth_t2, ltp=205.5, recv_ts=100.120)

        # Order must be executed against the resting book as of T+100ms (Ask = Rs. 205.0 from T=100.050)
        self.assertEqual(len(sim.in_flight_orders), 0)
        self.assertEqual(len(sim.fill_audit_log), 1)
        fill = sim.fill_audit_log[0]
        self.assertEqual(fill.order_id, ord_id)
        self.assertEqual(fill.avg_fill_price, 205.0) # Executed against last-known book as of T+100ms
        self.assertEqual(fill.latency_ms, 100.0)

    def test_07_live_timer_latency_execution_without_ticks(self):
        """
        In live wall-clock mode (SystemClock), an internal timer must fire at exactly
        T + latency, filling the order against the resting book even if ZERO new ticks arrive.
        """
        async def run_live_test():
            sim = OrderBookFillSimulator(latency_ms=50.0) # 50ms latency
            ikey = "NSE_FO|69763"
            depth = [{"bp": 150.0, "bq": 100, "ap": 151.0, "aq": 100}]
            sim.update_book(ikey, depth, ltp=151.0)

            # Place order
            res = await sim.place_order(ikey, "BUY", quantity=30, order_type="MARKET")
            ord_id = res["data"]["order_id"]
            self.assertEqual(len(sim.in_flight_orders), 1)

            # Wait 80ms (past the 50ms latency) WITHOUT any new ticks arriving
            await asyncio.sleep(0.080)

            # Order must have executed automatically via internal timer
            self.assertEqual(len(sim.in_flight_orders), 0)
            self.assertEqual(len(sim.fill_audit_log), 1)
            fill = sim.fill_audit_log[0]
            self.assertEqual(fill.order_id, ord_id)
            self.assertEqual(fill.avg_fill_price, 151.0)
            self.assertEqual(fill.status, "FILLED")

        asyncio.run(run_live_test())

    def test_08_advance_time_evaluates_fill_without_new_ticks(self):
        """
        In replay mode, advance_time evaluates pending orders at exactly T+latency
        even when no market ticks arrive during a feed silence gap.
        """
        clock = SimulationClock()
        clock.set_from_recv_ts(100.0)
        sim = OrderBookFillSimulator(clock=clock, latency_ms=100.0)
        ikey = "NSE_FO|69764"

        # Book at T=100.0
        depth = [{"bp": 300.0, "bq": 60, "ap": 301.0, "aq": 60}]
        sim.update_book(ikey, depth, ltp=301.0, recv_ts=100.0)

        # Place order at T=100.0 (Due at T=100.100)
        res = asyncio.run(sim.place_order(ikey, "BUY", quantity=30, order_type="MARKET"))
        self.assertEqual(len(sim.in_flight_orders), 1)

        # Feed silence gap: no ticks arrive. Simulator time advances to T=100.100
        fills = sim.advance_time(100.100)

        self.assertEqual(len(fills), 1)
        self.assertEqual(len(sim.in_flight_orders), 0)
        self.assertEqual(fills[0].avg_fill_price, 301.0)
        self.assertEqual(fills[0].filled_qty, 30)

    def test_04_itemized_statutory_and_brokerage_fees(self):
        """
        Verify exact mathematical statutory and broker charges for NSE Options:
        Buy: Qty=60, Price=Rs. 250.0 -> Turnover = Rs. 15,000.0
          Brokerage: Rs. 20.0
          STT: 0.0 (Buy side 0)
          Exchange Txn (September 2026, 0.03553%): 15,000 * 0.0003553 = 5.3295
          SEBI (0.0001%): 15,000 * 0.000001 = 0.015
          Stamp Duty (0.003%): 15,000 * 0.00003 = 0.45
          GST (18% on Brokerage+Exchange+SEBI): 0.18 * 25.3445 = 4.56201
          Total Fees: 20 + 0 + 5.3295 + 0.015 + 0.45 + 4.56201 = 30.35651
        """
        fees_buy = IndianDerivativesFeeEngine.calculate_fees("BUY", price=250.0, quantity=60, instrument_type="OPT", trade_date=datetime(2026, 9, 28).date())
        self.assertEqual(fees_buy.brokerage, 20.0)
        self.assertEqual(fees_buy.stt, 0.0)
        self.assertAlmostEqual(fees_buy.exchange_txn_charge, 5.3295, places=4)
        self.assertAlmostEqual(fees_buy.sebi_turnover, 0.015, places=4)
        self.assertAlmostEqual(fees_buy.stamp_duty, 0.45, places=4)
        self.assertAlmostEqual(fees_buy.gst, 4.56201, places=4)
        self.assertAlmostEqual(fees_buy.total_fees, 30.35651, places=4)

        # Sell: Qty=60, Price=Rs. 250.0 -> Turnover = Rs. 15,000.0
        # STT on sell side = 15,000 * 0.0015 = 22.5
        # Stamp Duty on sell side = 0.0
        fees_sell = IndianDerivativesFeeEngine.calculate_fees("SELL", price=250.0, quantity=60, instrument_type="OPT", trade_date=datetime(2026, 9, 28).date())
        self.assertEqual(fees_sell.brokerage, 20.0)
        self.assertEqual(fees_sell.stt, 22.5)
        self.assertEqual(fees_sell.stamp_duty, 0.0)
        self.assertAlmostEqual(fees_sell.total_fees, 30.35651 - 0.45 + 22.5, places=4)

    def test_05_limit_order_queue_position_and_cross_through(self):
        """
        Passive BUY Limit @ 100.0 with queue ahead = 50.
        When Ask drops to 99.5 (cross-through), order must fill immediately at 100.0.
        """
        sim = OrderBookFillSimulator(latency_ms=0.0)
        ikey = "NSE_FO|69763"

        depth_quotes = [{"bp": 100.0, "bq": 50, "ap": 100.5, "aq": 50}]
        sim.update_book(ikey, depth_quotes, ltp=100.25, recv_ts=1000.0)

        # Place passive BUY Limit @ 100.0
        res = asyncio.run(sim.place_order(ikey, "BUY", quantity=30, order_type="LIMIT", price=100.0))
        ord_id = res["data"]["order_id"]
        self.assertIn(ord_id, sim.passive_orders)
        self.assertEqual(sim.passive_orders[ord_id].queue_ahead, 50)

        # Price crosses through limit: Asks drop to 99.5
        depth_drop = [{"bp": 99.0, "bq": 50, "ap": 99.5, "aq": 50}]
        sim.update_book(ikey, depth_drop, ltp=99.5, recv_ts=1001.0)

        # Order must be filled
        self.assertNotIn(ord_id, sim.passive_orders)
        self.assertEqual(len(sim.fill_audit_log), 1)
        self.assertEqual(sim.fill_audit_log[0].avg_fill_price, 100.0)

    def test_06_crossed_book_edge_case(self):
        """
        Crossed book (Bid >= Ask) edge case is handled cleanly.
        """
        sim = OrderBookFillSimulator(latency_ms=0.0)
        ikey = "NSE_FO|69764"

        # Crossed quotes: Bid 102 > Ask 101
        crossed_quotes = [
            {"bp": 102.0, "bq": 30, "ap": 101.0, "aq": 30}
        ]
        sim.update_book(ikey, crossed_quotes, ltp=101.5, recv_ts=2000.0)

        res = asyncio.run(sim.place_order(ikey, "BUY", quantity=30, order_type="MARKET"))
        fill = res.get("fill")
        self.assertIsNotNone(fill)
        self.assertEqual(fill.avg_fill_price, 101.0)

    def test_09_feed_silence_gap_fill_at_exact_t_plus_latency(self):
        """
        Synthetically replays a massive 31.5s feed silence gap with an order in-flight:
        1. At T=100.0s: Order placed with 100ms latency (Due at T=100.100s).
           Book before gap: Ask 1 = Rs. 200.0 (50 qty), Bid 1 = Rs. 199.0.
        2. Feed silence: NO ticks arrive for 31.5 seconds.
        3. Next tick arrives at T=131.500s (31.5s later) with a radically shifted book:
           Ask 1 = Rs. 225.0, Bid 1 = Rs. 224.0.
        4. Simulator MUST evaluate the order at exactly T+100ms (T=100.100s) against the
           pre-gap resting book (Rs. 200.0), NOT against the post-gap book (Rs. 225.0).
        5. Verify fill price is Rs. 200.0, filled_at is T=100.100s, and latency is exactly 100ms.
        """
        clock = SimulationClock()
        clock.set_from_recv_ts(100.0)
        sim = OrderBookFillSimulator(clock=clock, latency_ms=100.0)
        ikey = "NSE_FO|69765"

        # 1. Resting book before the gap at T=100.0s
        depth_before_gap = [{"bp": 199.0, "bq": 50, "ap": 200.0, "aq": 50}]
        sim.update_book(ikey, depth_before_gap, ltp=200.0, recv_ts=100.0)

        # 2. Place order at T=100.0s
        res = asyncio.run(sim.place_order(ikey, "BUY", quantity=30, order_type="MARKET"))
        ord_id = res["data"]["order_id"]
        self.assertEqual(len(sim.in_flight_orders), 1)

        # 3. 31.5s feed silence gap expires. The first tick after gap arrives at T=131.500s
        depth_after_gap = [{"bp": 224.0, "bq": 50, "ap": 225.0, "aq": 50}]
        clock.set_from_recv_ts(131.5)
        sim.update_book(ikey, depth_after_gap, ltp=225.0, recv_ts=131.5)

        # 4. Verify order executed against the pre-gap resting book at T=100.100s
        self.assertEqual(len(sim.in_flight_orders), 0)
        self.assertEqual(len(sim.fill_audit_log), 1)
        fill = sim.fill_audit_log[0]
        self.assertEqual(fill.order_id, ord_id)
        self.assertEqual(fill.avg_fill_price, 200.0) # Pre-gap price, NOT 225.0!
        self.assertEqual(fill.latency_ms, 100.0)
        self.assertEqual(fill.status, "FILLED")
        self.assertEqual(fill.filled_qty, 30)

        # Verify book after order execution has been updated with post-gap quotes
        book = sim.get_or_create_book(ikey)
        self.assertEqual(book.asks[0].price, 225.0)


if __name__ == "__main__":
    unittest.main()

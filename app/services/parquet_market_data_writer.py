import os
import json
import time
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Tuple
import pyarrow as pa
import pyarrow.parquet as pq

from app.utils.logger import CustomLogger
from app.utils.timezone import to_ist

# Standardized PyArrow Schema for Ultra-Fast Vectorized Analytics & Replay
TICK_SCHEMA = pa.schema([
    ("seq_id", pa.int64()),
    ("recv_ts", pa.int64()),            # UTC nanoseconds
    ("recv_iso", pa.string()),          # IST ISO string representation
    ("session_date", pa.string()),      # Partition key: YYYY-MM-DD
    ("instrument_key", pa.string()),    # e.g. NSE_INDEX|Nifty Bank, NSE_FO|59095
    ("symbol", pa.string()),            # e.g. Nifty Bank, 59095
    ("segment", pa.string()),           # NSE_INDEX, NSE_FO, NSE_EQ
    ("ltp", pa.float64()),              # Last Traded Price
    ("ltt", pa.int64()),                # Last Trade Time (epoch ms)
    ("ltq", pa.int64()),                # Last Trade Quantity
    ("volume", pa.int64()),             # Total Volume
    ("oi", pa.int64()),                 # Open Interest
    ("close", pa.float64()),            # Prev Close / Close
    ("open", pa.float64()),             # Day Open (if available)
    ("high", pa.float64()),             # Day High
    ("low", pa.float64()),              # Day Low
    ("best_bid_price", pa.float64()),   # Best Bid (L2 Level 1)
    ("best_bid_qty", pa.int64()),       # Best Bid Quantity
    ("best_ask_price", pa.float64()),   # Best Ask (L2 Level 1)
    ("best_ask_qty", pa.int64()),       # Best Ask Quantity
    ("total_buy_qty", pa.int64()),      # Total Market Depth Buy Qty
    ("total_sell_qty", pa.int64()),     # Total Market Depth Sell Qty
    ("depth_json", pa.string()),        # Full 5-Level Depth JSON String
    ("raw_payload_json", pa.string())   # 100% Lossless Raw Payload snapshot for parity replay
])

class ParquetMarketDataWriter:
    """
    High-Performance Columnar Parquet Market Data Writer.
    Extracts normalized tick records from raw feeds, accumulates memory columnar buffers,
    and writes compressed RowGroups using PyArrow ParquetWriter.
    """
    def __init__(
        self,
        base_dir: str = "data/market_data/parquet",
        session_date: Optional[str] = None,
        compression: str = "snappy",
        chunk_size: int = 50000
    ):
        self.base_dir = base_dir
        self.session_date = session_date or datetime.now().strftime("%Y-%m-%d")
        self.compression = compression
        self.chunk_size = chunk_size
        self.logger = CustomLogger("PARQUET_WRITER")
        
        self.date_dir = os.path.join(self.base_dir, f"date={self.session_date}")
        os.makedirs(self.date_dir, exist_ok=True)
        
        self.current_chunk_idx = 0
        self.current_file_path = os.path.join(self.date_dir, f"part_{self.current_chunk_idx:04d}.parquet")
        self._writer: Optional[pq.ParquetWriter] = None
        self._records_in_current_file = 0
        self.total_records_written = 0

    def _get_or_create_writer(self) -> pq.ParquetWriter:
        """Create or return existing PyArrow ParquetWriter instance."""
        if self._writer is None:
            self._writer = pq.ParquetWriter(
                self.current_file_path,
                TICK_SCHEMA,
                compression=self.compression,
                use_dictionary=["instrument_key", "segment", "symbol"],
                write_statistics=True
            )
        return self._writer

    @staticmethod
    def extract_normalized_ticks(record: Dict[str, Any], session_date: str) -> List[Dict[str, Any]]:
        """
        Ultra-fast parser extracting normalized tabular tick rows from a single recorded market event.
        Handles both individual instrument updates and composite multi-symbol feed payloads.
        """
        seq_id = record.get("seq_id", 0)
        recv_ts = record.get("recv_ts", 0)
        recv_iso = record.get("recv_iso", "")
        raw_payload = record.get("raw_payload", {})
        
        # If payload is market_info or non-feed meta event
        if not raw_payload or not isinstance(raw_payload, dict):
            return []

        feeds = raw_payload.get("feeds", {})
        if not feeds:
            # Special non-feed event (e.g. market status)
            event_type = raw_payload.get("type", "meta")
            return [{
                "seq_id": seq_id,
                "recv_ts": recv_ts,
                "recv_iso": recv_iso,
                "session_date": session_date,
                "instrument_key": f"META|{event_type}",
                "symbol": event_type,
                "segment": "META",
                "ltp": 0.0,
                "ltt": 0,
                "ltq": 0,
                "volume": 0,
                "oi": 0,
                "close": 0.0,
                "open": 0.0,
                "high": 0.0,
                "low": 0.0,
                "best_bid_price": 0.0,
                "best_bid_qty": 0,
                "best_ask_price": 0.0,
                "best_ask_qty": 0,
                "total_buy_qty": 0,
                "total_sell_qty": 0,
                "depth_json": "{}",
                "raw_payload_json": json.dumps(raw_payload)
            }]

        extracted_rows = []
        raw_json_cache = json.dumps(raw_payload)

        for raw_key, feed in feeds.items():
            instrument_key = raw_key.replace(":", "|")
            parts = instrument_key.split("|")
            segment = parts[0] if len(parts) > 0 else "UNKNOWN"
            symbol = parts[1] if len(parts) > 1 else instrument_key

            ltp = 0.0
            ltt = 0
            ltq = 0
            close = 0.0
            day_open = 0.0
            day_high = 0.0
            day_low = 0.0
            volume = 0
            oi = 0
            best_bid_p = 0.0
            best_bid_q = 0
            best_ask_p = 0.0
            best_ask_q = 0
            total_buy_q = 0
            total_sell_q = 0
            depth_data = []

            # 1. Top-Level LTPC
            if "ltpc" in feed:
                ltpc = feed["ltpc"]
                ltp = float(ltpc.get("ltp") or ltpc.get("cp") or 0.0)
                ltt = int(ltpc.get("ltt") or 0)
                ltq = int(ltpc.get("ltq") or 0)
                close = float(ltpc.get("cp") or 0.0)

            # 2. FullFeed (ff or fullFeed)
            ff = feed.get("ff", feed.get("fullFeed", {}))
            inner = ff.get("indexFF", ff.get("marketFF", {}))
            if inner:
                inner_ltpc = inner.get("ltpc", {})
                if inner_ltpc:
                    if not ltp:
                        ltp = float(inner_ltpc.get("ltp") or inner_ltpc.get("cp") or 0.0)
                    if not ltt:
                        ltt = int(inner_ltpc.get("ltt") or 0)
                    if not ltq:
                        ltq = int(inner_ltpc.get("ltq") or 0)
                    if not close:
                        close = float(inner_ltpc.get("cp") or 0.0)

                # OHLC
                market_ohlc = inner.get("marketOHLC", {}).get("ohlc", [])
                for ohlc in market_ohlc:
                    if ohlc.get("interval") == "1d":
                        day_open = float(ohlc.get("open") or 0.0)
                        day_high = float(ohlc.get("high") or 0.0)
                        day_low = float(ohlc.get("low") or 0.0)
                        if not close:
                            close = float(ohlc.get("close") or 0.0)
                        vol = int(float(ohlc.get("volume") or 0))
                        if vol > 0:
                            volume = vol

                # Market Level Depth
                market_level = inner.get("marketLevel", {})
                quotes = market_level.get("bidAskQuote", [])
                if quotes:
                    depth_data = quotes
                    first_q = quotes[0] if quotes else {}
                    best_bid_p = float(first_q.get("bp") or first_q.get("bidP") or first_q.get("bidPrice") or 0.0)
                    best_bid_q = int(first_q.get("bq") or first_q.get("bidQ") or first_q.get("bidQuantity") or 0)
                    best_ask_p = float(first_q.get("ap") or first_q.get("askP") or first_q.get("askPrice") or 0.0)
                    best_ask_q = int(first_q.get("aq") or first_q.get("askQ") or first_q.get("askQuantity") or 0)

                # Extended details
                efeed = inner.get("eFeedDetails", {})
                if efeed:
                    oi_val = int(float(efeed.get("oi") or 0))
                    if oi_val > 0:
                        oi = oi_val
                    vol_val = int(float(efeed.get("volume") or 0))
                    if vol_val > 0:
                        volume = vol_val
                    total_buy_q = int(float(efeed.get("totalBuyQty") or 0))
                    total_sell_q = int(float(efeed.get("totalSellQty") or 0))

            # 3. Option Chain (oc or optionChain)
            oc = feed.get("oc", feed.get("optionChain", {}))
            if oc:
                oc_ltpc = oc.get("ltpc", {})
                if oc_ltpc:
                    if not ltp:
                        ltp = float(oc_ltpc.get("ltp") or oc_ltpc.get("cp") or 0.0)
                    if not ltt:
                        ltt = int(oc_ltpc.get("ltt") or 0)
                    if not close:
                        close = float(oc_ltpc.get("cp") or 0.0)

                oc_quote = oc.get("bidAskQuote")
                if oc_quote and not depth_data:
                    depth_data = [oc_quote] if isinstance(oc_quote, dict) else oc_quote
                    if depth_data:
                        first_q = depth_data[0]
                        best_bid_p = float(first_q.get("bp") or first_q.get("bidP") or 0.0)
                        best_bid_q = int(first_q.get("bq") or first_q.get("bidQ") or 0)
                        best_ask_p = float(first_q.get("ap") or first_q.get("askP") or 0.0)
                        best_ask_q = int(first_q.get("aq") or first_q.get("askQ") or 0)

            extracted_rows.append({
                "seq_id": seq_id,
                "recv_ts": recv_ts,
                "recv_iso": recv_iso,
                "session_date": session_date,
                "instrument_key": instrument_key,
                "symbol": symbol,
                "segment": segment,
                "ltp": ltp,
                "ltt": ltt,
                "ltq": ltq,
                "volume": volume,
                "oi": oi,
                "close": close,
                "open": day_open,
                "high": day_high,
                "low": day_low,
                "best_bid_price": best_bid_p,
                "best_bid_qty": best_bid_q,
                "best_ask_price": best_ask_p,
                "best_ask_qty": best_ask_q,
                "total_buy_qty": total_buy_q,
                "total_sell_qty": total_sell_q,
                "depth_json": json.dumps(depth_data) if depth_data else "[]",
                "raw_payload_json": raw_json_cache
            })

        return extracted_rows

    def write_batch(self, raw_records: List[Dict[str, Any]]) -> int:
        """
        Write a batch of raw records to Parquet.
        Returns count of extracted tabular rows written.
        """
        if not raw_records:
            return 0

        rows = []
        for r in raw_records:
            rows.extend(self.extract_normalized_ticks(r, self.session_date))

        if not rows:
            return 0

        # Build Arrow Table from columnar dictionary (zero copy arrays)
        columns = {
            "seq_id": [r["seq_id"] for r in rows],
            "recv_ts": [r["recv_ts"] for r in rows],
            "recv_iso": [r["recv_iso"] for r in rows],
            "session_date": [r["session_date"] for r in rows],
            "instrument_key": [r["instrument_key"] for r in rows],
            "symbol": [r["symbol"] for r in rows],
            "segment": [r["segment"] for r in rows],
            "ltp": [r["ltp"] for r in rows],
            "ltt": [r["ltt"] for r in rows],
            "ltq": [r["ltq"] for r in rows],
            "volume": [r["volume"] for r in rows],
            "oi": [r["oi"] for r in rows],
            "close": [r["close"] for r in rows],
            "open": [r["open"] for r in rows],
            "high": [r["high"] for r in rows],
            "low": [r["low"] for r in rows],
            "best_bid_price": [r["best_bid_price"] for r in rows],
            "best_bid_qty": [r["best_bid_qty"] for r in rows],
            "best_ask_price": [r["best_ask_price"] for r in rows],
            "best_ask_qty": [r["best_ask_qty"] for r in rows],
            "total_buy_qty": [r["total_buy_qty"] for r in rows],
            "total_sell_qty": [r["total_sell_qty"] for r in rows],
            "depth_json": [r["depth_json"] for r in rows],
            "raw_payload_json": [r["raw_payload_json"] for r in rows]
        }

        table = pa.Table.from_pydict(columns, schema=TICK_SCHEMA)

        # Check if chunk rotation is required
        if self._records_in_current_file >= self.chunk_size:
            self._rotate_chunk()

        writer = self._get_or_create_writer()
        writer.write_table(table)

        count = len(rows)
        self._records_in_current_file += count
        self.total_records_written += count
        return count

    def _rotate_chunk(self) -> None:
        """Close current Parquet writer and start a new partition chunk."""
        if self._writer is not None:
            self._writer.close()
            self._writer = None

        self.current_chunk_idx += 1
        self.current_file_path = os.path.join(self.date_dir, f"part_{self.current_chunk_idx:04d}.parquet")
        self._records_in_current_file = 0
        self.logger.debug(f"Rotated to new Parquet chunk: {self.current_file_path}")

    def close(self) -> None:
        """Close writer and finalize file handles."""
        if self._writer is not None:
            self._writer.close()
            self._writer = None
            self.logger.info(f"Closed Parquet writer. Total rows written: {self.total_records_written}")

    def get_all_parquet_files(self) -> List[str]:
        """Return list of all parquet chunk paths for this session."""
        if not os.path.exists(self.date_dir):
            return []
        files = [
            os.path.join(self.date_dir, f)
            for f in sorted(os.listdir(self.date_dir))
            if f.endswith(".parquet")
        ]
        return files

import os
import glob
import json
import gzip
import duckdb
import pandas as pd
import pyarrow as pa
from datetime import datetime
from typing import Dict, Any, List, Optional, Union

from app.utils.logger import CustomLogger
from app.services.parquet_market_data_writer import ParquetMarketDataWriter, TICK_SCHEMA

class DuckDBMarketDataService:
    """
    In-Process Vectorized Analytical Engine for Market Data.
    Executes sub-millisecond SQL queries, dynamic candle resampling, VWAP computation,
    and microstructure analytics directly over columnar Parquet datasets.
    """
    def __init__(
        self,
        parquet_root: str = "data/market_data/parquet",
        duckdb_path: str = ":memory:"
    ):
        self.parquet_root = parquet_root
        self.duckdb_path = duckdb_path
        self.logger = CustomLogger("DUCKDB_SERVICE")
        
        # Initialize DuckDB connection
        self.conn = duckdb.connect(database=self.duckdb_path)
        self._init_duckdb_settings()

    def _init_duckdb_settings(self) -> None:
        """Configure DuckDB parallelism and memory pragmas."""
        try:
            self.conn.execute("PRAGMA threads=4;")
            self.conn.execute("PRAGMA preserve_insertion_order=false;")
        except Exception as e:
            self.logger.warning(f"Failed to set DuckDB pragmas: {e}")

    def _get_parquet_pattern(self, date: Optional[str] = None) -> str:
        """Resolve Parquet file glob pattern for a date or all partitions."""
        if date:
            target_dir = os.path.join(self.parquet_root, f"date={date}")
            return os.path.join(target_dir, "*.parquet").replace("\\", "/")
        return os.path.join(self.parquet_root, "*", "*.parquet").replace("\\", "/")

    def register_views(self) -> None:
        """Register or refresh the global 'market_ticks' view over all Parquet files."""
        pattern = self._get_parquet_pattern()
        # Test if any parquet files exist
        matches = glob.glob(os.path.join(self.parquet_root, "**", "*.parquet"), recursive=True)
        if matches:
            sql = f"""
            CREATE OR REPLACE VIEW market_ticks AS 
            SELECT * FROM read_parquet('{pattern}', union_by_name=true);
            """
            self.conn.execute(sql)
            self.logger.info(f"Registered view 'market_ticks' spanning {len(matches)} parquet files.")

    def query(self, sql: str, params: Optional[Union[List, Dict]] = None) -> pd.DataFrame:
        """Execute arbitrary SQL query and return a Pandas DataFrame."""
        try:
            if params:
                return self.conn.execute(sql, params).df()
            return self.conn.execute(sql).df()
        except Exception as e:
            self.logger.error(f"DuckDB query failed: {sql} | Error: {e}")
            raise

    def query_arrow(self, sql: str, params: Optional[Union[List, Dict]] = None) -> pa.Table:
        """Execute SQL query and return zero-copy PyArrow Table."""
        try:
            if params:
                return self.conn.execute(sql, params).arrow()
            return self.conn.execute(sql).arrow()
        except Exception as e:
            self.logger.error(f"DuckDB arrow query failed: {sql} | Error: {e}")
            raise

    def get_available_sessions(self) -> List[Dict[str, Any]]:
        """
        List all available recorded market data sessions (both Parquet and legacy JSONL).
        """
        sessions = {}
        
        # 1. Parquet Partitions
        if os.path.exists(self.parquet_root):
            for entry in os.listdir(self.parquet_root):
                if entry.startswith("date="):
                    date_val = entry.replace("date=", "")
                    date_dir = os.path.join(self.parquet_root, entry)
                    p_files = [f for f in os.listdir(date_dir) if f.endswith(".parquet")]
                    total_bytes = sum(os.path.getsize(os.path.join(date_dir, f)) for f in p_files)
                    sessions[date_val] = {
                        "date": date_val,
                        "has_parquet": True,
                        "parquet_files": len(p_files),
                        "parquet_size_bytes": total_bytes,
                        "has_jsonl": False,
                        "jsonl_size_bytes": 0
                    }

        # 2. Legacy Market Data Root
        raw_root = os.path.dirname(self.parquet_root) # e.g. data/market_data
        if os.path.exists(raw_root):
            for entry in os.listdir(raw_root):
                date_path = os.path.join(raw_root, entry)
                if os.path.isdir(date_path) and entry != "parquet" and entry != "duckdb":
                    stream_file = os.path.join(date_path, "session_stream.jsonl.gz")
                    if os.path.exists(stream_file):
                        if entry not in sessions:
                            sessions[entry] = {
                                "date": entry,
                                "has_parquet": False,
                                "parquet_files": 0,
                                "parquet_size_bytes": 0,
                                "has_jsonl": True,
                                "jsonl_size_bytes": os.path.getsize(stream_file)
                            }
                        else:
                            sessions[entry]["has_jsonl"] = True
                            sessions[entry]["jsonl_size_bytes"] = os.path.getsize(stream_file)

        return sorted(list(sessions.values()), key=lambda x: x["date"], reverse=True)

    def get_session_summary(self, date: str) -> Dict[str, Any]:
        """
        Compute high-level statistical summary for a session via DuckDB.
        """
        pattern = self._get_parquet_pattern(date)
        sql = f"""
        SELECT 
            session_date,
            COUNT(*) as total_ticks,
            COUNT(DISTINCT instrument_key) as unique_instruments,
            MIN(recv_iso) as start_time_iso,
            MAX(recv_iso) as end_time_iso,
            MIN(recv_ts) as min_recv_ts,
            MAX(recv_ts) as max_recv_ts
        FROM read_parquet('{pattern}', union_by_name=true)
        GROUP BY session_date
        """
        df = self.query(sql)
        if df.empty:
            return {"date": date, "total_ticks": 0, "status": "NO_DATA"}
        row = df.iloc[0].to_dict()
        row["status"] = "AVAILABLE"
        return row

    def get_ticks(
        self,
        date: str,
        instrument_key: Optional[str] = None,
        start_time_iso: Optional[str] = None,
        end_time_iso: Optional[str] = None,
        limit: Optional[int] = None
    ) -> pd.DataFrame:
        """
        Query raw ticks for a given date and optional filters.
        """
        pattern = self._get_parquet_pattern(date)
        where_clauses = ["ltp > 0"]
        
        if instrument_key:
            where_clauses.append(f"instrument_key = '{instrument_key}'")
        if start_time_iso:
            where_clauses.append(f"recv_iso >= '{start_time_iso}'")
        if end_time_iso:
            where_clauses.append(f"recv_iso <= '{end_time_iso}'")
            
        where_sql = " AND ".join(where_clauses)
        limit_sql = f"LIMIT {limit}" if limit else ""
        
        sql = f"""
        SELECT 
            seq_id, recv_ts, recv_iso, instrument_key, symbol, segment,
            ltp, ltt, ltq, volume, oi, close, open, high, low,
            best_bid_price, best_bid_qty, best_ask_price, best_ask_qty,
            total_buy_qty, total_sell_qty
        FROM read_parquet('{pattern}', union_by_name=true)
        WHERE {where_sql}
        ORDER BY recv_ts ASC
        {limit_sql};
        """
        return self.query(sql)

    def get_resampled_candles(
        self,
        date: str,
        instrument_key: str,
        interval: str = "1m",
        start_time_iso: Optional[str] = None,
        end_time_iso: Optional[str] = None
    ) -> pd.DataFrame:
        """
        Ultra-Fast On-The-Fly Dynamic Candle Generator.
        Resamples raw tick stream into exact OHLCV candles (1s, 5s, 15s, 1m, 3m, 5m, 15m, 1h)
        in microseconds using DuckDB time_bucket and arg_min/arg_max aggregations.
        """
        pattern = self._get_parquet_pattern(date)
        
        # Map human interval to DuckDB Interval
        interval_map = {
            "1s": "INTERVAL 1 SECOND",
            "5s": "INTERVAL 5 SECOND",
            "15s": "INTERVAL 15 SECOND",
            "30s": "INTERVAL 30 SECOND",
            "1m": "INTERVAL 1 MINUTE",
            "3m": "INTERVAL 3 MINUTE",
            "5m": "INTERVAL 5 MINUTE",
            "15m": "INTERVAL 15 MINUTE",
            "30m": "INTERVAL 30 MINUTE",
            "1h": "INTERVAL 1 HOUR",
            "1d": "INTERVAL 1 DAY"
        }
        duck_interval = interval_map.get(interval.lower(), "INTERVAL 1 MINUTE")
        
        where_clauses = [
            f"instrument_key = '{instrument_key}'",
            "ltp > 0"
        ]
        if start_time_iso:
            where_clauses.append(f"recv_iso >= '{start_time_iso}'")
        if end_time_iso:
            where_clauses.append(f"recv_iso <= '{end_time_iso}'")
            
        where_sql = " AND ".join(where_clauses)
        
        sql = f"""
        WITH parsed_ticks AS (
            SELECT 
                to_timestamp(recv_ts / 1000000000) as tick_time,
                recv_ts,
                ltp,
                ltq,
                volume,
                oi
            FROM read_parquet('{pattern}', union_by_name=true)
            WHERE {where_sql}
        )
        SELECT 
            time_bucket({duck_interval}, tick_time) as timestamp,
            arg_min(ltp, recv_ts) as open,
            MAX(ltp) as high,
            MIN(ltp) as low,
            arg_max(ltp, recv_ts) as close,
            COALESCE(MAX(volume) - MIN(volume), SUM(ltq), 0) as volume,
            arg_max(oi, recv_ts) as oi,
            COUNT(*) as tick_count
        FROM parsed_ticks
        GROUP BY 1
        ORDER BY timestamp ASC;
        """
        return self.query(sql)

    def get_vwap_series(
        self,
        date: str,
        instrument_key: str,
        interval: str = "1m"
    ) -> pd.DataFrame:
        """
        Compute Cumulative VWAP (Volume Weighted Average Price) series directly via DuckDB.
        """
        candles_df = self.get_resampled_candles(date, instrument_key, interval=interval)
        if candles_df.empty:
            return pd.DataFrame()
            
        candles_df["typical_price"] = (candles_df["high"] + candles_df["low"] + candles_df["close"]) / 3.0
        candles_df["vol_price"] = candles_df["typical_price"] * candles_df["volume"]
        candles_df["cum_vol_price"] = candles_df["vol_price"].cumsum()
        candles_df["cum_vol"] = candles_df["volume"].cumsum()
        candles_df["vwap"] = candles_df["cum_vol_price"] / candles_df["cum_vol"].replace(0, float("nan"))
        return candles_df

    def get_option_oi_surface(
        self,
        date: str,
        strike_pattern: str = "NSE_FO|%"
    ) -> pd.DataFrame:
        """
        Query Option Chain Open Interest (OI) & Volume dynamics over the entire trading session.
        """
        pattern = self._get_parquet_pattern(date)
        sql = f"""
        SELECT 
            instrument_key,
            symbol,
            MIN(ltp) as min_ltp,
            MAX(ltp) as max_ltp,
            arg_min(ltp, recv_ts) as open_ltp,
            arg_max(ltp, recv_ts) as last_ltp,
            arg_max(oi, recv_ts) as last_oi,
            MAX(oi) as peak_oi,
            MAX(volume) as total_volume,
            COUNT(*) as tick_count
        FROM read_parquet('{pattern}', union_by_name=true)
        WHERE instrument_key LIKE '{strike_pattern}' AND ltp > 0
        GROUP BY instrument_key, symbol
        ORDER BY total_volume DESC;
        """
        return self.query(sql)

    def convert_jsonl_to_parquet(
        self,
        jsonl_gz_path: str,
        session_date: Optional[str] = None,
        output_parquet_dir: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        High-Performance Migration Utility:
        Converts legacy .jsonl.gz recording to strongly typed, compressed Parquet dataset.
        """
        if not os.path.exists(jsonl_gz_path):
            raise FileNotFoundError(f"Source JSONL file not found: {jsonl_gz_path}")

        if not session_date:
            # Try to infer date from folder hierarchy
            parent_dir = os.path.basename(os.path.dirname(jsonl_gz_path))
            if len(parent_dir) == 10 and parent_dir.count("-") == 2:
                session_date = parent_dir
            else:
                session_date = datetime.now().strftime("%Y-%m-%d")

        target_base = output_parquet_dir or self.parquet_root
        writer = ParquetMarketDataWriter(
            base_dir=target_base,
            session_date=session_date,
            compression="snappy",
            chunk_size=50000
        )

        self.logger.mandatory(f"Starting conversion: {jsonl_gz_path} -> {writer.date_dir}")
        batch = []
        raw_events_count = 0
        batch_size = 2000

        try:
            with gzip.open(jsonl_gz_path, "rt", encoding="utf-8") as f:
                try:
                    for line in f:
                        if not line.strip():
                            continue
                        try:
                            record = json.loads(line)
                            batch.append(record)
                            raw_events_count += 1
                            
                            if len(batch) >= batch_size:
                                writer.write_batch(batch)
                                batch.clear()
                        except Exception:
                            continue
                except EOFError:
                    self.logger.info("Reached EOF (end of valid stream data).")

            if batch:
                writer.write_batch(batch)
                batch.clear()

        finally:
            writer.close()

        summary = {
            "session_date": session_date,
            "source_file": jsonl_gz_path,
            "raw_events_count": raw_events_count,
            "parquet_rows_written": writer.total_records_written,
            "parquet_files": writer.get_all_parquet_files(),
            "status": "SUCCESS"
        }
        self.logger.mandatory(
            f"✅ Conversion Complete for {session_date}: {raw_events_count:,} events -> {writer.total_records_written:,} tabular rows across {len(summary['parquet_files'])} parquet chunks."
        )
        return summary

# Global singleton instance
duckdb_service = DuckDBMarketDataService()

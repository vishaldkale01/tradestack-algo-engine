"""Append-only live session manifest for replay fidelity and auditability."""

from __future__ import annotations

import hashlib
import json
import queue
import re
import threading
import uuid
from datetime import date, datetime, time, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional

from app.utils.timezone import to_ist


def _safe_value(value: Any, key: str = "") -> Any:
    lowered = key.lower()
    if any(secret in lowered for secret in ("access_token", "api_key", "secret", "password", "authorization")):
        return "<redacted>"
    if isinstance(value, dict):
        return {str(k): _safe_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_value(item) for item in value]
    if isinstance(value, (datetime, date, time)):
        if isinstance(value, datetime):
            return to_ist(value).isoformat()
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _timestamp(value: datetime) -> str:
    return to_ist(value).isoformat() if value else None


class SessionManifestRecorder:
    """Writes session/config/chain/decision events on a background writer thread."""

    def __init__(self, output_root: str, session_date: str, user_id: str,
                 diagnostic_interval_seconds: float = 60.0):
        self.session_date = session_date
        self.user_id = user_id
        self.session_id = uuid.uuid4().hex
        safe_user = re.sub(r"[^A-Za-z0-9_-]", "_", user_id)[:32] or "trader"
        self.path = Path(output_root) / session_date / f"session_manifest_{safe_user}_{self.session_id}.jsonl"
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        self._error: Optional[BaseException] = None
        self._config_snapshot_id: Optional[str] = None
        self._config_digest: Optional[str] = None
        self._last_chain_snapshot: Optional[Dict[str, Any]] = None
        self._diagnostic_interval_seconds = max(0.0, float(diagnostic_interval_seconds))
        self._last_diagnostic_at: Dict[str, datetime] = {}

    def start(self, started_at: datetime, target_symbol: str, effective_config: dict) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents one live session from replacing another.
        with self.path.open("x", encoding="utf-8"):
            pass
        self._thread = threading.Thread(
            target=self._writer_loop,
            name=f"session-manifest-{self.session_id[:8]}",
            daemon=True,
        )
        self._thread.start()
        with self._lock:
            self._enqueue_locked({
                "event": "session_start",
                "timestamp": _timestamp(started_at),
                "schema_version": 1,
                "session_id": self.session_id,
                "user_id": self.user_id,
                "session_date": self.session_date,
                "target_symbol": target_symbol,
                "manifest_path": str(self.path),
            })
            self._record_config_locked(started_at, effective_config, initial=True)
        return str(self.path)

    def _writer_loop(self) -> None:
        try:
            with self.path.open("a", encoding="utf-8", buffering=1) as stream:
                while True:
                    item = self._queue.get()
                    if item is None:
                        break
                    stream.write(json.dumps(item, separators=(",", ":"), ensure_ascii=False) + "\n")
                    stream.flush()
        except BaseException as exc:  # keep live trading independent from diagnostic I/O
            self._error = exc

    def _enqueue_locked(self, record: dict) -> bool:
        if self._closed or self._error is not None or self._thread is None:
            return False
        self._queue.put_nowait({"session_id": self.session_id, **record})
        return True

    def _record_config_locked(self, timestamp: datetime, effective_config: dict, initial: bool = False) -> Optional[str]:
        safe_config = _safe_value(effective_config)
        canonical = json.dumps(safe_config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if digest == self._config_digest:
            return self._config_snapshot_id
        snapshot_id = f"config-{digest[:16]}"
        self._config_digest = digest
        self._config_snapshot_id = snapshot_id
        self._enqueue_locked({
            "event": "effective_config_snapshot",
            "timestamp": _timestamp(timestamp),
            "config_snapshot_id": snapshot_id,
            "initial": initial,
            "effective_config": safe_config,
        })
        return snapshot_id

    def record_indicator_warmup(self, observed_at, symbol, candles):
        with self._lock:
            self._enqueue_locked({"event": "indicator_warmup", "timestamp": _timestamp(observed_at),
                                  "symbol": symbol, "candles": _safe_value(candles)})

    def record_fee_schedule(self, observed_at: datetime, snapshot: dict) -> None:
        with self._lock:
            self._enqueue_locked(_safe_value({"event": "fee_schedule_snapshot",
                                             "timestamp": _timestamp(observed_at), **snapshot}))

    def record_fee_estimate(self, observed_at: datetime, trade_id: str, side: str,
                            price: float, quantity: int, fees: dict, status: str) -> None:
        with self._lock:
            self._enqueue_locked(_safe_value({"event": "fee_estimate",
                "timestamp": _timestamp(observed_at), "trade_id": trade_id,
                "side": side, "price": price, "quantity": quantity,
                "fees": fees, "validation_status": status, "actual_broker_charges": False}))

    def record_market_diagnostic(self, observed_at: datetime, instrument_key: str,
                                 feed: dict, provider_timestamp=None) -> bool:
        """Retain raw provider fields separately from strategy state and Mongo schemas.

        Observation time is not a Greek/depth refresh time. Missing provider
        timestamps and units remain unknown rather than inferred.
        """
        observed_ist = to_ist(observed_at)
        with self._lock:
            previous = self._last_diagnostic_at.get(instrument_key)
            if (
                previous is not None
                and self._diagnostic_interval_seconds > 0
                and (observed_ist - previous).total_seconds() < self._diagnostic_interval_seconds
            ):
                return False
            self._last_diagnostic_at[instrument_key] = observed_ist

        full = feed.get("ff", feed.get("fullFeed", {}))
        market = full.get("marketFF", full.get("indexFF", {}))
        option = feed.get("oc", feed.get("optionChain", {}))
        payload = market or option or feed
        record = {
            "event": "market_data_diagnostic",
            "timestamp": _timestamp(observed_at),
            "contract_key": instrument_key,
            "provider_timestamp_raw": provider_timestamp,
            "ltpc": payload.get("ltpc", feed.get("ltpc")),
            "greeks_raw": payload.get("optionGreeks"),
            "iv_raw": payload.get("iv"),
            "depth_raw": payload.get("marketLevel"),
            "volume_raw": payload.get("vtt"),
            "oi_raw": payload.get("oi"),
            "candles_raw": payload.get("marketOHLC"),
            "units": "PROVIDER_RAW_UNVERIFIED",
        }
        # Copy before enqueueing: later tick processing may mutate SDK dictionaries.
        with self._lock:
            return self._enqueue_locked(_safe_value(record))

    def record_option_chain_refresh_started(self, started_at: datetime) -> None:
        with self._lock:
            self._enqueue_locked({
                "event": "option_chain_refresh_started",
                "timestamp": _timestamp(started_at),
            })

    def record_config_change(self, changed_at: datetime, effective_config: dict) -> None:
        with self._lock:
            self._record_config_locked(changed_at, effective_config)

    def record_option_chain_refresh_failed(self, failed_at: datetime, error_type: str) -> None:
        with self._lock:
            self._enqueue_locked({
                "event": "option_chain_refresh_failed",
                "timestamp": _timestamp(failed_at),
                "error_type": error_type,
                "last_successful_snapshot_id": (
                    self._last_chain_snapshot.get("snapshot_id") if self._last_chain_snapshot else None
                ),
                "last_successful_refresh_at": (
                    self._last_chain_snapshot.get("refreshed_at_iso") if self._last_chain_snapshot else None
                ),
            })

    def record_option_chain_snapshot(
        self,
        *,
        refresh_started_at: datetime,
        refreshed_at: datetime,
        symbol: str,
        expiry: str,
        spot_price: float,
        pcr: float,
        total_call_oi: float,
        total_put_oi: float,
        strikes: Dict[str, dict],
        successful: bool = True,
    ) -> Optional[str]:
        contracts = []
        for label, details in sorted(strikes.items()):
            contracts.append({
                "contract_key": details.get("instrument_key"),
                "label": label,
                "strike": details.get("strike", details.get("strike_price")),
                "option_type": details.get("type", details.get("instrument_type")),
                "expiry": details.get("expiry", expiry),
                **{field: details.get(field) for field in
                   ('delta', 'theta', 'gamma', 'vega', 'iv', 'rho', 'pop',
                    'greeks_updated_at', 'greeks_source', 'iv_unit') if field == 'delta' or details.get(field) is not None},
                "oi": details.get("oi"),
                "ltp_at_refresh": details.get("ltp"),
            })
        snapshot_id = f"chain-{uuid.uuid4().hex}"
        refreshed_iso = _timestamp(refreshed_at)
        snapshot = {
            "event": "option_chain_snapshot",
            "timestamp": refreshed_iso,
            "snapshot_id": snapshot_id,
            "refresh_started_at": _timestamp(refresh_started_at),
            "refreshed_at": refreshed_iso,
            "status": "SUCCESS" if successful else "EMPTY",
            "symbol": symbol,
            "expiry": expiry,
            "spot_price": spot_price,
            "pcr": pcr,
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "contracts": contracts,
        }
        with self._lock:
            written = self._enqueue_locked(snapshot)
            if successful and written:
                self._last_chain_snapshot = {
                    "snapshot_id": snapshot_id,
                    "refreshed_at": refreshed_at,
                    "refreshed_at_iso": refreshed_iso,
                    "pcr": pcr,
                    "total_call_oi": total_call_oi,
                    "total_put_oi": total_put_oi,
                    "expiry": expiry,
                    "contract_count": len(contracts),
                }
        return snapshot_id if successful and written else None

    def record_execution_outcome(self, event: dict) -> None:
        """Retain signal-linked execution outcomes through the existing async writer."""
        with self._lock:
            self._enqueue_locked(_safe_value({**event, "event": "execution_outcome",
                                             "outcome": event.get("event")}))

    def record_decision(
        self,
        *,
        decision_at: datetime,
        candle: dict,
        signal_data: dict,
        effective_config: dict,
        pcr_context: Optional[dict] = None,
    ) -> None:
        with self._lock:
            config_snapshot_id = self._record_config_locked(decision_at, effective_config)
            chain = self._last_chain_snapshot
            chain_age_seconds = None
            if chain is not None:
                decision_ist = to_ist(decision_at)
                refresh_ist = to_ist(chain["refreshed_at"])
                chain_age_seconds = (decision_ist - refresh_ist).total_seconds()
            self._enqueue_locked({
                "event": "decision",
                "timestamp": _timestamp(decision_at),
                "candle_timestamp": _timestamp(candle.get("timestamp")),
                "config_snapshot_id": config_snapshot_id,
                "signal_data": _safe_value(signal_data),
                "chain_snapshot_id": chain.get("snapshot_id") if chain else None,
                "chain_refreshed_at": chain.get("refreshed_at_iso") if chain else None,
                "chain_age_seconds": chain_age_seconds,
                "chain_context": ({
                    "pcr": chain.get("pcr"),
                    "total_call_oi": chain.get("total_call_oi"),
                    "total_put_oi": chain.get("total_put_oi"),
                    "expiry": chain.get("expiry"),
                    "contract_count": chain.get("contract_count"),
                } if chain else None),
                "analyzer_context": _safe_value(pcr_context or {}),
            })

    def close(self, stopped_at: datetime) -> None:
        with self._lock:
            if self._closed:
                return
            self._enqueue_locked({"event": "session_stop", "timestamp": _timestamp(stopped_at)})
            self._closed = True
            if self._thread is not None and self._error is None:
                self._queue.put_nowait(None)
        if self._thread is not None:
            self._thread.join(timeout=5)

"""Deterministic, read-only post-session research workflow.

The workflow consumes already persisted session/trade/signal documents and
produces reports and observation payloads.  It has no trading side effects and
does not alter strategy or risk configuration.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Iterable


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _net(trade: dict[str, Any]) -> float:
    value = trade.get("net_pnl", trade.get("net_profit", trade.get("pnl")))
    if value is not None:
        return _num(value)
    return _num(trade.get("gross_pnl")) - _num(trade.get("fees", trade.get("charges")))


def analyze_session(session_date: str, session_id: str | None,
                    trades: Iterable[dict[str, Any]],
                    signals: Iterable[dict[str, Any]],
                    recording: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a session report from persisted records without mutating them."""
    trades = list(trades)
    signals = list(signals)
    nets = [_net(item) for item in trades]
    gross = sum(_num(item.get("gross_pnl")) for item in trades)
    charges = sum(_num(item.get("fees", item.get("charges"))) for item in trades)
    exits = Counter(str(item.get("exit_reason") or "UNKNOWN") for item in trades)
    setups = Counter(str(item.get("setup") or item.get("signal_data", {}).get("setup") or "UNKNOWN") for item in signals)
    regimes = [item.get("regime") or item.get("analysis", {}).get("regime") for item in signals]
    adx = [_num(item.get("adx", item.get("analysis", {}).get("adx"))) for item in signals]
    directions = Counter(str(item.get("signal") or item.get("signal_data", {}).get("signal") or "UNKNOWN") for item in signals)
    winners = [item for item, net in zip(trades, nets) if net > 0]
    losers = [item for item, net in zip(trades, nets) if net <= 0]
    observations = []
    hypotheses = []
    if signals and all(directions) and len(directions) == 1:
        observations.append(f"All {len(signals)} linked signals were {next(iter(directions))}, creating one-sided directional exposure.")
    scores = [_num(item.get("confidence", item.get("analysis", {}).get("score_after_filters"))) for item in signals]
    if scores and len(set(scores)) == 1:
        observations.append(f"All linked signals scored {scores[0]:g}; this is a minimum-selectivity cohort when the value equals the configured threshold.")
    if len(adx) >= 2 and min(adx) < max(adx):
        observations.append(f"ADX weakened from {max(adx):.2f} to {min(adx):.2f} across the signal sequence.")
        hypotheses.append("Continuation quality may have deteriorated while directional filters remained bearish; compare expectancy by regime and ADX before changing rules.")
    stop_net = sum(_net(item) for item in trades if str(item.get("exit_reason")) == "STOP_LOSS")
    if stop_net < 0:
        observations.append(f"STOP_LOSS exits contributed net {stop_net:.2f}.")
        hypotheses.append("Loss concentration in stop exits should be tested against entry timing, repeated exposure, and post-entry adverse excursion.")
    fee_drag = [item for item, net in zip(trades, nets) if _num(item.get("gross_pnl")) > 0 and net <= 0]
    if fee_drag:
        observations.append(f"{len(fee_drag)} gross-positive trade(s) became net-negative after charges.")
        hypotheses.append("Transaction costs are material for small option moves; evaluate fee-aware expectancy by setup.")
    return {
        "schema_version": 1, "date": session_date, "session_id": session_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "valid": bool(recording is None or recording.get("valid", True)),
        "recording": recording or {},
        "metrics": {"trades": len(trades), "net_pnl": sum(nets), "gross_pnl": gross,
                     "charges": charges, "winners": len(winners), "losers": len(losers),
                     "win_rate": len(winners) / len(trades) if trades else None,
                     "exit_reasons": dict(exits), "setups": dict(setups), "signals": len(signals)},
        "observations": observations, "hypotheses": hypotheses,
        "improvement_plan": ["Run timestamp-aligned replay before attributing causality.",
                             "Compare outcomes by setup, score, regime, and ADX.",
                             "Review repeated-direction exposure and fee-aware expectancy."],
    }


def observation_document(report: dict[str, Any], finding_id: str) -> dict[str, Any]:
    """Convert a report into the existing observations collection shape."""
    now = datetime.now(timezone.utc)
    return {
        "schema_version": 1, "finding_id": finding_id,
        "session": {"date": report["date"]}, "observed_at": report["generated_at"],
        "created_at": now, "updated_at": now,
        "title": f"Post-session research for {report['date']}",
        "category": "SESSION_REVIEW", "tags": ["session-observation", "research-workflow"],
        "severity": "HIGH" if report["metrics"]["net_pnl"] < 0 else "MEDIUM",
        "status": "OPEN", "references": [{"session_id": report.get("session_id")}],
        "outcome": report["metrics"], "investigation": {
            "observations": [{"text": text} for text in report["observations"]],
            "hypotheses": [{"text": text} for text in report["hypotheses"]],
            "verified_cause": None, "proposed_tests": report["improvement_plan"],
        }, "strategy_modified": False,
    }


async def persist_observation(collection: Any, document: dict[str, Any]) -> bool:
    """Idempotently persist a research observation through an injected collection.

    The caller owns connection setup and scheduling; this helper never runs from
    the market-data tick path and never changes a trading record.
    """
    result = await collection.replace_one(
        {"finding_id": document["finding_id"]}, document, upsert=True
    )
    return bool(result.acknowledged)


def build_backlog(reports: Iterable[dict[str, Any]], target_sessions: int = 15) -> dict[str, Any]:
    reports = list(reports)
    return {"schema_version": 1, "target_sessions": target_sessions,
            "sessions_reviewed": len(reports), "remaining_sessions": max(0, target_sessions-len(reports)),
            "open_findings": sum(len(item.get("hypotheses", [])) for item in reports),
            "sessions": [{"date": item.get("date"), "session_id": item.get("session_id"),
                          "net_pnl": item.get("metrics", {}).get("net_pnl"),
                          "status": "REVIEW_REQUIRED" if item.get("hypotheses") else "DOCUMENTED"}
                         for item in reports]}

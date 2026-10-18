# Gemini / Antigravity Agent Guidelines

Please refer to the universal project guidelines and non-negotiable invariants defined in [AGENTS.md](AGENTS.md).

## Quick Summary for Agents:
1. **Strategy Integrity**: NEVER alter strategy formulas, setup parameters, or threshold gates in `app/analyzer/trend_analyzer.py` (keep all 11 setups and `MIN_SCORE >= 7` intact).
2. **Risk Controls**: NEVER bypass 2% per-trade risk, 5% daily drawdown limits, or ATR exit multipliers.
3. **Async Tick Path**: NEVER block the market tick processing loop on database network I/O; use non-blocking persistence and the disk-journaled outbox.
4. **Clock Parity**: Always use `self.clock.now()` (`IClock`) instead of raw `datetime.now()` for full live/replay determinism.
5. **Testing**: Always run `pytest tests/ -v` and verify all 112 tests pass before completing any task.

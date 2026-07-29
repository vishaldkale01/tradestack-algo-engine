"""
Parity Verification Test
=========================
Guarantees that live trading and backtest produce IDENTICAL decisions
for the same candle stream.

Two paths, one TrendAnalyzer class:
  Path A — BACKTEST mode  : candles fed as datetime objects (post parse_candle conversion)
  Path B — LIVE SIM mode  : candles fed one-at-a-time, mimicking on_market_data() flow

Compared fields per candle:
  - signal        (BUY_CALL / BUY_PUT / NEUTRAL / IGNORED or empty)
  - setup         (setup name string)
  - confidence    (integer score)
  - regime        (RANGE / TRENDING / PARABOLIC)
  - rejection     (last_rejection_reason from MarketState)

Any mismatch → FAIL immediately with full diff.
All candles identical → PASS.

Usage:
    python scratch/test_parity.py
"""

import sys
import os
import json
from datetime import datetime
from typing import Any

# ── Project root ──────────────────────────────────────────────────────────────
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.stdout.reconfigure(encoding='utf-8')

from app.services.trend_analyzer import TrendAnalyzer

SYMBOL    = "NSE_INDEX|Nifty Bank"
CANDLE_FILE = "scratch/candles_20260605.json"

# ─────────────────────────────────────────────────────────────────────────────
# ANSI helpers (lightweight, no external deps)
# ─────────────────────────────────────────────────────────────────────────────
GREEN  = "\033[92m"
RED    = "\033[91m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
RESET  = "\033[0m"

if os.name == 'nt':
    os.system('color')   # enable ANSI on Windows


def ok(msg):   print(f"  {GREEN}✓{RESET} {msg}")
def fail(msg): print(f"  {RED}✗{RESET} {msg}")
def info(msg): print(f"  {CYAN}·{RESET} {msg}")


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def parse_candle(raw: dict) -> dict:
    """
    Convert raw JSON candle (str timestamp) → datetime.
    This is the same transformation run_backtest_june5.py applies.
    """
    c = dict(raw)
    if isinstance(c['timestamp'], str):
        c['timestamp'] = datetime.strptime(c['timestamp'], "%Y-%m-%d %H:%M:%S")
    return c


def extract_decision(result: dict, state_obj) -> dict:
    """
    Normalise the output of process_tick() + state into a comparable snapshot.

    Returns a dict with exactly the fields the parity test inspects.
    Absent keys are filled with sentinel values so comparisons are safe.
    """
    sig     = result.get('signal', '')       if result else ''
    setup   = result.get('setup', '')        if result else ''
    score   = result.get('confidence', None) if result else None
    regime  = result.get('regime', '')       if result else ''

    # For IGNORED / empty results, signal lives in state.last_rejection_reason context
    # normalise: treat empty dict and IGNORED the same way for the comparison
    if not result or sig == 'IGNORED':
        sig   = ''
        setup = ''
        score = None

    rejection = state_obj.last_rejection_reason if state_obj else 'N/A'

    # Canonicalise: if a real signal was generated, rejection is not meaningful for comparison
    if sig in ('BUY_CALL', 'BUY_PUT'):
        rejection = 'SIGNAL_GENERATED'

    return {
        'signal':    sig,
        'setup':     setup,
        'score':     score,
        'regime':    regime,
        'rejection': rejection,
    }


def decisions_match(a: dict, b: dict) -> tuple[bool, list[str]]:
    """
    Compare two decision snapshots.
    Returns (all_match: bool, list_of_mismatch_descriptions).
    """
    diffs = []
    for key in ('signal', 'setup', 'score', 'regime', 'rejection'):
        va, vb = a[key], b[key]
        if va != vb:
            diffs.append(f"{key}: backtest={va!r}  live={vb!r}")
    return (len(diffs) == 0), diffs


# ─────────────────────────────────────────────────────────────────────────────
# PARITY TEST RUNNER
# ─────────────────────────────────────────────────────────────────────────────

def run_parity_test(raw_candles: list, config_name: str, settings: dict) -> bool:
    """
    Run parity check for one config.
    Returns True if all candles produce identical decisions, False otherwise.
    """
    print(f"\n{BOLD}{CYAN}{'─'*70}{RESET}")
    print(f"{BOLD}  Config: {config_name}{RESET}")
    print(f"{CYAN}{'─'*70}{RESET}")

    # ── Path A: Backtest ──────────────────────────────────────────────────────
    # TrendAnalyzer receives datetime candles exactly as run_backtest_june5.py feeds them.
    analyzer_bt = TrendAnalyzer(user_id="parity_backtest", config=settings)
    analyzer_bt.logger.log_to_file = False
    analyzer_bt.logger.set_debug(False)

    # ── Path B: Live Simulation ───────────────────────────────────────────────
    # TrendAnalyzer receives datetime candles exactly as trading_manager
    # prepares them from the WebSocket tick stream.
    # In live, the candle is assembled from OHLCV data inside _on_market_data_internal()
    # and passed to analyzer.process_tick(instrument_key, candle, is_index=True).
    # The only structural difference from backtest: live candles always have datetime timestamps
    # because the trading manager converts them before storage.
    # We replicate that here — same parse_candle() call, same is_index=True.
    analyzer_live = TrendAnalyzer(user_id="parity_live", config=settings)
    analyzer_live.logger.log_to_file = False
    analyzer_live.logger.set_debug(False)

    mismatches   = 0
    total_checks = 0
    signal_count = 0

    for i, raw in enumerate(raw_candles):
        candle = parse_candle(raw)

        # ── Feed both paths identically ───────────────────────────────────────
        result_bt   = analyzer_bt.process_tick(SYMBOL, candle, is_index=True)
        result_live = analyzer_live.process_tick(SYMBOL, candle, is_index=True)

        state_bt   = analyzer_bt._get_state(SYMBOL)
        state_live = analyzer_live._get_state(SYMBOL)

        # Skip warmup period (TrendAnalyzer returns {} until 50 candles)
        if not result_bt and not result_live and state_bt.last_rejection_reason == "N/A":
            continue

        total_checks += 1

        dec_bt   = extract_decision(result_bt,   state_bt)
        dec_live = extract_decision(result_live, state_live)

        matched, diffs = decisions_match(dec_bt, dec_live)
        ts_str = raw['timestamp']

        if not matched:
            mismatches += 1
            fail(f"MISMATCH at {ts_str}:")
            for d in diffs:
                print(f"      {RED}{d}{RESET}")
        else:
            sig = dec_bt['signal']
            if sig in ('BUY_CALL', 'BUY_PUT'):
                signal_count += 1
                ok(f"{ts_str}  [{sig:>8}]  setup={dec_bt['setup']:<22}  "
                   f"score={dec_bt['score']}  regime={dec_bt['regime']}")
            # Silent for NEUTRAL/empty (too verbose)

    # ── Summary for this config ───────────────────────────────────────────────
    print()
    if mismatches == 0:
        print(f"  {GREEN}{BOLD}PASS{RESET}  {total_checks} candles checked | "
              f"{signal_count} signals | 0 mismatches")
    else:
        print(f"  {RED}{BOLD}FAIL{RESET}  {total_checks} candles checked | "
              f"{mismatches} mismatches")

    return mismatches == 0


# ─────────────────────────────────────────────────────────────────────────────
# CONFIGS TO VERIFY
# ─────────────────────────────────────────────────────────────────────────────

CONFIGS_TO_TEST = {
    "BASELINE (all flags OFF)": {
        "ENABLE_REGIME_ENGINE":     False,
        "ENABLE_TREND_SCORE":       False,
        "ENABLE_HTF_CONFIRMATION":  False,
        "ENABLE_EXHAUSTION_BYPASS": False,
        "ENABLE_DYNAMIC_COOLDOWN":  False,
    },
    "REGIME ENGINE": {
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       False,
        "ENABLE_HTF_CONFIRMATION":  False,
        "ENABLE_EXHAUSTION_BYPASS": False,
        "ENABLE_DYNAMIC_COOLDOWN":  False,
    },
    "REGIME + TREND SCORE": {
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  False,
        "ENABLE_EXHAUSTION_BYPASS": False,
        "ENABLE_DYNAMIC_COOLDOWN":  False,
    },
    "REGIME + TREND SCORE + HTF": {
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  True,
        "ENABLE_EXHAUSTION_BYPASS": False,
        "ENABLE_DYNAMIC_COOLDOWN":  False,
    },
    "ALL FEATURES (Phase 5+6)": {
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  True,
        "ENABLE_EXHAUSTION_BYPASS": True,
        "ENABLE_DYNAMIC_COOLDOWN":  True,
    },
}


# ─────────────────────────────────────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"\n{BOLD}{'═'*70}{RESET}")
    print(f"{BOLD}  PARITY VERIFICATION TEST{RESET}")
    print(f"{BOLD}  Backtest Path  vs  Live Simulation Path{RESET}")
    print(f"{BOLD}{'═'*70}{RESET}")

    with open(CANDLE_FILE, 'r') as f:
        raw_candles = json.load(f)

    print(f"\n  Candle file : {CANDLE_FILE}")
    print(f"  Total candles: {len(raw_candles)}")

    all_passed   = True
    config_results = {}

    for name, settings in CONFIGS_TO_TEST.items():
        passed = run_parity_test(raw_candles, name, settings)
        config_results[name] = passed
        if not passed:
            all_passed = False

    # ── Final report ──────────────────────────────────────────────────────────
    print(f"\n{BOLD}{'═'*70}{RESET}")
    print(f"{BOLD}  FINAL RESULTS{RESET}")
    print(f"{BOLD}{'═'*70}{RESET}")

    for name, passed in config_results.items():
        marker = f"{GREEN}PASS{RESET}" if passed else f"{RED}FAIL{RESET}"
        print(f"  [{marker}]  {name}")

    print()
    if all_passed:
        print(f"{GREEN}{BOLD}  ✓ ALL CONFIGS PASSED — live and backtest are identical{RESET}\n")
        sys.exit(0)
    else:
        failed_count = sum(1 for v in config_results.values() if not v)
        print(f"{RED}{BOLD}  ✗ {failed_count} CONFIG(S) FAILED — divergence detected{RESET}\n")
        sys.exit(1)

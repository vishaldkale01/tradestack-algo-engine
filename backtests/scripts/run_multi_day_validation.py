"""
Multi-Day Validation Framework
================================
Phase 8: Validate the strategy across multiple market regimes.

Usage:
    python scratch/run_multi_day_validation.py

Adding a new day:
    1. Place candle file at: scratch/candles_YYYYMMDD.json
    2. Add an entry to DAY_CATALOG below with its category.
    3. Re-run the script.

Output files (in scratch/reports/):
    validation_report.md
    setup_performance.csv
    regime_performance.csv
    equity_curve.csv
    comparison_before_after.md
"""

import sys, os, json, csv, math
from datetime import datetime
from collections import defaultdict
from typing import Dict, List, Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.stdout.reconfigure(encoding='utf-8')

from app.services.trend_analyzer import TrendAnalyzer

# -----------------------------------------------------------------------------
# DAY CATALOG
# Add new days here. Place candle file at scratch/candles_YYYYMMDD.json
# Categories: TREND | RANGE | GAP_UP | GAP_DOWN | NEWS
# -----------------------------------------------------------------------------
DAY_CATALOG = {
    # -- Strong Trend Days (>1% day change, wide range) --------------------
    "20260609": {"category": "TREND",    "label": "Trend Day - BN +839 pts (+1.55%)"},
    "20260602": {"category": "TREND",    "label": "Trend Day - BN +982 pts (+1.84%) recovery"},
    "20260612": {"category": "TREND",    "label": "Trend Day - BN +871 pts (+1.56%) gap-up rally"},

    # -- Range / Sideways Days (low directional change) --------------------
    "20260605": {"category": "RANGE",    "label": "Range Day - BN +188 pts (+0.35%) inside bar"},
    "20260610": {"category": "RANGE",    "label": "Range Day - BN +104 pts (+0.19%) consolidation"},
    "20260528": {"category": "RANGE",    "label": "Range Day - BN -384 pts (-0.70%) mild selling"},

    # -- Gap Down Days (open >0.5% below prev close) -----------------------
    "20260603": {"category": "GAP_DOWN", "label": "Gap Down -706 pts -> recovered +789"},
    "20260604": {"category": "GAP_DOWN", "label": "Gap Down -412 pts -> recovered +601"},
    "20260611": {"category": "GAP_DOWN", "label": "Gap Down -435 pts -> recovered +435"},

    # -- Gap Up Day (open >0.5% above prev close) --------------------------
    "20260529": {"category": "GAP_UP",   "label": "Gap Up +384 pts -> sold off -384"},
}

SYMBOL = "NSE_INDEX|Nifty Bank"
REPORTS_DIR = os.path.join(os.path.dirname(__file__), "reports")

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGS: BEFORE vs AFTER comparison
# ─────────────────────────────────────────────────────────────────────────────
COMPARISON_CONFIGS = {
    "BEFORE": {
        "label": "Before (no regime engine)",
        "ENABLE_REGIME_ENGINE":     False,
        "ENABLE_TREND_SCORE":       False,
        "ENABLE_HTF_CONFIRMATION":  False,
        "ENABLE_EXHAUSTION_BYPASS": False,
        "ENABLE_DYNAMIC_COOLDOWN":  False,
        "ENABLE_MOMENTUM_ENTRY":    False,
    },
    "AFTER": {
        "label": "After (4-tier regime + all phases)",
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  True,
        "ENABLE_EXHAUSTION_BYPASS": True,
        "ENABLE_DYNAMIC_COOLDOWN":  True,
        "ENABLE_MOMENTUM_ENTRY":    False,
    },
    "AFTER_NO_HS_TOP": {
        "label": "After (HS_TOP disabled)",
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  True,
        "ENABLE_EXHAUSTION_BYPASS": True,
        "ENABLE_DYNAMIC_COOLDOWN":  True,
        "ENABLE_MOMENTUM_ENTRY":    False,
        "ENABLE_HS_TOP":            False,
    },
}

# ─────────────────────────────────────────────────────────────────────────────
# TRADE SIMULATOR (same logic as run_backtest_june5.py)
# ─────────────────────────────────────────────────────────────────────────────

def parse_candle(raw: dict) -> dict:
    c = dict(raw)
    if isinstance(c['timestamp'], str):
        c['timestamp'] = datetime.strptime(c['timestamp'], "%Y-%m-%d %H:%M:%S")
    return c


class DaySimulator:
    def __init__(self, date_str: str, candles: list, config_key: str, settings: dict):
        self.date_str   = date_str
        self.candles    = candles
        self.config_key = config_key
        self.settings   = settings

        self.analyzer = TrendAnalyzer(user_id=f"val_{date_str}_{config_key}", config=settings)
        self.analyzer.logger.log_to_file = False
        self.analyzer.logger.set_debug(False)
        self.analyzer.logger.console_enabled = False

        self.trades:  List[dict] = []
        self.active:  Optional[dict] = None
        self.last_sl: Optional[datetime] = None
        self.consec_losses: int = 0

    def _cooldown_min(self) -> int:
        if not self.settings.get("ENABLE_DYNAMIC_COOLDOWN", False):
            return 5
        if self.consec_losses >= 2: return 5
        if self.consec_losses == 1: return 3
        return 1

    def _in_cooldown(self, ts: datetime) -> bool:
        if self.last_sl is None:
            return False
        return (ts - self.last_sl).total_seconds() / 60 < self._cooldown_min()

    def run(self):
        for raw in self.candles:
            candle = parse_candle(raw)
            ts     = candle['timestamp']

            # ── Manage active trade ───────────────────────────────────────────
            if self.active:
                t     = self.active
                price = candle['close']
                exited, reason, epx = False, None, 0.0

                if t['type'] == 'CALL':
                    if price <= t['sl']:     exited, reason, epx = True, 'SL',  t['sl']
                    elif price >= t['tgt']:  exited, reason, epx = True, 'TGT', t['tgt']
                else:
                    if price >= t['sl']:     exited, reason, epx = True, 'SL',  t['sl']
                    elif price <= t['tgt']:  exited, reason, epx = True, 'TGT', t['tgt']

                if exited:
                    raw_pnl = (epx - t['entry']) if t['type'] == 'CALL' else (t['entry'] - epx)
                    pnl = raw_pnl * t.get('size_multiplier', 1.0)
                    hold_min = (ts - t['entry_ts']).total_seconds() / 60
                    t.update(exit_price=epx, exit_ts=ts, exit_time=raw['timestamp'],
                             reason=reason, pnl=pnl, hold_min=hold_min, status='CLOSED')
                    self.trades.append(t)
                    self.active = None

                    if reason == 'SL':
                        self.last_sl = ts
                        self.consec_losses += 1
                    else:
                        self.consec_losses = 0

            # ── Look for signal ───────────────────────────────────────────────
            if not self.active and not self._in_cooldown(ts):
                result = self.analyzer.process_tick(SYMBOL, candle, is_index=True)
                state  = self.analyzer._get_state(SYMBOL)

                if result and result.get('signal') in ('BUY_CALL', 'BUY_PUT'):
                    self.active = {
                        'date':            self.date_str,
                        'config':          self.config_key,
                        'type':            'CALL' if 'CALL' in result['signal'] else 'PUT',
                        'entry':           result['entry_price'],
                        'entry_ts':        ts,
                        'entry_time':      raw['timestamp'],
                        'sl':              result['stop_loss'],
                        'tgt':             result['target'],
                        'setup':           result.get('setup', ''),
                        'regime':          result.get('regime', 'UNKNOWN'),
                        'score':           result.get('confidence', 0),
                        'size_multiplier': result.get('size_multiplier', 1.0),
                        'volume':          result.get('volume', 0.0),
                        'volume_ratio':    result.get('vol_ratio', 1.0),
                        'status':          'OPEN',
                    }

        # Leftover at close
        if self.active:
            t   = self.active
            epx = self.candles[-1]['close']
            raw_pnl = (epx - t['entry']) if t['type'] == 'CALL' else (t['entry'] - epx)
            pnl = raw_pnl * t.get('size_multiplier', 1.0)
            hold_min = (parse_candle(self.candles[-1])['timestamp'] - t['entry_ts']).total_seconds() / 60
            t.update(exit_price=epx, exit_ts=None, exit_time=self.candles[-1]['timestamp'],
                     reason='LEFTOVER', pnl=pnl, hold_min=hold_min, status='LEFTOVER')
            self.trades.append(t)


# ─────────────────────────────────────────────────────────────────────────────
# METRICS CALCULATOR
# ─────────────────────────────────────────────────────────────────────────────

def calc_metrics(trades: List[dict]) -> dict:
    if not trades:
        return {
            'n': 0, 'wins': 0, 'losses': 0, 'win_rate': 0.0,
            'net_pnl': 0.0, 'gross_profit': 0.0, 'gross_loss': 0.0,
            'profit_factor': 0.0, 'max_dd': 0.0,
            'avg_rr': 0.0, 'avg_hold_min': 0.0, 'max_consec_loss': 0,
        }

    closed   = [t for t in trades if t['reason'] != 'LEFTOVER']
    wins     = [t for t in closed if t['pnl'] > 0]
    losses   = [t for t in closed if t['pnl'] <= 0]

    gross_p  = sum(t['pnl'] for t in wins)
    gross_l  = abs(sum(t['pnl'] for t in losses))
    net_pnl  = sum(t['pnl'] for t in trades)
    win_rate = len(wins) / len(closed) * 100 if closed else 0.0
    pf       = gross_p / gross_l if gross_l > 0 else (float('inf') if gross_p > 0 else 0.0)

    # Max drawdown
    running = peak = max_dd = 0.0
    for t in trades:
        running += t['pnl']
        if running > peak: peak = running
        dd = peak - running
        if dd > max_dd: max_dd = dd

    # Average RR (using SL as 1R unit)
    rr_list = []
    for t in trades:
        sl_dist = abs(t['entry'] - t['sl'])
        if sl_dist > 0:
            rr_list.append(t['pnl'] / sl_dist)
    avg_rr = sum(rr_list) / len(rr_list) if rr_list else 0.0

    # Max consecutive losses
    streak = max_streak = 0
    for t in closed:
        if t['pnl'] <= 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0

    avg_hold = sum(t.get('hold_min', 0) for t in trades) / len(trades) if trades else 0.0

    return {
        'n': len(trades), 'wins': len(wins), 'losses': len(losses),
        'win_rate': win_rate, 'net_pnl': net_pnl,
        'gross_profit': gross_p, 'gross_loss': gross_l,
        'profit_factor': pf, 'max_dd': max_dd,
        'avg_rr': avg_rr, 'avg_hold_min': avg_hold,
        'max_consec_loss': max_streak,
    }


def calc_regime_breakdown(trades: List[dict]) -> dict:
    regimes = defaultdict(list)
    for t in trades:
        regimes[t.get('regime', 'UNKNOWN')].append(t)
    result = {}
    for r, ts in regimes.items():
        m = calc_metrics(ts)
        result[r] = {'n': m['n'], 'win_rate': m['win_rate'], 'net_pnl': m['net_pnl']}
    return result


def calc_setup_breakdown(trades: List[dict]) -> dict:
    setups = defaultdict(list)
    for t in trades:
        setups[t.get('setup', 'UNKNOWN')].append(t)
    result = {}
    for s, ts in setups.items():
        m = calc_metrics(ts)
        result[s] = {
            'n': m['n'], 'win_rate': m['win_rate'],
            'net_pnl': m['net_pnl'], 'profit_factor': m['profit_factor'],
        }
    return result


# ─────────────────────────────────────────────────────────────────────────────
# EQUITY CURVE
# ─────────────────────────────────────────────────────────────────────────────

def build_equity_curve(all_trades: List[dict]) -> List[dict]:
    """Running cumulative PnL sorted by entry_time."""
    sorted_trades = sorted(all_trades, key=lambda t: t['entry_time'])
    curve = []
    running = 0.0
    for t in sorted_trades:
        running += t['pnl']
        curve.append({
            'date':       t['date'],
            'entry_time': t['entry_time'],
            'exit_time':  t['exit_time'],
            'config':     t['config'],
            'setup':      t['setup'],
            'regime':     t['regime'],
            'pnl':        round(t['pnl'], 2),
            'cumulative': round(running, 2),
            'reason':     t['reason'],
        })
    return curve


# ─────────────────────────────────────────────────────────────────────────────
# REPORT WRITERS
# ─────────────────────────────────────────────────────────────────────────────

def pf_str(pf: float) -> str:
    return "∞" if pf == float('inf') else f"{pf:.2f}"


def write_validation_report(
    day_results: dict,          # date → config_key → (metrics, regime, setup, trades)
    all_trades_after: List[dict],
    output_path: str,
):
    lines = ["# Multi-Day Validation Report\n"]
    lines.append(f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  \n")
    lines.append(f"**Strategy Config:** 4-tier Regime (RANGE / WEAK_TREND / TRENDING / PARABOLIC)  \n\n")

    # Coverage summary
    cats = defaultdict(list)
    for date_str, info in DAY_CATALOG.items():
        if date_str in day_results:
            cats[info['category']].append(date_str)

    lines.append("## Coverage\n\n")
    lines.append("| Category | Days Available | Days Required |\n")
    lines.append("|---|---|---|\n")
    targets = {"TREND": 3, "RANGE": 3, "GAP_UP": 1, "GAP_DOWN": 1, "NEWS": 2}
    for cat, req in targets.items():
        avail = len(cats.get(cat, []))
        status = "✓" if avail >= req else f"⚠ need {req - avail} more"
        lines.append(f"| {cat} | {avail} | {req} ({status}) |\n")
    lines.append("\n")

    # Per-day summary
    lines.append("## Per-Day Results (AFTER config)\n\n")
    lines.append("| Date | Category | Trades | Win Rate | Net PnL | PF | Max DD | Avg RR | Max Consec L |\n")
    lines.append("|---|---|---|---|---|---|---|---|---|\n")

    for date_str in sorted(day_results.keys()):
        info  = DAY_CATALOG.get(date_str, {})
        cat   = info.get('category', '?')
        label = info.get('label', date_str)
        after = day_results[date_str].get('AFTER', {})
        m     = after.get('metrics', {})
        if not m:
            continue
        lines.append(
            f"| {date_str} ({label}) | {cat} | {m['n']} | {m['win_rate']:.0f}% | "
            f"{m['net_pnl']:+.1f} | {pf_str(m['profit_factor'])} | "
            f"{m['max_dd']:.1f} | {m['avg_rr']:.2f}R | {m['max_consec_loss']} |\n"
        )
    lines.append("\n")

    # Aggregate summary
    all_m_before = calc_metrics([t for r in day_results.values() for t in r.get('BEFORE', {}).get('trades', [])])
    all_m_after  = calc_metrics(all_trades_after)

    lines.append("## Aggregate BEFORE vs AFTER\n\n")
    lines.append("| Metric | BEFORE | AFTER | Delta |\n")
    lines.append("|---|---|---|---|\n")
    for key, label in [
        ('n',               'Total Trades'),
        ('win_rate',        'Win Rate (%)'),
        ('net_pnl',         'Net PnL (pts)'),
        ('gross_profit',    'Gross Profit'),
        ('gross_loss',      'Gross Loss'),
        ('profit_factor',   'Profit Factor'),
        ('max_dd',          'Max Drawdown'),
        ('avg_rr',          'Average RR'),
        ('max_consec_loss', 'Max Consec Losses'),
    ]:
        vb = all_m_before.get(key, 0)
        va = all_m_after.get(key, 0)
        if key == 'profit_factor':
            delta_str = f"{pf_str(va)} vs {pf_str(vb)}"
            lines.append(f"| {label} | {pf_str(vb)} | {pf_str(va)} | {delta_str} |\n")
        elif isinstance(va, float):
            delta = va - vb
            lines.append(f"| {label} | {vb:.2f} | {va:.2f} | {delta:+.2f} |\n")
        else:
            delta = int(va) - int(vb)
            lines.append(f"| {label} | {vb} | {va} | {delta:+d} |\n")
    lines.append("\n")

    # Per-day detail
    lines.append("## Per-Day Detail\n\n")
    for date_str in sorted(day_results.keys()):
        info  = DAY_CATALOG.get(date_str, {})
        label = info.get('label', date_str)
        lines.append(f"### {date_str} — {label}\n\n")

        for cfg_key in ['BEFORE', 'AFTER']:
            cfg_data = day_results[date_str].get(cfg_key, {})
            m        = cfg_data.get('metrics', {})
            trades   = cfg_data.get('trades', [])
            regimes  = cfg_data.get('regime_breakdown', {})
            if not m:
                continue

            lines.append(f"**{cfg_key}** ({COMPARISON_CONFIGS[cfg_key]['label']})\n\n")
            lines.append(
                f"- Trades: {m['n']} | W: {m['wins']} | L: {m['losses']} | "
                f"WR: {m['win_rate']:.0f}% | Net: {m['net_pnl']:+.1f} pts | "
                f"PF: {pf_str(m['profit_factor'])} | DD: {m['max_dd']:.1f} | "
                f"Avg RR: {m['avg_rr']:.2f}R | Consec L: {m['max_consec_loss']}\n\n"
            )

            # Regime breakdown
            if regimes:
                lines.append("| Regime | Trades | Win Rate | Net PnL |\n")
                lines.append("|---|---|---|---|\n")
                for regime in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC', 'UNKNOWN']:
                    if regime in regimes:
                        r = regimes[regime]
                        lines.append(f"| {regime} | {r['n']} | {r['win_rate']:.0f}% | {r['net_pnl']:+.1f} |\n")
                lines.append("\n")

            # Trade list
            if trades:
                lines.append("| Entry | Type | Setup | Regime | Score | PnL | Reason | Hold |\n")
                lines.append("|---|---|---|---|---|---|---|---|\n")
                for t in sorted(trades, key=lambda x: x['entry_time']):
                    lines.append(
                        f"| {t['entry_time']} | {t['type']} | {t['setup']} | {t['regime']} | "
                        f"{t['score']} | {t['pnl']:+.1f} | {t['reason']} | {t.get('hold_min',0):.0f}m |\n"
                    )
                lines.append("\n")

    # Validation Observations
    lines.append("## Observations & Validation Questions\n\n")
    lines.append("> [!NOTE]\n")
    lines.append("> Add manual observations after reviewing the data.\n\n")
    lines.append("- [ ] Is WEAK_TREND generating profitable trades or just noise?\n")
    lines.append("- [ ] Does Exhaustion Bypass improve PARABOLIC day participation?\n")
    lines.append("- [ ] Does Dynamic Cooldown reduce Max Drawdown on range/news days?\n")
    lines.append("- [ ] Which setups should be disabled (PF < 1.0 across all days)?\n")
    lines.append("- [ ] Is the HTF filter reducing valid signals on gap days?\n")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f"  Written: {output_path}")


def write_setup_performance(all_trades_after: List[dict], output_path: str):
    breakdown = calc_setup_breakdown(all_trades_after)
    rows = []
    for setup in sorted(breakdown.keys()):
        d = breakdown[setup]
        rows.append({
            'setup':         setup,
            'trades':        d['n'],
            'win_rate_pct':  round(d['win_rate'], 1),
            'net_pnl':       round(d['net_pnl'], 2),
            'profit_factor': round(d['profit_factor'], 2) if d['profit_factor'] != float('inf') else 'inf',
        })
    rows.sort(key=lambda r: (r['net_pnl'] if isinstance(r['net_pnl'], float) else 0), reverse=True)

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['setup', 'trades', 'win_rate_pct', 'net_pnl', 'profit_factor'])
        w.writeheader()
        w.writerows(rows)
    print(f"  Written: {output_path}")


def write_regime_performance(all_trades_after: List[dict], day_results: dict, output_path: str):
    rows = []
    # All-days aggregate
    agg = calc_regime_breakdown(all_trades_after)
    for regime in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']:
        d = agg.get(regime, {'n': 0, 'win_rate': 0.0, 'net_pnl': 0.0})
        rows.append({'date': 'ALL', 'category': 'ALL', 'regime': regime,
                     'trades': d['n'], 'win_rate_pct': round(d['win_rate'], 1),
                     'net_pnl': round(d['net_pnl'], 2)})

    # Per-day breakdown
    for date_str in sorted(day_results.keys()):
        info     = DAY_CATALOG.get(date_str, {})
        cat      = info.get('category', '?')
        cfg_data = day_results[date_str].get('AFTER', {})
        rb       = cfg_data.get('regime_breakdown', {})
        for regime in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']:
            d = rb.get(regime, {'n': 0, 'win_rate': 0.0, 'net_pnl': 0.0})
            rows.append({'date': date_str, 'category': cat, 'regime': regime,
                         'trades': d['n'], 'win_rate_pct': round(d['win_rate'], 1),
                         'net_pnl': round(d['net_pnl'], 2)})

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['date', 'category', 'regime', 'trades', 'win_rate_pct', 'net_pnl'])
        w.writeheader()
        w.writerows(rows)
    print(f"  Written: {output_path}")


def write_equity_curve(all_trades_before: List[dict], all_trades_after: List[dict], output_path: str):
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        fieldnames = ['trade_num', 'date', 'entry_time', 'setup', 'regime',
                      'pnl', 'cumulative_before', 'cumulative_after', 'reason']
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()

        # Align both curves by trade number (per-day, sequential)
        before_sorted = sorted(all_trades_before, key=lambda t: t['entry_time'])
        after_sorted  = sorted(all_trades_after,  key=lambda t: t['entry_time'])

        cum_b = cum_a = 0.0
        for i, t in enumerate(after_sorted):
            cum_a += t['pnl']
            cum_b_val = None
            if i < len(before_sorted):
                cum_b += before_sorted[i]['pnl']
                cum_b_val = round(cum_b, 2)
            w.writerow({
                'trade_num':        i + 1,
                'date':             t['date'],
                'entry_time':       t['entry_time'],
                'setup':            t['setup'],
                'regime':           t['regime'],
                'pnl':              round(t['pnl'], 2),
                'cumulative_before': cum_b_val,
                'cumulative_after':  round(cum_a, 2),
                'reason':           t['reason'],
            })
    print(f"  Written: {output_path}")


def write_comparison_report(
    day_results: dict,
    all_trades_before: List[dict],
    all_trades_after: List[dict],
    output_path: str,
):
    m_b = calc_metrics(all_trades_before)
    m_a = calc_metrics(all_trades_after)

    lines = ["# Before vs After Comparison Report\n\n"]
    lines.append(f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  \n\n")

    lines.append("## Summary\n\n")
    lines.append("| Metric | BEFORE | AFTER | Change |\n")
    lines.append("|---|---|---|---|\n")

    for key, label, fmt in [
        ('n',               'Total Trades',        'd'),
        ('win_rate',        'Win Rate',             'pct'),
        ('net_pnl',         'Net PnL (pts)',        'f'),
        ('gross_profit',    'Gross Profit (pts)',   'f'),
        ('gross_loss',      'Gross Loss (pts)',     'f'),
        ('profit_factor',   'Profit Factor',        'pf'),
        ('max_dd',          'Max Drawdown (pts)',   'f'),
        ('avg_rr',          'Average RR',           'f'),
        ('avg_hold_min',    'Avg Hold Time (min)',  'f'),
        ('max_consec_loss', 'Max Consec Losses',    'd'),
    ]:
        vb = m_b.get(key, 0)
        va = m_a.get(key, 0)
        if fmt == 'pf':
            lines.append(f"| {label} | {pf_str(vb)} | {pf_str(va)} | — |\n")
        elif fmt == 'pct':
            delta = va - vb
            arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
            lines.append(f"| {label} | {vb:.1f}% | {va:.1f}% | {arrow} {abs(delta):.1f}pp |\n")
        elif fmt == 'f':
            delta = va - vb
            arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
            lines.append(f"| {label} | {vb:.2f} | {va:.2f} | {arrow} {abs(delta):.2f} |\n")
        else:
            delta = va - vb
            arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
            lines.append(f"| {label} | {vb} | {va} | {arrow} {abs(delta)} |\n")

    lines.append("\n## Per-Day Comparison\n\n")
    lines.append("| Date | Cat | B: Trades | B: PnL | A: Trades | A: PnL | PnL Delta |\n")
    lines.append("|---|---|---|---|---|---|---|\n")
    for date_str in sorted(day_results.keys()):
        info = DAY_CATALOG.get(date_str, {})
        cat  = info.get('category', '?')
        mb   = day_results[date_str].get('BEFORE', {}).get('metrics', {})
        ma   = day_results[date_str].get('AFTER',  {}).get('metrics', {})
        if not mb or not ma:
            continue
        delta = ma['net_pnl'] - mb['net_pnl']
        arrow = "↑" if delta > 0 else "↓"
        lines.append(
            f"| {date_str} | {cat} | {mb['n']} | {mb['net_pnl']:+.1f} | "
            f"{ma['n']} | {ma['net_pnl']:+.1f} | {arrow} {abs(delta):.1f} |\n"
        )

    lines.append("\n## Regime Performance AFTER\n\n")
    agg = calc_regime_breakdown(all_trades_after)
    lines.append("| Regime | Trades | Win Rate | Net PnL |\n")
    lines.append("|---|---|---|---|\n")
    for r in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']:
        d = agg.get(r, {'n': 0, 'win_rate': 0.0, 'net_pnl': 0.0})
        lines.append(f"| {r} | {d['n']} | {d['win_rate']:.0f}% | {d['net_pnl']:+.1f} |\n")

    lines.append("\n## Setup Performance AFTER\n\n")
    su = calc_setup_breakdown(all_trades_after)
    lines.append("| Setup | Trades | Win Rate | Net PnL | PF |\n")
    lines.append("|---|---|---|---|---|\n")
    for setup, d in sorted(su.items(), key=lambda x: -x[1]['net_pnl']):
        lines.append(
            f"| {setup} | {d['n']} | {d['win_rate']:.0f}% | "
            f"{d['net_pnl']:+.1f} | {pf_str(d['profit_factor'])} |\n"
        )

    lines.append("\n## Validation Decisions\n\n")
    lines.append("> [!IMPORTANT]\n")
    lines.append("> Complete Phase 8 data collection before making any parameter changes.\n\n")
    lines.append("| Question | Status | Data Needed |\n")
    lines.append("|---|---|---|\n")
    lines.append("| Is WEAK_TREND useful? | Pending | 3+ RANGE days |\n")
    lines.append("| Does Exhaustion Bypass help? | Pending | 3+ TREND days |\n")
    lines.append("| Does Dynamic Cooldown reduce DD? | Pending | 2+ NEWS days |\n")
    lines.append("| Which setups to disable? | Pending | 10+ day aggregate |\n")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f"  Written: {output_path}")


def write_trades_csv(trades: List[dict], output_path: str):
    fieldnames = ['date', 'config', 'type', 'entry_time', 'entry', 'sl', 'tgt', 'setup', 'regime', 'score', 'size_multiplier', 'volume', 'volume_ratio', 'status', 'exit_time', 'exit_price', 'reason', 'pnl', 'hold_min']
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        w.writeheader()
        w.writerows(trades)
    print(f"  Written: {output_path}")


def write_setup_kill_report(trades: List[dict], output_path: str):
    breakdown = calc_setup_breakdown(trades)
    lines = [
        "# Setup Kill-Report\n\n",
        "This report identifies underperforming setups and recommends whether to keep, monitor, or disable/kill them.\n\n",
        "## Performance & Recommendations\n\n",
        "| Setup Name | Total Trades | Win Rate | Net PnL | Profit Factor | Recommendation | Rationale |\n",
        "|---|---|---|---|---|---|---|\n"
    ]
    for setup in sorted(breakdown.keys()):
        d = breakdown[setup]
        pf_val = d['profit_factor']
        pf_str_val = round(pf_val, 2) if pf_val != float('inf') else 'inf'
        pnl = d['net_pnl']
        wr = d['win_rate']
        n = d['n']
        
        # Decision logic
        if n >= 3 and pnl < 0 and pf_val < 1.0:
            rec = "**KILL**"
            rationale = "Unprofitable with significant trade sample"
        elif n >= 3 and wr < 40.0:
            rec = "**KILL**"
            rationale = "Win rate below 40% threshold"
        elif n < 3 and pnl < 0:
            rec = "**MONITOR**"
            rationale = "Negative PnL but sample size is small (< 3 trades)"
        elif pnl >= 0 and pf_val >= 1.0:
            rec = "**KEEP**"
            rationale = "Profitable setup"
        else:
            rec = "**MONITOR**"
            rationale = "Borderline metrics, requires observation"
            
        lines.append(f"| {setup} | {n} | {wr:.1f}% | {pnl:+.1f} | {pf_str_val} | {rec} | {rationale} |\n")
        
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f"  Written: {output_path}")


def map_rejection_reason(raw: str) -> str:
    if not raw:
        return "No Setup/Pattern"
    if "Regime Block:" in raw or "Regime Wall" in raw:
        return "Regime Wall"
    if "Low Score" in raw or "Trend Score Block" in raw:
        return "Low Score"
    if "Multi-Timeframe" in raw or "HTF" in raw:
        return "HTF Mismatch"
    if "VWAP" in raw:
        return "VWAP Wrong Side"
    if "No Trend" in raw or "ADX" in raw:
        return "ADX Filter"
    if "Dow Theory bias" in raw:
        return "Dow Bias Filter"
    if "Low Volume" in raw:
        return "Low Volume Filter"
    return raw


def write_filter_rejections(evals: List[dict]):
    rejections = defaultdict(int)
    for log in evals:
        reason = log.get('rejection_reason', 'No Setup/Pattern')
        if reason == "SIGNAL_GENERATED":
            continue
        clean_reason = map_rejection_reason(reason)
        rejections[clean_reason] += 1
        
    rows = [{'rejection_reason': k, 'count': v} for k, v in rejections.items()]
    rows.sort(key=lambda x: x['count'], reverse=True)
    
    for path in ["scratch/filter_rejections.csv", "filter_rejections.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['rejection_reason', 'count'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


def write_setup_expectancy(trades: List[dict]):
    by_setup = defaultdict(list)
    for t in trades:
        by_setup[t.get('setup', 'UNKNOWN')].append(t)
        
    rows = []
    all_setups = ["DOUBLE_BOTTOM", "DOUBLE_TOP", "VWAP_BOUNCE", "HS_BOTTOM", "HS_TOP", "TREND_PULLBACK", "TREND_CONTINUATION", "ST_REVERSAL", "EMA_RETEST", "CPR_BOUNCE"]
    for s in by_setup.keys():
        if s not in all_setups:
            all_setups.append(s)
            
    for setup in all_setups:
        s_trades = by_setup.get(setup, [])
        n = len(s_trades)
        if n == 0:
            rows.append({
                'setup': setup, 'trades': 0, 'win_rate': 0.0,
                'avg_winner': 0.0, 'avg_loser': 0.0, 'expectancy': 0.0,
                'profit_factor': 0.0, 'net_pnl': 0.0
            })
            continue
            
        winners = [t for t in s_trades if t['pnl'] > 0]
        losers = [t for t in s_trades if t['pnl'] <= 0]
        
        win_rate = len(winners) / n * 100
        avg_winner = sum(t['pnl'] for t in winners) / len(winners) if winners else 0.0
        avg_loser = sum(t['pnl'] for t in losers) / len(losers) if losers else 0.0
        expectancy = sum(t['pnl'] for t in s_trades) / n
        
        gross_p = sum(t['pnl'] for t in winners)
        gross_l = abs(sum(t['pnl'] for t in losers))
        profit_factor = gross_p / gross_l if gross_l > 0 else ('inf' if gross_p > 0 else 0.0)
        net_pnl = sum(t['pnl'] for t in s_trades)
        
        rows.append({
            'setup': setup,
            'trades': n,
            'win_rate': round(win_rate, 1),
            'avg_winner': round(avg_winner, 2),
            'avg_loser': round(avg_loser, 2),
            'expectancy': round(expectancy, 2),
            'profit_factor': round(profit_factor, 2) if isinstance(profit_factor, float) else profit_factor,
            'net_pnl': round(net_pnl, 2)
        })
        
    rows.sort(key=lambda x: x['net_pnl'], reverse=True)
    
    for path in ["scratch/setup_expectancy.csv", "setup_expectancy.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['setup', 'trades', 'win_rate', 'avg_winner', 'avg_loser', 'expectancy', 'profit_factor', 'net_pnl'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


def simulate_hypothetical_trade(candles: List[dict], entry_time_str: str, direction: str, entry_price: float, atr: float) -> tuple[bool, float]:
    entry_idx = -1
    for i, c in enumerate(candles):
        c_ts = c['timestamp']
        c_ts_str = c_ts.strftime("%Y-%m-%d %H:%M:%S") if isinstance(c_ts, datetime) else str(c_ts)
        if c_ts_str == entry_time_str:
            entry_idx = i
            break
            
    if entry_idx == -1 or entry_idx >= len(candles) - 1:
        return False, 0.0
        
    sl_dist = 1.5 * atr
    tg_dist = 2.25 * atr
    if atr == 0 or math.isnan(atr):
        sl_dist = entry_price * 0.002
        tg_dist = entry_price * 0.004
        
    if direction == "CALL":
        sl = entry_price - sl_dist
        tgt = entry_price + tg_dist
        for j in range(entry_idx + 1, len(candles)):
            c = candles[j]
            if c['low'] <= sl:
                return False, -sl_dist
            if c['high'] >= tgt:
                return True, tg_dist
        last_close = candles[-1]['close']
        return (last_close > entry_price), (last_close - entry_price)
    elif direction == "PUT":
        sl = entry_price + sl_dist
        tgt = entry_price - tg_dist
        for j in range(entry_idx + 1, len(candles)):
            c = candles[j]
            if c['high'] >= sl:
                return False, -sl_dist
            if c['low'] <= tgt:
                return True, tg_dist
        last_close = candles[-1]['close']
        return (last_close < entry_price), (entry_price - last_close)
        
    return False, 0.0


def calc_sharpe_like_expectancy(trades: List[dict]) -> float:
    if not trades:
        return 0.0
    pnls = [t['pnl'] for t in trades]
    mean_pnl = sum(pnls) / len(pnls)
    if len(pnls) <= 1:
        return 0.0
    variance = sum((x - mean_pnl)**2 for x in pnls) / len(pnls)
    std_dev = math.sqrt(variance)
    return mean_pnl / std_dev if std_dev > 0 else 0.0


def write_validation_30d_report(trades_before: List[dict], trades_after: List[dict], trades_no_hs: List[dict], num_days: int):
    rows = []
    for name, trades in [("BEFORE", trades_before), ("AFTER", trades_after), ("AFTER_NO_HS_TOP", trades_no_hs)]:
        m = calc_metrics(trades)
        exp = m['net_pnl'] / m['n'] if m['n'] > 0 else 0.0
        rows.append({
            'config': name,
            'net_pnl': round(m['net_pnl'], 2),
            'win_rate': round(m['win_rate'], 2),
            'profit_factor': round(m['profit_factor'], 2) if isinstance(m['profit_factor'], float) else m['profit_factor'],
            'max_drawdown': round(m['max_dd'], 2),
            'trades': m['n'],
            'trades_per_day': round(m['n'] / num_days, 2) if num_days > 0 else 0.0,
            'expectancy': round(exp, 2)
        })
        
    for path in ["scratch/validation_30d_report.csv", "validation_30d_report.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['config', 'net_pnl', 'win_rate', 'profit_factor', 'max_drawdown', 'trades', 'trades_per_day', 'expectancy'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


def write_setup_leaderboard(trades: List[dict]):
    by_setup = defaultdict(list)
    for t in trades:
        by_setup[t.get('setup', 'UNKNOWN')].append(t)
        
    rows = []
    for setup, s_trades in by_setup.items():
        n = len(s_trades)
        winners = [t for t in s_trades if t['pnl'] > 0]
        losers = [t for t in s_trades if t['pnl'] <= 0]
        
        win_rate = len(winners) / n * 100
        expectancy = sum(t['pnl'] for t in s_trades) / n
        net_pnl = sum(t['pnl'] for t in s_trades)
        
        gross_p = sum(t['pnl'] for t in winners)
        gross_l = abs(sum(t['pnl'] for t in losers))
        profit_factor = gross_p / gross_l if gross_l > 0 else ('inf' if gross_p > 0 else 0.0)
        dd_contrib = gross_l
        
        rows.append({
            'setup': setup,
            'trades': n,
            'win_rate': round(win_rate, 1),
            'expectancy': round(expectancy, 2),
            'net_pnl': round(net_pnl, 2),
            'profit_factor': round(profit_factor, 2) if isinstance(profit_factor, float) else profit_factor,
            'max_drawdown_contribution': round(dd_contrib, 2)
        })
        
    rows.sort(key=lambda x: (x['expectancy'], x['net_pnl']), reverse=True)
    
    for path in ["scratch/setup_leaderboard.csv", "setup_leaderboard.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['setup', 'trades', 'win_rate', 'expectancy', 'net_pnl', 'profit_factor', 'max_drawdown_contribution'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


def write_filter_impact_report(evals: List[dict], available_candles: dict):
    impact = defaultdict(lambda: {
        'blocked_signals': 0,
        'would_have_won': 0,
        'would_have_lost': 0,
        'net_hypothetical_pnl': 0.0
    })
    
    for log in evals:
        setup = log.get('setup_detected', 'None')
        reason = log.get('rejection_reason', 'No Setup/Pattern')
        direction = log.get('direction', 'NEUTRAL')
        
        if setup == "None" or reason == "SIGNAL_GENERATED" or direction == "NEUTRAL":
            continue
            
        clean_reason = map_rejection_reason(reason)
        
        ts_str = log['timestamp']
        date_str = ts_str.split(" ")[0].replace("-", "")
        day_candles = available_candles.get(date_str, [])
        
        if not day_candles:
            continue
            
        is_win, pnl = simulate_hypothetical_trade(
            day_candles, ts_str, direction, log['price'], log.get('atr', 0.0)
        )
        
        stats = impact[clean_reason]
        stats['blocked_signals'] += 1
        if is_win:
            stats['would_have_won'] += 1
        else:
            stats['would_have_lost'] += 1
        stats['net_hypothetical_pnl'] += pnl
        
    rows = []
    for reason, stats in impact.items():
        rows.append({
            'rejection_reason': reason,
            'blocked_signals': stats['blocked_signals'],
            'would_have_won': stats['would_have_won'],
            'would_have_lost': stats['would_have_lost'],
            'net_hypothetical_pnl': round(stats['net_hypothetical_pnl'], 2)
        })
        
    rows.sort(key=lambda x: x['blocked_signals'], reverse=True)
    
    for path in ["scratch/filter_impact_report.csv", "filter_impact_report.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['rejection_reason', 'blocked_signals', 'would_have_won', 'would_have_lost', 'net_hypothetical_pnl'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


def write_adx_filter_impact(evals: List[dict], available_candles: dict):
    rows = []
    blocked_trades = 0
    blocked_winners = 0
    blocked_losers = 0
    net_hypothetical_pnl = 0.0

    for log in evals:
        reason = log.get('rejection_reason', '')
        if map_rejection_reason(reason) != "ADX Filter":
            continue

        setup = log.get('setup_detected', 'None')
        direction = log.get('direction', 'NEUTRAL')
        if direction == "NEUTRAL":
            continue

        ts_str = log['timestamp']
        date_str = ts_str.split(" ")[0].replace("-", "")
        day_candles = available_candles.get(date_str, [])
        if not day_candles:
            continue

        is_win, pnl = simulate_hypothetical_trade(
            day_candles, ts_str, direction, log['price'], log.get('atr', 0.0)
        )

        sl_dist = 1.5 * log.get('atr', 0.0)
        tg_dist = 2.25 * log.get('atr', 0.0)
        if abs(pnl + sl_dist) < 0.001:
            outcome = "SL"
        elif abs(pnl - tg_dist) < 0.001:
            outcome = "TGT"
        else:
            outcome = "LEFTOVER"

        blocked_trades += 1
        if is_win:
            blocked_winners += 1
        else:
            blocked_losers += 1
        net_hypothetical_pnl += pnl

        rows.append({
            'timestamp': ts_str,
            'setup': setup,
            'regime': log.get('regime', 'UNKNOWN'),
            'signal': direction,
            'hypothetical_entry': round(log['price'], 2),
            'hypothetical_outcome': outcome,
            'hypothetical_pnl': round(pnl, 2)
        })

    # Append summary row
    rows.append({
        'timestamp': 'SUMMARY',
        'setup': f"Blocked Trades: {blocked_trades}",
        'regime': f"Blocked Winners: {blocked_winners}",
        'signal': f"Blocked Losers: {blocked_losers}",
        'hypothetical_entry': "",
        'hypothetical_outcome': f"Net Hypothetical PnL: {round(net_hypothetical_pnl, 2)}",
        'hypothetical_pnl': round(net_hypothetical_pnl, 2)
    })

    # Save to both paths
    for path in ["scratch/adx_filter_impact.csv", "adx_filter_impact.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['timestamp', 'setup', 'regime', 'signal', 'hypothetical_entry', 'hypothetical_outcome', 'hypothetical_pnl'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


def write_htf_filter_impact(evals: List[dict], available_candles: dict):
    rows = []
    blocked_trades = 0
    blocked_winners = 0
    blocked_losers = 0
    net_hypothetical_pnl = 0.0

    for log in evals:
        reason = log.get('rejection_reason', '')
        if map_rejection_reason(reason) != "HTF Mismatch":
            continue

        setup = log.get('setup_detected', 'None')
        direction = log.get('direction', 'NEUTRAL')
        if direction == "NEUTRAL":
            continue

        ts_str = log['timestamp']
        date_str = ts_str.split(" ")[0].replace("-", "")
        day_candles = available_candles.get(date_str, [])
        if not day_candles:
            continue

        is_win, pnl = simulate_hypothetical_trade(
            day_candles, ts_str, direction, log['price'], log.get('atr', 0.0)
        )

        sl_dist = 1.5 * log.get('atr', 0.0)
        tg_dist = 2.25 * log.get('atr', 0.0)
        if abs(pnl + sl_dist) < 0.001:
            outcome = "SL"
        elif abs(pnl - tg_dist) < 0.001:
            outcome = "TGT"
        else:
            outcome = "LEFTOVER"

        blocked_trades += 1
        if is_win:
            blocked_winners += 1
        else:
            blocked_losers += 1
        net_hypothetical_pnl += pnl

        rows.append({
            'timestamp': ts_str,
            'setup': setup,
            'regime': log.get('regime', 'UNKNOWN'),
            'signal': direction,
            'hypothetical_entry': round(log['price'], 2),
            'hypothetical_outcome': outcome,
            'hypothetical_pnl': round(pnl, 2)
        })

    # Append summary row
    rows.append({
        'timestamp': 'SUMMARY',
        'setup': f"Blocked Trades: {blocked_trades}",
        'regime': f"Blocked Winners: {blocked_winners}",
        'signal': f"Blocked Losers: {blocked_losers}",
        'hypothetical_entry': "",
        'hypothetical_outcome': f"Net Hypothetical PnL: {round(net_hypothetical_pnl, 2)}",
        'hypothetical_pnl': round(net_hypothetical_pnl, 2)
    })

    # Save to both paths
    for path in ["scratch/htf_filter_impact.csv", "htf_filter_impact.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['timestamp', 'setup', 'regime', 'signal', 'hypothetical_entry', 'hypothetical_outcome', 'hypothetical_pnl'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


def write_setup_contribution_report(trades: List[dict]):
    by_setup = defaultdict(list)
    for t in trades:
        by_setup[t.get('setup', 'UNKNOWN')].append(t)
        
    total_pnl = sum(t['pnl'] for t in trades)
    
    rows = []
    for setup, s_trades in by_setup.items():
        n = len(s_trades)
        net_pnl = sum(t['pnl'] for t in s_trades)
        expectancy = net_pnl / n if n > 0 else 0.0
        contrib_pct = (net_pnl / total_pnl * 100) if total_pnl != 0 else 0.0
        
        rows.append({
            'setup': setup,
            'trades': n,
            'pnl': round(net_pnl, 2),
            'expectancy': round(expectancy, 2),
            'contribution_percent': round(contrib_pct, 2)
        })
        
    rows.sort(key=lambda x: x['pnl'], reverse=True)
    
    # Flag setup concentration risk
    for r in rows:
        if r['contribution_percent'] > 50.0:
            print(f"\n  [WARNING] Setup Concentration Risk: Setup '{r['setup']}' contributes {r['contribution_percent']}% of total profit (>50% success criteria threshold)!\n")
            
    for path in ["scratch/setup_contribution_report.csv", "setup_contribution_report.csv"]:
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['setup', 'trades', 'pnl', 'expectancy', 'contribution_percent'])
            w.writeheader()
            w.writerows(rows)
        print(f"  Written: {path}")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN RUNNER
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "=" * 80)
    print("  PHASE 8: MULTI-DAY VALIDATION FRAMEWORK")
    print("=" * 80)

    # Discover available data
    import glob
    scratch_dir = os.path.dirname(__file__)
    pattern = os.path.join(scratch_dir, "candles_*.json")
    found_files = sorted(glob.glob(pattern))

    days_data = []
    for filepath in found_files:
        filename = os.path.basename(filepath)
        date_str = filename.replace("candles_", "").replace(".json", "")
        with open(filepath, 'r') as f:
            candles = json.load(f)
        if not candles:
            continue
        days_data.append({
            'date': date_str,
            'candles': candles,
            'open': candles[0]['open'],
            'close': candles[-1]['close'],
            'high': max(c['high'] for c in candles),
            'low': min(c['low'] for c in candles),
            'range': max(c['high'] for c in candles) - min(c['low'] for c in candles),
            'chg': candles[-1]['close'] - candles[0]['open']
        })

    days_data.sort(key=lambda x: x['date'])

    available = {}
    for i, d in enumerate(days_data):
        date_str = d['date']
        available[date_str] = d['candles']
        
        # Check if already cataloged
        if date_str in DAY_CATALOG:
            continue
            
        # Classify dynamically
        prev_close = days_data[i - 1]['close'] if i > 0 else d['open']
        gap = d['open'] - prev_close
        gap_pct = (gap / prev_close * 100) if prev_close else 0.0
        rng = d['range']
        chg = d['chg']
        chg_pct = (chg / d['open'] * 100) if d['open'] else 0.0

        # Wednesday check
        dt_obj = datetime.strptime(date_str, "%Y%m%d")
        expiry_str = " (Expiry)" if dt_obj.weekday() == 2 else ""

        if rng > 1400:
            cat = 'NEWS'
            label = f"High Volatility News Day{expiry_str} - BN range {rng:.1f} pts"
        elif abs(gap_pct) > 0.5:
            cat = 'GAP_UP' if gap > 0 else 'GAP_DOWN'
            label = f"{cat.replace('_', ' ')} Day{expiry_str} - BN gap {gap:>+8.1f} pts ({gap_pct:>+6.2f}%)"
        elif rng < 600:
            cat = 'RANGE'
            label = f"Range Day{expiry_str} - BN range {rng:.1f} pts consolidation"
        elif abs(chg_pct) > 1.0:
            cat = 'TREND'
            label = f"Trend Day{expiry_str} - BN chg {chg:>+8.1f} pts ({chg_pct:>+6.2f}%)"
        else:
            cat = 'RANGE'
            label = f"Range Day{expiry_str} - BN range {rng:.1f} pts"

        DAY_CATALOG[date_str] = {"category": cat, "label": label}

    for date_str in sorted(available.keys()):
        print(f"  [OK] {date_str} ({DAY_CATALOG[date_str]['category']}: {DAY_CATALOG[date_str]['label']}) -- {len(available[date_str])} candles")

    if not available:
        print("\n  ERROR: No candle files found. Add files and retry.\n")
        sys.exit(1)

    # Coverage check
    cats = defaultdict(int)
    for d in available:
        cats[DAY_CATALOG[d]['category']] += 1
    required = {"TREND": 3, "RANGE": 3, "GAP_UP": 1, "GAP_DOWN": 1, "NEWS": 2}
    total_required = sum(required.values())
    total_available = sum(cats.values())
    print(f"\n  Coverage: {total_available}/{total_required} days available")
    for cat, req in required.items():
        got = cats.get(cat, 0)
        flag = "[OK]" if got >= req else f"[!] need {req - got} more"
        print(f"    {cat}: {got}/{req} {flag}")

    print()

    # Run simulations
    day_results: dict = defaultdict(dict)
    all_trades_before: List[dict] = []
    all_trades_after:  List[dict] = []
    all_evals_after:   List[dict] = []
    all_trades_no_hs:  List[dict] = []

    for date_str, candles in sorted(available.items()):
        label = DAY_CATALOG[date_str]['label']
        print(f"\n{'-'*70}")
        print(f"  DATE: {date_str} | {label}")
        print(f"{'-'*70}")

        for cfg_key, settings in COMPARISON_CONFIGS.items():
            sim = DaySimulator(date_str, candles, cfg_key, {k: v for k, v in settings.items() if k != 'label'})
            sim.run()
            trades = sim.trades

            metrics  = calc_metrics(trades)
            regimes  = calc_regime_breakdown(trades)
            setups   = calc_setup_breakdown(trades)

            day_results[date_str][cfg_key] = {
                'metrics':          metrics,
                'regime_breakdown': regimes,
                'setup_breakdown':  setups,
                'trades':           trades,
            }

            if cfg_key == 'BEFORE': all_trades_before.extend(trades)
            if cfg_key == 'AFTER':
                all_trades_after.extend(trades)
                all_evals_after.extend(sim.analyzer.candle_evaluations)
            if cfg_key == 'AFTER_NO_HS_TOP':
                all_trades_no_hs.extend(trades)

            pf_val = pf_str(metrics['profit_factor'])
            print(
                f"  [{cfg_key}] {metrics['n']}T  {metrics['wins']}W {metrics['losses']}L  "
                f"WR={metrics['win_rate']:.0f}%  PnL={metrics['net_pnl']:+.1f}  "
                f"PF={pf_val}  DD={metrics['max_dd']:.1f}  AvgRR={metrics['avg_rr']:.2f}R"
            )

            # Regime breakdown
            for regime in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']:
                if regime in regimes:
                    r = regimes[regime]
                    print(f"    [{regime}] {r['n']}T  {r['win_rate']:.0f}%WR  {r['net_pnl']:+.1f}pts")

            # Trade list
            for t in sorted(trades, key=lambda x: x['entry_time']):
                mark = "+" if t['pnl'] > 0 else "-"
                print(
                    f"    {mark} {t['entry_time']}  {t['type']:<4}  {t['setup']:<22}  "
                    f"PnL {t['pnl']:>+8.2f}  ({t['reason']:<8})  Regime:{t['regime']}"
                )

    # Build equity curve
    equity_curve = build_equity_curve(all_trades_after)

    # Write all reports
    print(f"\n{'='*70}")
    print("  WRITING REPORTS")
    print(f"{'='*70}")

    os.makedirs(REPORTS_DIR, exist_ok=True)
    write_validation_report(day_results, all_trades_after,
                            os.path.join(REPORTS_DIR, "validation_report.md"))
    write_setup_performance(all_trades_after,
                            os.path.join(REPORTS_DIR, "setup_performance.csv"))
    write_regime_performance(all_trades_after, day_results,
                             os.path.join(REPORTS_DIR, "regime_performance.csv"))
    write_equity_curve(all_trades_before, all_trades_after,
                       os.path.join(REPORTS_DIR, "equity_curve.csv"))
    write_comparison_report(day_results, all_trades_before, all_trades_after,
                            os.path.join(REPORTS_DIR, "comparison_before_after.md"))

    # Generate additional Phase 9 deliverables
    write_trades_csv(all_trades_before, "scratch/before.csv")
    write_trades_csv(all_trades_after, "scratch/after.csv")
    write_setup_performance(all_trades_after, "scratch/setup_metrics.csv")
    write_regime_performance(all_trades_after, day_results, "scratch/regime_metrics.csv")
    write_setup_kill_report(all_trades_after, os.path.join(REPORTS_DIR, "setup_kill_report.md"))

    # Generate Phase 10 deliverables
    write_filter_rejections(all_evals_after)
    write_setup_expectancy(all_trades_after)

    # Generate Phase 11 deliverables
    num_days = len(available)
    write_validation_30d_report(all_trades_before, all_trades_after, all_trades_no_hs, num_days)
    write_adx_filter_impact(all_evals_after, available)
    write_htf_filter_impact(all_evals_after, available)
    write_setup_contribution_report(all_trades_after)

    # Final summary
    m_b = calc_metrics(all_trades_before)
    m_a = calc_metrics(all_trades_after)
    print(f"\n{'='*80}")
    print("  AGGREGATE RESULTS")
    print(f"{'='*80}")
    print(f"  {'Metric':<25} {'BEFORE':>12} {'AFTER':>12} {'DELTA':>12}")
    print(f"  {'-'*25} {'-'*12} {'-'*12} {'-'*12}")
    for key, label in [
        ('n',             'Total Trades'),
        ('win_rate',      'Win Rate (%)'),
        ('net_pnl',       'Net PnL (pts)'),
        ('profit_factor', 'Profit Factor'),
        ('max_dd',        'Max Drawdown'),
        ('avg_rr',        'Average RR'),
    ]:
        vb = m_b.get(key, 0)
        va = m_a.get(key, 0)
        if key == 'profit_factor':
            print(f"  {label:<25} {pf_str(vb):>12} {pf_str(va):>12} {'--':>12}")
        elif isinstance(va, float):
            delta = va - vb
            print(f"  {label:<25} {vb:>12.2f} {va:>12.2f} {delta:>+12.2f}")
        else:
            delta = va - vb
            print(f"  {label:<25} {vb:>12} {va:>12} {delta:>+12}")

    missing_days = [d for d in DAY_CATALOG if d not in available]
    if missing_days:
        print(f"\n  [!]  {len(missing_days)} catalog days missing data:")
        for d in missing_days:
            print(f"      -> scratch/candles_{d}.json  ({DAY_CATALOG[d]['label']})")
        print()


if __name__ == "__main__":
    main()

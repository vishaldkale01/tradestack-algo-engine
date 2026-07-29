import sys, os, json, csv, math
from datetime import datetime, time
from collections import defaultdict

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from scratch.run_multi_day_validation import DaySimulator, DAY_CATALOG, SYMBOL, COMPARISON_CONFIGS, calc_metrics

def main():
    print("Discovering day files...")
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
        days_data.append({'date': date_str, 'candles': candles})

    days_data.sort(key=lambda x: x['date'])
    available = {d['date']: d['candles'] for d in days_data}

    print(f"Loaded {len(available)} days of data.")

    # We will perform the forensic study on the "AFTER_NO_HS_TOP" config's VWAP_BOUNCE trades
    config_key = "AFTER_NO_HS_TOP"
    settings = {k: v for k, v in COMPARISON_CONFIGS[config_key].items() if k != 'label'}
    
    all_trades = []
    all_evals = []

    for date_str, candles in sorted(available.items()):
        sim = DaySimulator(date_str, candles, config_key, settings)
        sim.run()
        all_trades.extend(sim.trades)
        all_evals.extend(sim.analyzer.candle_evaluations)

    vwap_trades = [t for t in all_trades if t.get('setup') == 'VWAP_BOUNCE']
    
    # Map evaluations by timestamp
    evals_by_ts = {}
    for ev in all_evals:
        # timestamp is string "YYYY-MM-DD HH:MM:SS"
        evals_by_ts[(ev['timestamp'], ev['regime'])] = ev

    # Match each trade to its technical context at entry
    forensic_records = []
    mismatches = 0

    for t in vwap_trades:
        ts_str = t['entry_time'] # String format
        regime = t['regime']
        key = (ts_str, regime)
        
        ev = evals_by_ts.get(key)
        if not ev:
            # Try matching only by timestamp
            matches = [e for e in all_evals if e['timestamp'] == ts_str]
            if matches:
                ev = matches[0]
            else:
                mismatches += 1
                continue

        # Extract values
        entry_price = t['entry']
        vwap_val = ev.get('vwap', entry_price)
        ema21_val = ev.get('ema21', entry_price)

        vwap_dist_pct = abs(entry_price - vwap_val) / vwap_val * 100 if vwap_val else 0.0
        ema21_dist_pts = abs(entry_price - ema21_val)

        # HTF Trend Alignment
        # Aligned: CALL & BULLISH, or PUT & BEARISH
        # Opposing: CALL & BEARISH, or PUT & BULLISH
        # Neutral: neutral or sideways
        htf = ev.get('tf15_trend', 'NEUTRAL')
        t_type = t['type']
        
        if htf == 'BULLISH':
            htf_align = 'aligned' if t_type == 'CALL' else 'opposing'
        elif htf == 'BEARISH':
            htf_align = 'aligned' if t_type == 'PUT' else 'opposing'
        else:
            htf_align = 'neutral'

        # Time of day
        dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        entry_time = dt.time()

        record = {
            'date': t['date'],
            'time': entry_time.strftime("%H:%M:%S"),
            'time_obj': entry_time,
            'direction': t_type,
            'regime': regime,
            'adx': ev.get('adx', 0.0),
            'rsi': ev.get('rsi', 0.0),
            'vwap_dist_pct': vwap_dist_pct,
            'ema21_dist_pts': ema21_dist_pts,
            'htf_trend': htf,
            'htf_align': htf_align,
            'dow_bias': ev.get('dow_bias', 'SIDEWAYS'),
            'vol_ratio': ev.get('vol_ratio', 1.0),
            'result': 'WIN' if t['pnl'] > 0 else 'LOSS',
            'pnl': t['pnl']
        }
        forensic_records.append(record)

    print(f"\nMatched {len(forensic_records)} / {len(vwap_trades)} trades (Mismatches: {mismatches})")

    # 1. Regime Breakdown
    print("\n" + "="*80)
    print("  1. REGIME BREAKDOWN")
    print("="*80)
    regimes = ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']
    regime_stats = {}
    for r in regimes:
        r_trades = [rec for rec in forensic_records if rec['regime'] == r]
        stats = get_stats(r_trades)
        regime_stats[r] = stats
        print(f"Regime {r:<12}: Trades={stats['trades']:<3} | WR={stats['wr']:.1f}% | PF={stats['pf_str']:<5} | Exp={stats['expectancy']:.2f} | PnL={stats['pnl']:.2f}")

    # 2. Time Of Day Breakdown
    print("\n" + "="*80)
    print("  2. TIME OF DAY BREAKDOWN")
    print("="*80)
    time_buckets = [
        ("09:15-10:00", time(9,15), time(10,0)),
        ("10:00-11:00", time(10,0), time(11,0)),
        ("11:00-12:00", time(11,0), time(12,0)),
        ("12:00-13:00", time(12,0), time(13,0)),
        ("13:00-14:00", time(13,0), time(14,0)),
        ("14:00-15:30", time(14,0), time(15,30))
    ]
    time_stats = {}
    for label, start, end in time_buckets:
        t_trades = [rec for rec in forensic_records if start <= rec['time_obj'] < end]
        stats = get_stats(t_trades)
        time_stats[label] = stats
        print(f"Time {label:<12}: Trades={stats['trades']:<3} | WR={stats['wr']:.1f}% | PF={stats['pf_str']:<5} | Exp={stats['expectancy']:.2f} | PnL={stats['pnl']:.2f}")

    # 3. ADX Breakdown
    print("\n" + "="*80)
    print("  3. ADX BREAKDOWN")
    print("="*80)
    adx_buckets = [
        ("0-15", lambda x: x < 15),
        ("15-20", lambda x: 15 <= x < 20),
        ("20-25", lambda x: 20 <= x < 25),
        ("25-35", lambda x: 25 <= x < 35),
        ("35+", lambda x: x >= 35)
    ]
    adx_stats = {}
    for label, cond in adx_buckets:
        a_trades = [rec for rec in forensic_records if cond(rec['adx'])]
        stats = get_stats(a_trades)
        adx_stats[label] = stats
        print(f"ADX {label:<12}: Trades={stats['trades']:<3} | WR={stats['wr']:.1f}% | PF={stats['pf_str']:<5} | Exp={stats['expectancy']:.2f} | PnL={stats['pnl']:.2f}")

    # 4. Distance From VWAP Breakdown
    print("\n" + "="*80)
    print("  4. DISTANCE FROM VWAP BREAKDOWN")
    print("="*80)
    vwap_buckets = [
        ("<0.10%", lambda x: x < 0.10),
        ("0.10-0.25%", lambda x: 0.10 <= x < 0.25),
        ("0.25-0.50%", lambda x: 0.25 <= x < 0.50),
        (">0.50%", lambda x: x >= 0.50)
    ]
    vwap_stats = {}
    for label, cond in vwap_buckets:
        v_trades = [rec for rec in forensic_records if cond(rec['vwap_dist_pct'])]
        stats = get_stats(v_trades)
        vwap_stats[label] = stats
        print(f"VWAP Dist {label:<12}: Trades={stats['trades']:<3} | WR={stats['wr']:.1f}% | PF={stats['pf_str']:<5} | Exp={stats['expectancy']:.2f} | PnL={stats['pnl']:.2f}")

    # 5. HTF Trend Alignment Breakdown
    print("\n" + "="*80)
    print("  5. HTF TREND ALIGNMENT BREAKDOWN")
    print("="*80)
    htf_buckets = ['aligned', 'neutral', 'opposing']
    htf_stats = {}
    for label in htf_buckets:
        h_trades = [rec for rec in forensic_records if rec['htf_align'] == label]
        stats = get_stats(h_trades)
        htf_stats[label] = stats
        print(f"HTF {label:<12}: Trades={stats['trades']:<3} | WR={stats['wr']:.1f}% | PF={stats['pf_str']:<5} | Exp={stats['expectancy']:.2f} | PnL={stats['pnl']:.2f}")

    # 6. Recommendation - Candidate Filters
    print("\n" + "="*80)
    print("  6. CANDIDATE FILTERS PERFORMANCE")
    print("="*80)
    # We want to find filters that:
    # 1. Remove >= 60% of losses (total losses = sum(1 for r in records if r['pnl'] <= 0))
    # 2. Preserve >= 70% of winners (total winners = sum(1 for r in records if r['pnl'] > 0))
    
    total_winners = sum(1 for r in forensic_records if r['pnl'] > 0)
    total_losers = sum(1 for r in forensic_records if r['pnl'] <= 0)
    print(f"Total Winners: {total_winners} | Total Losers: {total_losers}")

    candidate_filters = [
        # Regime Filters
        ("Filter: Disable in RANGE & PARABOLIC", lambda r: r['regime'] in ('RANGE', 'PARABOLIC')),
        ("Filter: Disable in RANGE & WEAK_TREND", lambda r: r['regime'] in ('RANGE', 'WEAK_TREND')),
        ("Filter: Disable in RANGE", lambda r: r['regime'] == 'RANGE'),
        # Time Filters
        ("Filter: Block 11:00-14:00 (Mid-day chop)", lambda r: time(11,0) <= r['time_obj'] < time(14,0)),
        ("Filter: Block 12:00-13:00", lambda r: time(12,0) <= r['time_obj'] < time(13,0)),
        ("Filter: Block 10:00-14:00", lambda r: time(10,0) <= r['time_obj'] < time(14,0)),
        # ADX Filters
        ("Filter: Block if ADX < 20", lambda r: r['adx'] < 20),
        ("Filter: Block if ADX < 25", lambda r: r['adx'] < 25),
        ("Filter: Block if ADX >= 35 (Overextended trend)", lambda r: r['adx'] >= 35),
        # VWAP Distance Filters
        ("Filter: Block if Distance from VWAP < 0.10% (Too close)", lambda r: r['vwap_dist_pct'] < 0.10),
        ("Filter: Block if Distance from VWAP >= 0.25% (Overextended pullback)", lambda r: r['vwap_dist_pct'] >= 0.25),
        # HTF Alignment Filters
        ("Filter: Block if HTF Opposing", lambda r: r['htf_align'] == 'opposing'),
        ("Filter: Block if HTF Opposing or Neutral (Require strict alignment)", lambda r: r['htf_align'] in ('opposing', 'neutral')),
        # Combined Filters
        ("Filter: Block if HTF Opposing OR (Distance >= 0.25%)", lambda r: r['htf_align'] == 'opposing' or r['vwap_dist_pct'] >= 0.25),
        ("Filter: Block if HTF Opposing OR (Regime is RANGE)", lambda r: r['htf_align'] == 'opposing' or r['regime'] == 'RANGE'),
        ("Filter: Block if HTF Opposing OR (Mid-day chop 11:00-14:00)", lambda r: r['htf_align'] == 'opposing' or (time(11,0) <= r['time_obj'] < time(14,0))),
        ("Filter: Block if (Distance >= 0.25%) OR (Mid-day chop 11:00-14:00)", lambda r: r['vwap_dist_pct'] >= 0.25 or (time(11,0) <= r['time_obj'] < time(14,0))),
        ("Filter: Block if HTF Opposing OR (Distance >= 0.25%) OR (Regime is RANGE)", lambda r: r['htf_align'] == 'opposing' or r['vwap_dist_pct'] >= 0.25 or r['regime'] == 'RANGE'),
        ("Filter: Block if HTF Opposing OR (Distance >= 0.25%) OR (Mid-day chop 11:00-14:00)", lambda r: r['htf_align'] == 'opposing' or r['vwap_dist_pct'] >= 0.25 or (time(11,0) <= r['time_obj'] < time(14,0))),
    ]

    ranked_filters = []

    for name, block_cond in candidate_filters:
        # Evaluate how many winners and losers this filter blocks
        blocked_winners = sum(1 for r in forensic_records if block_cond(r) and r['pnl'] > 0)
        blocked_losers = sum(1 for r in forensic_records if block_cond(r) and r['pnl'] <= 0)
        
        pct_losers_removed = blocked_losers / total_losers * 100 if total_losers > 0 else 0.0
        pct_winners_preserved = (total_winners - blocked_winners) / total_winners * 100 if total_winners > 0 else 0.0
        
        # Calculate PnL improvement
        pnl_blocked = sum(r['pnl'] for r in forensic_records if block_cond(r))
        new_pnl = sum(r['pnl'] for r in forensic_records if not block_cond(r))
        
        is_candidate = (pct_losers_removed >= 60.0) and (pct_winners_preserved >= 70.0)
        
        ranked_filters.append({
            'name': name,
            'blocked_winners': blocked_winners,
            'blocked_losers': blocked_losers,
            'pct_losers_removed': pct_losers_removed,
            'pct_winners_preserved': pct_winners_preserved,
            'pnl_blocked': pnl_blocked,
            'new_pnl': new_pnl,
            'is_candidate': is_candidate
        })

    # Sort filters by new PnL descending
    ranked_filters.sort(key=lambda x: x['new_pnl'], reverse=True)

    print(f"\nAll Candidate Filters (Ranked by final VWAP_BOUNCE PnL):")
    print(f"{'Filter Description':<65} | {'Losses Removed':<15} | {'Winners Saved':<15} | {'New PnL':<10} | {'Status':<10}")
    print("-"*120)
    for f in ranked_filters:
        status = "CANDIDATE" if f['is_candidate'] else "FAILED"
        print(f"{f['name']:<65} | {f['pct_losers_removed']:>6.1f}% ({f['blocked_losers']}/{total_losers}) | {f['pct_winners_preserved']:>6.1f}% ({total_winners - f['blocked_winners']}/{total_winners}) | {f['new_pnl']:>+9.2f} | {status}")


    # Generate the Markdown Report
    write_forensic_report(forensic_records, regime_stats, time_stats, adx_stats, vwap_stats, htf_stats, ranked_filters)


def get_stats(records: list) -> dict:
    n = len(records)
    if n == 0:
        return {'trades': 0, 'wr': 0.0, 'pf': 0.0, 'pf_str': '0.00', 'expectancy': 0.0, 'pnl': 0.0}
    winners = [r for r in records if r['pnl'] > 0]
    losers = [r for r in records if r['pnl'] <= 0]
    wr = len(winners) / n * 100
    gross_p = sum(r['pnl'] for r in winners)
    gross_l = abs(sum(r['pnl'] for r in losers))
    pf = gross_p / gross_l if gross_l > 0 else (float('inf') if gross_p > 0 else 0.0)
    pf_str_val = "inf" if pf == float('inf') else f"{pf:.2f}"
    exp = sum(r['pnl'] for r in records) / n
    pnl = sum(r['pnl'] for r in records)
    return {
        'trades': n, 'wr': wr, 'pf': pf, 'pf_str': pf_str_val, 'expectancy': exp, 'pnl': pnl
    }


def write_forensic_report(records, regime_stats, time_stats, adx_stats, vwap_stats, htf_stats, ranked_filters):
    path = "VWAP_BOUNCE_FORENSIC_REPORT.md"
    lines = [
        "# VWAP_BOUNCE Forensic Analysis Report\n\n",
        f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  \n",
        "**Objective:** Determine why the `VWAP_BOUNCE` setup is losing points and identify candidate filters to optimize performance.\n\n",
        "## Executive Summary\n\n",
        "Across the 34-day validation run, the `VWAP_BOUNCE` setup produced the following aggregate metrics:\n",
        f"- **Total Trades:** {len(records)}  \n",
        f"- **Net PnL:** {sum(r['pnl'] for r in records):+.2f} pts  \n",
        f"- **Win Rate:** {len([r for r in records if r['pnl'] > 0]) / len(records) * 100:.2f}%  \n",
        f"- **Expectancy:** {sum(r['pnl'] for r in records) / len(records):+.2f} pts per trade  \n\n",
        "---\n\n",
        "## 1. Regime Breakdown\n\n",
        "| Regime | Trades | Win Rate | Profit Factor | Expectancy | Net PnL |\n",
        "|---|---|---|---|---|---|\n"
    ]
    
    for r in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']:
        s = regime_stats[r]
        lines.append(f"| {r} | {s['trades']} | {s['wr']:.1f}% | {s['pf_str']} | {s['expectancy']:+.2f} | {s['pnl']:+.2f} |\n")
        
    lines.append("\n## 2. Time Of Day Breakdown\n\n")
    lines.append("| Time Bucket | Trades | Win Rate | Profit Factor | Expectancy | Net PnL |\n")
    lines.append("|---|---|---|---|---|---|\n")
    for bucket in ["09:15-10:00", "10:00-11:00", "11:00-12:00", "12:00-13:00", "13:00-14:00", "14:00-15:30"]:
        s = time_stats[bucket]
        lines.append(f"| {bucket} | {s['trades']} | {s['wr']:.1f}% | {s['pf_str']} | {s['expectancy']:+.2f} | {s['pnl']:+.2f} |\n")

    lines.append("\n## 3. ADX Breakdown\n\n")
    lines.append("| ADX Bucket | Trades | Win Rate | Profit Factor | Expectancy | Net PnL |\n")
    lines.append("|---|---|---|---|---|---|\n")
    for bucket in ["0-15", "15-20", "20-25", "25-35", "35+"]:
        s = adx_stats[bucket]
        lines.append(f"| {bucket} | {s['trades']} | {s['wr']:.1f}% | {s['pf_str']} | {s['expectancy']:+.2f} | {s['pnl']:+.2f} |\n")

    lines.append("\n## 4. Distance From VWAP Breakdown\n\n")
    lines.append("| Distance Bucket | Trades | Win Rate | Profit Factor | Expectancy | Net PnL |\n")
    lines.append("|---|---|---|---|---|---|\n")
    for bucket in ["<0.10%", "0.10-0.25%", "0.25-0.50%", ">0.50%"]:
        s = vwap_stats[bucket]
        lines.append(f"| {bucket} | {s['trades']} | {s['wr']:.1f}% | {s['pf_str']} | {s['expectancy']:+.2f} | {s['pnl']:+.2f} |\n")

    lines.append("\n## 5. HTF Trend Alignment Breakdown\n\n")
    lines.append("| HTF Alignment | Trades | Win Rate | Profit Factor | Expectancy | Net PnL |\n")
    lines.append("|---|---|---|---|---|---|\n")
    for bucket in ["aligned", "neutral", "opposing"]:
        s = htf_stats[bucket]
        lines.append(f"| {bucket} | {s['trades']} | {s['wr']:.1f}% | {s['pf_str']} | {s['expectancy']:+.2f} | {s['pnl']:+.2f} |\n")

    lines.append("\n## 6. Filter Performance & Recommendations\n\n")
    lines.append("We evaluated several candidate filters to optimize `VWAP_BOUNCE`. The goal is to identify the smallest filter that removes **at least 60% of losses** while preserving **at least 70% of winners**.\n\n")
    
    lines.append("| Filter Description | Losses Removed | Winners Saved | New VWAP_BOUNCE PnL | Status | Rationale |\n")
    lines.append("|---|---|---|---|---|---|\n")
    
    total_winners = len([r for r in records if r['pnl'] > 0])
    total_losers = len([r for r in records if r['pnl'] <= 0])

    for f in ranked_filters:
        status = "**CANDIDATE**" if f['is_candidate'] else "FAILED"
        # Rationale based on status
        if f['is_candidate']:
            rationale = "Successfully meets 60% loss removal and 70% winner preservation criteria"
        elif f['pct_losers_removed'] < 60.0:
            rationale = "Fails to remove 60% of losses"
        elif f['pct_winners_preserved'] < 70.0:
            rationale = "Cuts too many winning trades (< 70% saved)"
        else:
            rationale = "Borderline case"
            
        lines.append(
            f"| {f['name']} | {f['pct_losers_removed']:.1f}% ({f['blocked_losers']}/{total_losers}) | "
            f"{f['pct_winners_preserved']:.1f}% ({total_winners - f['blocked_winners']}/{total_winners}) | "
            f"{f['new_pnl']:+.2f} | {status} | {rationale} |\n"
        )
        
    lines.append("\n\n## Complete Trades Forensic Log\n\n")
    lines.append("| Date | Time | Direction | Regime | ADX | RSI | VWAP Dist | EMA21 Dist | HTF Trend | Dow Bias | Vol Ratio | Result | PnL |\n")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|\n")
    for r in records:
        lines.append(
            f"| {r['date']} | {r['time']} | {r['direction']} | {r['regime']} | {r['adx']:.1f} | {r['rsi']:.1f} | "
            f"{r['vwap_dist_pct']:.3f}% | {r['ema21_dist_pts']:.1f} | {r['htf_trend']} | {r['dow_bias']} | {r['vol_ratio']:.2f}x | "
            f"{r['result']} | {r['pnl']:+.2f} |\n"
        )

    with open(path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f"\nWritten forensic report: {path}")


if __name__ == "__main__":
    main()

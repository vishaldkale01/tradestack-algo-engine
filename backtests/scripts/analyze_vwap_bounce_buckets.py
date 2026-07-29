import sys, os, json, glob, csv
from datetime import datetime, time

sys.path.insert(0, os.path.abspath("./"))

def main():
    scratch_dir = "./scratch"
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

    from scratch.run_multi_day_validation import DaySimulator, COMPARISON_CONFIGS
    config_key = "AFTER"
    settings = {k: v for k, v in COMPARISON_CONFIGS[config_key].items() if k != 'label'}
    
    all_trades = []
    all_evals = []

    for date_str, candles in sorted(available.items()):
        sim = DaySimulator(date_str, candles, config_key, settings)
        sim.run()
        all_trades.extend(sim.trades)
        all_evals.extend(sim.analyzer.candle_evaluations)

    vwap_trades = [t for t in all_trades if t.get('setup') == 'VWAP_BOUNCE']
    
    evals_by_ts = {}
    for ev in all_evals:
        evals_by_ts[(ev['timestamp'], ev['regime'])] = ev

    records = []
    for t in vwap_trades:
        ts_str = t['entry_time']
        regime = t['regime']
        key = (ts_str, regime)
        ev = evals_by_ts.get(key)
        if not ev:
            matches = [e for e in all_evals if e['timestamp'] == ts_str]
            if matches:
                ev = matches[0]
            else:
                continue

        entry_price = t['entry']
        vwap_val = ev.get('vwap', entry_price)
        vwap_dist_pct = abs(entry_price - vwap_val) / vwap_val * 100 if vwap_val else 0.0
        vwap_dist_pts = abs(entry_price - vwap_val)

        htf = ev.get('tf15_trend', 'NEUTRAL')
        t_type = t['type']
        if htf == 'BULLISH':
            htf_align = 'aligned' if t_type == 'CALL' else 'opposing'
        elif htf == 'BEARISH':
            htf_align = 'aligned' if t_type == 'PUT' else 'opposing'
        else:
            htf_align = 'neutral'

        # Group alignment into: aligned vs misaligned
        htf_group = 'aligned' if htf_align == 'aligned' else 'misaligned'

        # Get vol ratio
        vol_ratio = ev.get('vol_ratio', 1.0)
        
        # Get score
        score = t.get('score', ev.get('score_after_filters', 0))

        records.append({
            'date': t['date'],
            'timestamp': ts_str,
            'direction': t_type,
            'regime': regime,
            'adx': ev.get('adx', 0.0),
            'rsi': ev.get('rsi', 0.0),
            'vwap_dist_pct': vwap_dist_pct,
            'vwap_dist_pts': vwap_dist_pts,
            'htf_trend': htf,
            'htf_align': htf_group,
            'vol_ratio': vol_ratio,
            'score': score,
            'pnl': t['pnl'],
            'result': 'WIN' if t['pnl'] > 0 else 'LOSS'
        })

    # Calculations
    print(f"Total VWAP_BOUNCE trades: {len(records)}")

    # Helper function to compute stats
    def get_stats(recs):
        total = len(recs)
        if total == 0:
            return 0, 0, 0.0, 0.0
        wins = sum(1 for r in recs if r['pnl'] > 0)
        losses = total - wins
        wr = wins / total * 100
        pnl = sum(r['pnl'] for r in recs)
        return total, wins, wr, pnl

    # 1. Win rate by regime
    regimes = ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']
    regime_results = []
    for r in regimes:
        sub = [rec for rec in records if rec['regime'] == r]
        t_cnt, w_cnt, wr, pnl = get_stats(sub)
        regime_results.append({
            'Category': 'Regime',
            'Bucket': r,
            'Total Trades': t_cnt,
            'Wins': w_cnt,
            'Win Rate (%)': f"{wr:.2f}%",
            'Net PnL': f"{pnl:+.2f}"
        })

    # 2. Win rate by HTF alignment
    alignments = ['aligned', 'misaligned']
    align_results = []
    for a in alignments:
        sub = [rec for rec in records if rec['htf_align'] == a]
        t_cnt, w_cnt, wr, pnl = get_stats(sub)
        align_results.append({
            'Category': 'HTF Alignment',
            'Bucket': a,
            'Total Trades': t_cnt,
            'Wins': w_cnt,
            'Win Rate (%)': f"{wr:.2f}%",
            'Net PnL': f"{pnl:+.2f}"
        })

    # 3. Win rate by volume ratio buckets
    # <1.0, 1.0-1.2, 1.2-1.5, >1.5
    vol_buckets = [
        ('<1.0', lambda x: x < 1.0),
        ('1.0-1.2', lambda x: 1.0 <= x <= 1.2),
        ('1.2-1.5', lambda x: 1.2 < x <= 1.5),
        ('>1.5', lambda x: x > 1.5)
    ]
    vol_results = []
    for label, cond in vol_buckets:
        sub = [rec for rec in records if cond(rec['vol_ratio'])]
        t_cnt, w_cnt, wr, pnl = get_stats(sub)
        vol_results.append({
            'Category': 'Volume Ratio',
            'Bucket': label,
            'Total Trades': t_cnt,
            'Wins': w_cnt,
            'Win Rate (%)': f"{wr:.2f}%",
            'Net PnL': f"{pnl:+.2f}"
        })

    # 4. Win rate by ADX buckets
    # <20, 20-25, 25-35, >35
    adx_buckets = [
        ('<20', lambda x: x < 20),
        ('20-25', lambda x: 20 <= x <= 25),
        ('25-35', lambda x: 25 < x <= 35),
        ('>35', lambda x: x > 35)
    ]
    adx_results = []
    for label, cond in adx_buckets:
        sub = [rec for rec in records if cond(rec['adx'])]
        t_cnt, w_cnt, wr, pnl = get_stats(sub)
        adx_results.append({
            'Category': 'ADX',
            'Bucket': label,
            'Total Trades': t_cnt,
            'Wins': w_cnt,
            'Win Rate (%)': f"{wr:.2f}%",
            'Net PnL': f"{pnl:+.2f}"
        })

    # 5. Average distance from VWAP at entry
    avg_dist_pct = sum(r['vwap_dist_pct'] for r in records) / len(records) if records else 0.0
    avg_dist_pts = sum(r['vwap_dist_pts'] for r in records) / len(records) if records else 0.0
    print(f"Average distance from VWAP (pct): {avg_dist_pct:.4f}%")
    print(f"Average distance from VWAP (pts): {avg_dist_pts:.2f}")

    # Write to CSV
    csv_path = "./vwap_bounce_bucket_analysis.csv"
    fieldnames = ['Category', 'Bucket', 'Total Trades', 'Wins', 'Win Rate (%)', 'Net PnL']
    with open(csv_path, 'w', newline='') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        for r in regime_results: writer.writerow(r)
        for r in align_results: writer.writerow(r)
        for r in vol_results: writer.writerow(r)
        for r in adx_results: writer.writerow(r)

    print(f"Written to {csv_path}")

    # Display results
    print("\nRegime Results:")
    for r in regime_results: print(r)
    print("\nHTF Alignment Results:")
    for r in align_results: print(r)
    print("\nVolume Ratio Results:")
    for r in vol_results: print(r)
    print("\nADX Results:")
    for r in adx_results: print(r)

if __name__ == "__main__":
    main()

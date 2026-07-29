import sys, os, csv
from datetime import datetime, time

def main():
    report_path = "./VWAP_BOUNCE_FORENSIC_REPORT.md"
    if not os.path.exists(report_path):
        print(f"Error: {report_path} not found!")
        return

    with open(report_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # Find the markdown table after "Complete Trades Forensic Log"
    log_section = content.split("## Complete Trades Forensic Log")
    if len(log_section) < 2:
        print("Error: Log section not found in report!")
        return

    table_lines = log_section[1].strip().split('\n')
    records = []
    
    # Parse table lines
    for line in table_lines:
        if not line.strip().startswith('|'):
            continue
        parts = [p.strip() for p in line.split('|')][1:-1]
        if not parts or parts[0] == 'Date' or parts[0].startswith('---'):
            continue

        # Columns: Date | Time | Direction | Regime | ADX | RSI | VWAP Dist | EMA21 Dist | HTF Trend | Dow Bias | Vol Ratio | Result | PnL
        date_str = parts[0]
        time_str = parts[1]
        direction = parts[2]
        regime = parts[3]
        adx = float(parts[4])
        rsi = float(parts[5])
        vwap_dist = float(parts[6].replace('%', ''))
        ema21_dist = float(parts[7])
        htf_trend = parts[8]
        dow_bias = parts[9]
        vol_ratio = float(parts[10].replace('x', ''))
        result = parts[11]
        pnl = float(parts[12])

        # Compute HTF alignment
        if htf_trend == 'BULLISH':
            htf_align = 'aligned' if direction == 'CALL' else 'opposing'
        elif htf_trend == 'BEARISH':
            htf_align = 'aligned' if direction == 'PUT' else 'opposing'
        else:
            htf_align = 'neutral'

        # Group alignment into: aligned vs misaligned
        htf_group = 'aligned' if htf_align == 'aligned' else 'misaligned'

        records.append({
            'date': date_str,
            'direction': direction,
            'regime': regime,
            'adx': adx,
            'rsi': rsi,
            'vwap_dist_pct': vwap_dist,
            'htf_trend': htf_trend,
            'htf_align': htf_group,
            'vol_ratio': vol_ratio,
            'pnl': pnl,
            'result': result
        })

    # Calculations
    total_trades = len(records)
    print(f"Total VWAP_BOUNCE trades: {total_trades}")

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
    avg_dist_pct = sum(r['vwap_dist_pct'] for r in records) / total_trades if total_trades else 0.0
    print(f"Average distance from VWAP (pct): {avg_dist_pct:.4f}%")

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

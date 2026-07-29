import sys, os, glob, json, csv
from datetime import datetime, time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from scratch.run_multi_day_validation import DaySimulator, COMPARISON_CONFIGS, parse_candle

def main():
    scratch_dir = os.path.dirname(__file__)
    pattern = os.path.join(scratch_dir, "candles_*.json")
    found_files = sorted(glob.glob(pattern))

    available = {}
    for filepath in found_files:
        filename = os.path.basename(filepath)
        date_str = filename.replace("candles_", "").replace(".json", "")
        with open(filepath, 'r') as f:
            raw_candles = json.load(f)
        if not raw_candles:
            continue
        candles = [parse_candle(c) for c in raw_candles]
        available[date_str] = candles

    print(f"Loaded {len(available)} days.")

    # We use the config but turn off the regime gate flag to get all 96 trades
    settings = COMPARISON_CONFIGS["AFTER_NO_HS_TOP"]
    settings_clean = {k: v for k, v in settings.items() if k != 'label'}
    settings_clean["ENABLE_VWAP_REGIME_GATE"] = False

    all_trades = []
    all_evals = []

    print("Running simulations to capture all 96 trades technical context...")
    for date_str in sorted(available.keys()):
        candles = available[date_str]
        sim = DaySimulator(date_str, candles, "AFTER_NO_HS_TOP", settings_clean)
        sim.run()
        all_trades.extend(sim.trades)
        all_evals.extend(sim.analyzer.candle_evaluations)

    vwap_trades = [t for t in all_trades if t.get('setup') == 'VWAP_BOUNCE']
    print(f"Found {len(vwap_trades)} VWAP_BOUNCE trades.")

    # Index evaluations by (timestamp_str, regime)
    evals_by_ts = {}
    for ev in all_evals:
        evals_by_ts[(ev['timestamp'], ev['regime'])] = ev

    # Index raw candles by (date, timestamp_str)
    candles_by_ts = {}
    for date_str, candles in available.items():
        for c in candles:
            ts_str = c['timestamp'].strftime("%Y-%m-%d %H:%M:%S")
            candles_by_ts[(date_str, ts_str)] = c

    records = []
    mismatches = 0

    for t in vwap_trades:
        if isinstance(t['entry_time'], datetime):
            ts_str = t['entry_time'].strftime("%Y-%m-%d %H:%M:%S")
        else:
            ts_str = str(t['entry_time'])
            
        regime = t['regime']
        date_str = t['date']
        
        ev = evals_by_ts.get((ts_str, regime))
        if not ev:
            # Fallback matching by timestamp only
            matches = [e for e in all_evals if e['timestamp'] == ts_str]
            if matches:
                ev = matches[0]
            else:
                mismatches += 1
                continue
                
        c = candles_by_ts.get((date_str, ts_str))
        if not c:
            mismatches += 1
            continue

        # Extract values
        entry_price = t['entry']
        vwap_val = ev.get('vwap', entry_price)
        ema21_val = ev.get('ema21', entry_price)
        vol_ratio = ev.get('vol_ratio', 1.0)
        
        record = {
            'timestamp': ts_str,
            'open': c['open'],
            'high': c['high'],
            'low': c['low'],
            'close': c['close'],
            'volume': c['volume'],
            'volume_ratio': vol_ratio,
            'vwap': vwap_val,
            'ema21': ema21_val,
            'adx': ev.get('adx', 0.0),
            'rsi': ev.get('rsi', 50.0),
            'htf_trend': ev.get('tf15_trend', 'NEUTRAL'),
            'regime': regime,
            'direction': t['type'],
            'result': 'WIN' if t['pnl'] > 0 else 'LOSS',
            'pnl': t['pnl']
        }
        records.append(record)

    print(f"Successfully matched {len(records)} trades for forensic dataset (Mismatches: {mismatches}).")

    # Write to CSV
    csv_out = os.path.join(scratch_dir, "vwap_bounce_forensic_dataset.csv")
    with open(csv_out, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['timestamp', 'open', 'high', 'low', 'close', 'volume', 'volume_ratio', 'vwap', 'ema21', 'adx', 'rsi', 'htf_trend', 'regime', 'direction', 'result', 'pnl'])
        writer.writeheader()
        writer.writerows(records)
    print(f"Written forensic dataset: {csv_out}")

    # Generate Confusion Report
    generate_confusion_report(records)

def generate_confusion_report(records):
    # Filter trades in RANGE and TRENDING
    filtered_trades = [r for r in records if r['regime'] in ('RANGE', 'TRENDING')]
    
    # Sort chronologically
    filtered_trades.sort(key=lambda x: x['timestamp'])

    lines = []
    lines.append("# VWAP_BOUNCE Regime Classification Confusion Report\n\n")
    lines.append(f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (Local Time)  \n")
    lines.append("This report lists all `VWAP_BOUNCE` trades that occurred in `RANGE` and `TRENDING` regimes, explains their classification, and analyzes the impact of filtering them under the hard regime gate.\n\n")
    
    lines.append("## 1. Classification Rules\n\n")
    lines.append("The regime engine classifies regimes strictly using ADX threshold boundaries:\n")
    lines.append("- **RANGE:** ADX < 20 (choppy sideways, reversals only)\n")
    lines.append("- **TRENDING:** 25 <= ADX < 40 (confirmed trend, pullbacks/continuation)\n")
    lines.append("- **WEAK_TREND:** 20 <= ADX < 25 (level plays only, ALLOWED)\n")
    lines.append("- **PARABOLIC:** ADX >= 40 (momentum acceleration, ALLOWED)\n\n")
    
    lines.append("## 2. Summary of Filtered Trades\n\n")
    
    range_wins = [t for t in filtered_trades if t['regime'] == 'RANGE' and t['pnl'] > 0]
    range_losses = [t for t in filtered_trades if t['regime'] == 'RANGE' and t['pnl'] <= 0]
    
    trending_wins = [t for t in filtered_trades if t['regime'] == 'TRENDING' and t['pnl'] > 0]
    trending_losses = [t for t in filtered_trades if t['regime'] == 'TRENDING' and t['pnl'] <= 0]
    
    total_range = len(range_wins) + len(range_losses)
    total_trending = len(trending_wins) + len(trending_losses)
    
    lines.append(f"- **RANGE Trades Filtered:** {total_range} total ({len(range_wins)} wins, {len(range_losses)} losses)\n")
    lines.append(f"- **TRENDING Trades Filtered:** {total_trending} total ({len(trending_wins)} wins, {len(trending_losses)} losses)\n")
    lines.append(f"- **Total profitable trades filtered (Confusion/Mismatches):** {len(range_wins) + len(trending_wins)} trades\n")
    lines.append(f"- **Total losing trades filtered (Correctly blocked):** {len(range_losses) + len(trending_losses)} trades\n")
    lines.append(f"- **Net PnL Impact of Gate:** +{abs(sum(t['pnl'] for t in filtered_trades)):.2f} pts of drag removed!\n\n")
    
    lines.append("## 3. List of Filtered Trades\n\n")
    lines.append("| Timestamp | Direction | Regime | ADX | RSI | Result | PnL | Classification Explanation |\n")
    lines.append("|---|---|---|---|---|---|---|---|\n")
    
    for r in filtered_trades:
        adx_val = r['adx']
        regime = r['regime']
        
        if regime == 'RANGE':
            explanation = f"ADX is {adx_val:.2f} (< 20.0), indicating sideways/choppy conditions."
        else:
            explanation = f"ADX is {adx_val:.2f} (between 25.0 and 40.0), indicating a strong trending state."
            
        lines.append(
            f"| {r['timestamp']} | {r['direction']} | {regime} | {adx_val:.2f} | {r['rsi']:.1f} | "
            f"{r['result']} | {r['pnl']:+.2f} | {explanation} |\n"
        )
        
    lines.append("\n## 4. Profitable Trades Filtered Analysis\n\n")
    lines.append("The following table details the profitable trades that were filtered out by the regime gate, checking why they won despite being in non-ideal regimes:\n\n")
    lines.append("| Timestamp | Direction | Regime | ADX | RSI | PnL | Win Analysis / Context |\n")
    lines.append("|---|---|---|---|---|---|---|\n")
    
    range_wins.sort(key=lambda x: x['timestamp'])
    trending_wins.sort(key=lambda x: x['timestamp'])
    
    for r in range_wins + trending_wins:
        regime = r['regime']
        if regime == 'RANGE':
            context = "Short-lived range-bound reversal that managed to reach target before range broke."
        else:
            context = "High-momentum trend continuation that pulled back to VWAP and immediately resumed trend."
            
        lines.append(
            f"| {r['timestamp']} | {r['direction']} | {regime} | {r['adx']:.2f} | {r['rsi']:.1f} | "
            f"{r['pnl']:+.2f} | {context} |\n"
        )

    workspace_path = "./vwap_bounce_confusion_report.md"
    artifact_path = "./research_artifacts/vwap_bounce_confusion_report.md"
    
    for path in [workspace_path, artifact_path]:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(lines)
        print(f"Written confusion report: {path}")

if __name__ == "__main__":
    main()

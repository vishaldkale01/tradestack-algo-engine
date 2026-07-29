import sys, os, json, glob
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
        ema21_val = ev.get('ema21', entry_price)
        vwap_dist_pct = abs(entry_price - vwap_val) / vwap_val * 100 if vwap_val else 0.0
        ema21_dist_pts = abs(entry_price - ema21_val)

        htf = ev.get('tf15_trend', 'NEUTRAL')
        t_type = t['type']
        if htf == 'BULLISH':
            htf_align = 'aligned' if t_type == 'CALL' else 'opposing'
        elif htf == 'BEARISH':
            htf_align = 'aligned' if t_type == 'PUT' else 'opposing'
        else:
            htf_align = 'neutral'

        dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        entry_time = dt.time()

        record = {
            'date': t['date'],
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
            'result': 'WIN' if t['pnl'] > 0 else 'LOSS',
            'pnl': t['pnl']
        }
        records.append(record)

    total_winners = sum(1 for r in records if r['pnl'] > 0)
    total_losers = sum(1 for r in records if r['pnl'] <= 0)
    total_pnl = sum(r['pnl'] for r in records)

    print(f"Loaded {len(records)} trades: {total_winners} Winners, {total_losers} Losers, Net PnL {total_pnl:.2f}")

    # Generate component condition list
    # We want to test OR/AND combinations of simple primitives.
    primitives = []
    
    # Time primitives
    primitives.append(("time < 10:00", lambda r: r['time_obj'] < time(10, 0)))
    primitives.append(("time < 10:30", lambda r: r['time_obj'] < time(10, 30)))
    primitives.append(("time < 11:00", lambda r: r['time_obj'] < time(11, 0)))
    
    # Regime primitives
    primitives.append(("regime == RANGE", lambda r: r['regime'] == 'RANGE'))
    primitives.append(("regime == TRENDING", lambda r: r['regime'] == 'TRENDING'))
    primitives.append(("regime in (RANGE, TRENDING)", lambda r: r['regime'] in ('RANGE', 'TRENDING')))
    
    # HTF primitives
    primitives.append(("htf == opposing", lambda r: r['htf_align'] == 'opposing'))
    primitives.append(("htf in (opposing, neutral)", lambda r: r['htf_align'] in ('opposing', 'neutral')))
    
    # ADX primitives
    for adx_val in [15, 20, 25, 30, 35]:
        primitives.append((f"adx < {adx_val}", lambda r, val=adx_val: r['adx'] < val))
        primitives.append((f"adx >= {adx_val}", lambda r, val=adx_val: r['adx'] >= val))
        
    # EMA21 primitives
    for ema_val in [30, 45, 60, 80, 100]:
        primitives.append((f"ema21_dist > {ema_val}", lambda r, val=ema_val: r['ema21_dist_pts'] > val))
        
    # RSI primitives
    for rsi_l in [30, 32, 34, 36, 38]:
        for rsi_h in [50, 52, 54, 56, 58, 60]:
            if rsi_l < rsi_h:
                primitives.append((f"rsi not in [{rsi_l}, {rsi_h}]", lambda r, rl=rsi_l, rh=rsi_h: not (rl <= r['rsi'] <= rh)))

    candidates = []

    # 1. Evaluate single primitives
    for name, cond in primitives:
        evaluate(name, cond, records, total_winners, total_losers, total_pnl, candidates)

    # 2. Evaluate 2-way OR combinations
    for i in range(len(primitives)):
        for j in range(i+1, len(primitives)):
            n1, c1 = primitives[i]
            n2, c2 = primitives[j]
            # Skip if they refer to the same feature type
            f1 = n1.split(' ')[0]
            f2 = n2.split(' ')[0]
            if f1 == f2: continue
            
            name = f"({n1}) OR ({n2})"
            cond = lambda r, c1=c1, c2=c2: c1(r) or c2(r)
            evaluate(name, cond, records, total_winners, total_losers, total_pnl, candidates)

    # 3. Evaluate 3-way OR combinations of select strong primitives to keep search space reasonable
    # Let's select primitives that have individual loss removal >= 15% and winner preservation >= 65%
    strong_primitives = []
    for name, cond in primitives:
        blocked_w = sum(1 for r in records if cond(r) and r['pnl'] > 0)
        blocked_l = sum(1 for r in records if cond(r) and r['pnl'] <= 0)
        pct_l = blocked_l / total_losers * 100
        pct_w_pres = (total_winners - blocked_w) / total_winners * 100
        if pct_l >= 15.0 and pct_w_pres >= 65.0:
            strong_primitives.append((name, cond))
            
    print(f"Selected {len(strong_primitives)} strong primitives for 3-way combinations.")
    
    for i in range(len(strong_primitives)):
        for j in range(i+1, len(strong_primitives)):
            for k in range(j+1, len(strong_primitives)):
                n1, c1 = strong_primitives[i]
                n2, c2 = strong_primitives[j]
                n3, c3 = strong_primitives[k]
                
                # Ensure they are from different feature types
                f1 = n1.split(' ')[0]
                f2 = n2.split(' ')[0]
                f3 = n3.split(' ')[0]
                if len(set([f1, f2, f3])) < 3: continue
                
                name = f"({n1}) OR ({n2}) OR ({n3})"
                cond = lambda r, c1=c1, c2=c2, c3=c3: c1(r) or c2(r) or c3(r)
                evaluate(name, cond, records, total_winners, total_losers, total_pnl, candidates)

    # Sort candidates by new PnL
    candidates.sort(key=lambda x: x['new_pnl'], reverse=True)
    
    valid = [c for c in candidates if c['is_candidate']]
    print(f"\nFound {len(valid)} candidates meeting strict 60/70 criteria:")
    print(f"{'Filter Description':<80} | {'Losses Removed':<15} | {'Winners Saved':<15} | {'New PnL':<10}")
    print("-"*135)
    for v in valid[:20]:
        print(f"{v['name']:<80} | {v['pct_losers_removed']:>6.1f}% ({v['blocked_losers']}/{total_losers}) | {v['pct_winners_preserved']:>6.1f}% ({total_winners - v['blocked_winners']}/{total_winners}) | {v['new_pnl']:>+9.2f}")

    if not valid:
        print("Still no filters met the strict 60/70 criteria. Let's see the top 15 closest filters by PnL:")
        for c in candidates[:15]:
            print(f"{c['name']:<80} | {c['pct_losers_removed']:>6.1f}% ({c['blocked_losers']}/{total_losers}) | {c['pct_winners_preserved']:>6.1f}% ({total_winners - c['blocked_winners']}/{total_winners}) | {c['new_pnl']:>+9.2f}")

def evaluate(name, cond, records, total_winners, total_losers, total_pnl, candidates):
    blocked_winners = sum(1 for r in records if cond(r) and r['pnl'] > 0)
    blocked_losers = sum(1 for r in records if cond(r) and r['pnl'] <= 0)
    
    pct_losers_removed = blocked_losers / total_losers * 100 if total_losers > 0 else 0.0
    pct_winners_preserved = (total_winners - blocked_winners) / total_winners * 100 if total_winners > 0 else 0.0
    
    pnl_blocked = sum(r['pnl'] for r in records if cond(r))
    new_pnl = total_pnl - pnl_blocked
    
    is_candidate = (pct_losers_removed >= 60.0) and (pct_winners_preserved >= 70.0)
    
    candidates.append({
        'name': name,
        'blocked_winners': blocked_winners,
        'blocked_losers': blocked_losers,
        'pct_losers_removed': pct_losers_removed,
        'pct_winners_preserved': pct_winners_preserved,
        'pnl_blocked': pnl_blocked,
        'new_pnl': new_pnl,
        'is_candidate': is_candidate
    })

if __name__ == "__main__":
    main()

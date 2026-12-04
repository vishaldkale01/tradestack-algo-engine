"""Read-only chart comparison, with JSON intermediates and a Markdown report."""
import bisect
import collections
import csv
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'scratch/reports/forensic_2026_09_30'
SOURCE = Path(os.getenv('CHART_CSV_PATH', 'chart.csv'))


def main():
    raw = list(csv.reader(SOURCE.open(encoding='utf-8-sig')))
    # Positional parsing is intentional: columns C and E have identical headers.
    points = sorted((datetime.fromisoformat(row[0]), float(row[2])) for row in raw[1:] if row[2] and '09:15:00' <= row[0][11:] <= '15:30:00')
    times = [x[0] for x in points]
    assert len(set(times)) == len(times), 'Ambiguous regular-session timestamps'
    def before(when):
        i = bisect.bisect_right(times, when)-1
        if i < 0 or (when-times[i]).total_seconds() > 61:
            return None
        return {'time': str(times[i]), 'price': points[i][1], 'age_seconds': (when-times[i]).total_seconds()}
    trades = [t for t in json.loads((OUT/'reconciled_trades.json').read_text(encoding='utf-8')) if t['date']=='2026-09-30']
    comparisons = []
    for t in trades:
        start, end = datetime.fromisoformat(t['entry_time']), datetime.fromisoformat(t['exit_time'])
        a, b = before(start), before(end)
        sign = 1 if t['direction']=='CALL' else -1
        samples = [v for tm,v in points if start<=tm<=end]
        comparisons.append({'id':t['id'],'entry':t['entry_time'],'direction':t['direction'],'setup':t['signal'].get('setup'),
            'recorded_pnl':t['logged_pnl'],'exit_price_source':t['exit_quote_source'], 'app_entry_index':t['entry_index'],
            'chart_entry':a,'chart_exit':b,'entry_difference':round(a['price']-t['entry_index'],2) if a else None,
            'direction_adjusted_index_change':round(sign*(b['price']-a['price']),2) if a and b else None,
            'sampled_min':min(samples) if samples else None,'sampled_max':max(samples) if samples else None,
            'stop':t['risk_params']['initial_sl'],'target':t['risk_params']['target']})
    day = next(d for d in json.loads((OUT/'log_evidence.json').read_text(encoding='utf-8')) if d['date']=='2026-09-30')
    candidate_comparisons = []
    for c in day['candidates']:
        at = datetime.fromisoformat(c['time']); base=before(at)
        out={'time':c['time'],'direction':c['direction'],'setup':c['setup'],'confidence':c['confidence'],
             'outcome':c['outcome'],'rejection':c.get('rejection'),'chart_at_signal':base,'log_line':c['line']}
        if out['outcome']=='UNRESOLVED':
            active=[t for t in trades if datetime.fromisoformat(t['entry_time'])<=at<=datetime.fromisoformat(t['exit_time'])]
            if active:
                out['outcome']='ACTIVE_POSITION (inferred)'
                out['active_trade_id']=active[0]['id']
        sign=1 if c['direction']=='BUY_CALL' else -1
        for minutes in (5,15):
            later=before(at+timedelta(minutes=minutes))
            out[f'index_move_{minutes}m']=round(sign*(later['price']-base['price']),2) if base and later else None
        candidate_comparisons.append(out)
    docs=[]; seen=set()
    for file in OUT.glob('mongo_*_signals.jsonl'):
        for line in file.open(encoding='utf-8'):
            doc=json.loads(line)
            if doc['_id'] in seen or not doc.get('timestamp','').startswith('2026-09-30'):continue
            seen.add(doc['_id']);docs.append(doc)
    # Match source candle minute to chart's minute-end sample. This is an ex-post
    # same-minute comparison, not data guaranteed available at the signal instant.
    minute_map={tm.replace(second=0,microsecond=0):value for tm,value in points}
    signal_rows=[]
    for doc in docs:
        candle=doc.get('candle') or {}; stamp=candle.get('timestamp'); value=None
        if stamp:
            tm=datetime.fromisoformat(stamp).replace(tzinfo=None,second=0,microsecond=0)
            value=minute_map.get(tm)
        close=candle.get('close')
        signal_rows.append({'id':doc['_id'],'record_time':doc.get('timestamp'),'candle_time':stamp,
            'signal':(doc.get('signal_data') or {}).get('signal'),'setup':(doc.get('signal_data') or {}).get('setup'),
            'app_candle_close':close,'chart_minute_sample':value,
            'difference':round(close-value,2) if isinstance(close,(int,float)) and value is not None else None})
    deltas=[abs(r['difference']) for r in signal_rows if r['difference'] is not None]
    stats={'csv_rows':len(raw)-1,'regular_samples':len(points),'start':str(times[0]),'end':str(times[-1]),
        'source_sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),'persisted_signals':len(docs),
        'signal_types':dict(collections.Counter(r['signal'] for r in signal_rows)),
        'matched_signal_rows':len(deltas),'median_abs_close_difference':statistics.median(deltas) if deltas else None,
        'max_abs_close_difference':max(deltas) if deltas else None,
        'candidate_outcomes':dict(collections.Counter(c['outcome'] for c in candidate_comparisons))}
    (OUT/'chart_comparison.json').write_text(json.dumps({'coverage':stats,'trades':comparisons,'candidates':candidate_comparisons,'persisted_signal_comparisons':signal_rows},indent=2),encoding='utf-8')
    lines=['# Chart versus September 30 signals and trades','',
        'Source: user-supplied chart.csv, interpreted as IST because its prices align with the application at the same wall-clock times. Source preserved unchanged.',
        '',f'The CSV has {len(raw)-1} rows. Column C supplies {len(points)} regular-session one-minute price samples from {times[0]} to {times[-1]}. Column B is pre-open, D indicative close, E closing series. C and E share the same header and must not be merged. No option prices, OHLC extremes, volume or indicators are supplied.',
        '',f'Compared all {len(docs):,} exported signal documents dated September 30, all 55 logged directional candidates and all nine distinct trades. Signal documents include repeated evaluations and neutral signals; they are not independent trade opportunities.',
        '',f'{len(deltas):,} signal documents have a matching chart candle minute. Median absolute candle-close difference: {stats["median_abs_close_difference"]:.2f} index points; maximum {stats["max_abs_close_difference"]:.2f}. Same-minute comparison is retrospective; differences may reflect quote timing or candle construction. It does not validate all indicator calculations.',
        '', '## All trades', '',
        'Prices below are latest chart samples at or before the entry/exit, with a maximum 61-second age. They are not exact fills or stop-trigger ticks. Positive directional movement supports the chosen option direction; negative opposes it.', '',
        '| Entry IST | Direction / setup | Chart at entry | Chart before exit | Directional move, points | Recorded option P&L |',
        '|---|---|---:|---:|---:|---:|']
    for c in comparisons:
        pnl='Unknown (stored 0)' if c['exit_price_source']=='ENTRY_FALLBACK' else f'{c["recorded_pnl"]:.2f}'
        lines.append(f'| {c["entry"][11:19]} | {c["direction"]} / {c["setup"]} | {c["chart_entry"]["price"]:.2f} | {c["chart_exit"]["price"]:.2f} | {c["direction_adjusted_index_change"]:.2f} | {pnl} |')
    lines += ['', '## Losing-trade interpretation', '',
        '- 09:34 PUT: chart rose 67.55 points between the sampled entry and pre-exit observations. This supports the failed bearish-reversal interpretation.',
        '- 10:15 CALL: chart fell 26.30 points. The extended-entry/pullback interpretation is consistent with the chart. Sparse samples do not show the precise stop touch.',
        '- 14:19 CALL: chart fell 21.90 points. The attempted bullish reversal failed over the holding interval.',
        '- 14:56 PUT: chart rose 37.45 points. The rebound went against the bearish position.',
        '- The 11:34 and 14:40 PUTs stored as zero also have adverse sampled index moves; their option losses cannot be calculated from an index chart. The 09:45 CALL has favorable sampled movement, but its actual option result remains unknown.',
        '- All nine app entry index values are within 4.20 points of the latest chart sample. This supports time alignment and index pricing at entry; it does not validate option premiums.',
        '- Minute samples omit intraminute extremes. Failure to see a stop level in this file does not prove a false stop or bad execution.',
        '', '## Every logged directional candidate', '',
        'Of 55 directional candidates (34 CALL, 21 PUT), nine entered, 30 were rejected for spread, three for cooldown, and 13 occurred during an existing position. The last classification is inferred from trade lifecycle intervals and the engine active-position guard; it resolves the earlier UNRESOLVED extraction label.',
        '', 'In hindsight, 3/9 entered signals had favorable five-minute index movement and 2/9 favorable fifteen-minute movement. Among the 33 rejected signals, 16/33 were favorable at five minutes and 21/33 at fifteen minutes. These observations do not establish that removing the spread filter improves returns: execution cost, option prices, intraminute stops and overlapping positions are absent.',
        '', 'The five- and fifteen-minute changes are hindsight index diagnostics from sampled prices, not option returns or a backtest. Candidates cannot be summed as attainable profit.', '',
        '| Time IST | Signal | Setup | Confidence | Engine outcome | +5m directional points | +15m directional points |',
        '|---|---|---|---:|---|---:|---:|']
    for c in candidate_comparisons:
        lines.append(f'| {c["time"][11:]} | {c["direction"]} | {c["setup"]} | {c["confidence"]} | {c.get("rejection") or c["outcome"]} | {c["index_move_5m"]} | {c["index_move_15m"]} |')
    lines += ['', '## Limits', '',
        'The chart has no independent EMA/RSI/ADX/ATR values, one-minute OHLC or prior-day warm-up. Recalculating the app indicators exactly from these samples would not be valid. Coverage ends before the full 15:30 session; post-15:20 indicative/closing values are separate series. The supplied source cannot repair missing option ticks, verify option fills or establish true net P&L.',
        '', '[Full numerical comparison, including every exported signal](chart_comparison.json)',
        '', '[Original trade investigation](TODAY_LOSSES.md)']
    (OUT/'CHART_COMPARISON.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps(stats,indent=2))


if __name__=='__main__':main()

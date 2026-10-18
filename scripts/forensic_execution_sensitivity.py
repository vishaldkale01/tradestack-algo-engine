"""Read-only fixed-schedule quote sensitivity, NOT a strategy backtest.

Uses only the derived recorder projection, never production writes or orders.
No quote extrapolation: require positive touch, sufficient quantity and age <=2s.
"""
import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['OMP_NUM_THREADS'] = '1'
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import duckdb

OUT = Path(__file__).resolve().parents[1] / 'scratch/reports/forensic_2026_09_30'
IST = timezone(timedelta(hours=5, minutes=30))


def fees(side, price, quantity):
    """September 2026 NSE options estimate, not contract-note reconciliation."""
    turnover = price * quantity
    exchange = turnover * 0.0003553
    sebi = turnover * 0.000001
    return 20 + exchange + sebi + (turnover * 0.0015 if side == 'SELL' else turnover * 0.00003) + .18 * (20 + exchange + sebi)


def main():
    trades = json.loads((OUT / 'reconciled_trades.json').read_text())
    db = duckdb.connect(str(OUT / 'tick_projection_cache.duckdb'), read_only=True)
    results = []
    for latency in (0, 100, 300):
        rows = []
        for trade in trades:
            if trade['date'] != '2026-09-28':
                continue
            quotes = {}
            for stage, side, field, qty_field in [('entry', 'BUY', 'best_ask_price', 'best_ask_qty'), ('exit', 'SELL', 'best_bid_price', 'best_bid_qty')]:
                ts = int((datetime.fromisoformat(trade[stage + '_time']).replace(tzinfo=IST) + timedelta(milliseconds=latency)).timestamp() * 1e9)
                row = db.execute(f'SELECT recv_ts,{field},{qty_field} FROM ticks_2026_09_28 WHERE instrument_key=? AND recv_ts<=? ORDER BY recv_ts DESC,seq_id DESC LIMIT 1', [trade['symbol'], ts]).fetchone()
                valid = bool(row and row[1] and row[1] > 0 and row[2] >= trade['quantity'] and ts - row[0] <= 2e9)
                quotes[stage] = {'valid': valid, 'price': row[1] if row else None, 'quantity': row[2] if row else None, 'age_ms': (ts-row[0])/1e6 if row else None}
            result = {'id': trade['id'], 'quotes': quotes, 'recorded_gross': trade['logged_pnl']}
            if all(q['valid'] for q in quotes.values()):
                buy, sell = quotes['entry']['price'], quotes['exit']['price']
                gross = (sell-buy)*trade['quantity']
                cost = fees('BUY', buy, trade['quantity']) + fees('SELL', sell, trade['quantity'])
                result.update(gross=round(gross, 2), estimated_cost=round(cost, 4), estimated_net=round(gross-cost, 4))
            rows.append(result)
        results.append({'latency_ms': latency, 'trades': rows, 'valid_trades': sum('gross' in r for r in rows), 'gross': round(sum(r.get('gross', 0) for r in rows), 2), 'estimated_net': round(sum(r.get('estimated_net', 0) for r in rows), 2)})
    db.close()
    (OUT/'execution_sensitivity.json').write_text(json.dumps({'method': __doc__, 'scenarios': results}, indent=2), encoding='utf-8')
    print(json.dumps([{k:v for k,v in r.items() if k != 'trades'} for r in results], indent=2))


if __name__ == '__main__':
    main()

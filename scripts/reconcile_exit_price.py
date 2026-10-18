"""Reconcile a verified exit price. Dry-run by default; never fetch today's LTP for an old exit.

Example: python scripts/reconcile_exit_price.py --trade-id UUID --price 123.45
         python scripts/reconcile_exit_price.py --mongo-id OBJECT_ID --price 123.45
         --evidence "broker fill reference or recorded paper-fill evidence"
Add --apply only after reviewing the dry-run. Risk counters are never reset.
"""
import argparse
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import json
import math
import sys

ROOT = Path(__file__).resolve().parents[1]


def reconciliation_plan(trade, price, evidence):
    if not evidence.strip() or not math.isfinite(price) or price <= 0:
        raise ValueError('A positive verified exit price and evidence are required')
    if trade.get('status') != 'CLOSED' or not trade.get('exit', {}).get('order_id'):
        raise ValueError('Only a closed trade with an exit order can be reconciled')
    exit_data = trade['exit']
    if exit_data.get('ltp_source') not in ('UNAVAILABLE', 'VERIFIED_RECONCILIATION'):
        raise ValueError('This trade is not an unresolved exit or a reconciliation retry')
    if exit_data.get('price') is not None and exit_data['price'] != price:
        raise ValueError('Existing exit price differs; manual review required')
    pnl = float((Decimal(str(price))-Decimal(str(trade['entry']['price'])))*Decimal(str(trade['quantity'])))
    fees = (trade.get('pnl') or {}).get('brokerage_est') or 0
    entry_value = trade['entry']['price'] * trade['quantity']
    return {'exit.price': price, 'exit.ltp_source': 'VERIFIED_RECONCILIATION',
            'pnl.absolute': pnl, 'pnl.net_pnl': pnl-fees,
            'pnl.percentage': pnl/entry_value*100, 'updated_at': datetime.now()}


RISK_ADJUST = """
if redis.call('EXISTS', KEYS[2]) == 0 then
 redis.call('INCRBYFLOAT', KEYS[1], ARGV[1])
 redis.call('SET', KEYS[2], ARGV[1])
end
return redis.call('GET', KEYS[1])
"""


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    identity=parser.add_mutually_exclusive_group(required=True)
    identity.add_argument('--trade-id')
    identity.add_argument('--mongo-id')
    parser.add_argument('--price', required=True, type=float)
    parser.add_argument('--evidence', required=True)
    parser.add_argument('--apply', action='store_true')
    args=parser.parse_args()
    from dotenv import dotenv_values
    from pymongo import MongoClient
    import redis
    config=dotenv_values(ROOT/'.env')
    client=MongoClient(config['MONGODB_URI'],serverSelectionTimeoutMS=10000)
    db=client[config.get('DATABASE_NAME') or 'upstox_trading']
    if args.mongo_id:
        from bson import ObjectId
        query={'_id':ObjectId(args.mongo_id)}
    else:
        query={'id':args.trade_id}
    trades=list(db.trades.find(query).limit(2))
    if len(trades)!=1:
        raise ValueError('Expected exactly one document; resolve duplicates first')
    trade=trades[0]
    reconciliation_id=args.trade_id or str(trade['_id'])
    update=reconciliation_plan(trade,args.price,args.evidence)
    day=trade['exit']['time'].strftime('%Y-%m-%d')
    prefix=f"risk:{trade['user_id']}:{day}"
    print(json.dumps({'namespace':db.name+'.trades','trade_id':trade.get('id'),
                      'mongo_id':str(trade['_id']),
                      'update':update,'evidence':args.evidence,
                      'risk_action':'Add verified P&L once; preserve count and lock',
                      'apply':args.apply},default=str))
    if not args.apply:
        return
    # Confirm risk store availability before changing the document.
    risk=redis.Redis.from_url(config.get('REDIS_URL','redis://localhost:6379'),decode_responses=True,
                             socket_timeout=10)
    risk.ping()
    if trade['exit'].get('ltp_source') == 'UNAVAILABLE':
        result=db.trades.update_one({'_id':trade['_id'],'exit.price':None,'exit.ltp_source':'UNAVAILABLE'},
                                   {'$set':update,'$unset':{'exit.pricing_pending':''}})
        if result.modified_count != 1:
            raise ValueError('Trade changed concurrently; rerun the dry-run')
    # Persistent idempotency marker permits retry after Mongo succeeded but Redis failed.
    risk.eval(RISK_ADJUST,2,prefix+':pnl',prefix+':reconciled:'+reconciliation_id,update['pnl.absolute'])
    unresolved = db.trades.find_one({'user_id':trade['user_id'], 'status':'CLOSED',
                                     'exit.price':None, 'exit.ltp_source':'UNAVAILABLE'})
    if not unresolved:
        # Clear the affected session key and the legacy cross-session key.
        risk.delete(prefix+':unpriced_exit_block')
        risk.delete(f"risk:{trade['user_id']}:unpriced_exit_block")
    db.audit_logs.update_one({'event':'EXIT_PRICE_RECONCILED','details.reconciliation_id':reconciliation_id},
        {'$setOnInsert':{'user_id':trade['user_id'],'timestamp':datetime.now(),'level':'INFO',
          'event':'EXIT_PRICE_RECONCILED','details':{'trade_id':trade.get('id'),'mongo_id':str(trade['_id']),
          'reconciliation_id':reconciliation_id,'price':args.price,'evidence':args.evidence}}},upsert=True)
    print('Reconciled. Unpriced-exit block cleared only if no unresolved exits remain; daily risk lock and trade count are unchanged.')
    risk.close();client.close()


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print(f'Reconciliation stopped ({type(exc).__name__}). Review inputs and connectivity; lock was not cleared.',file=sys.stderr)
        sys.exit(1)

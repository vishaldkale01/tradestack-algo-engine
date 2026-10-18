"""Protect new logical trade IDs while leaving older duplicate records untouched."""
import argparse
from datetime import datetime
from pathlib import Path
import json


def duplicate_groups(collection, cutoff=None):
    match = {'id': {'$type': 'string'}}
    if cutoff is not None:
        match['created_at'] = {'$gte': cutoff}
    return list(collection.aggregate([
        {'$match': match},
        {'$group': {'_id': '$id', 'count': {'$sum': 1},
                    'mongo_ids': {'$push': '$_id'}, 'statuses': {'$push': '$status'}}},
        {'$match': {'count': {'$gt': 1}}}
    ]))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    from dotenv import dotenv_values
    from pymongo import MongoClient
    config=dotenv_values(Path(__file__).resolve().parents[1]/'.env')
    client=MongoClient(config['MONGODB_URI'],serverSelectionTimeoutMS=10000)
    collection=client[config.get('DATABASE_NAME') or 'upstox_trading'].trades
    cutoff=datetime.now().replace(hour=0,minute=0,second=0,microsecond=0)
    historical=duplicate_groups(collection)
    blocking=duplicate_groups(collection,cutoff)
    index_name='trade_logical_id_unique_from_cutover'
    existing=next((i for i in collection.list_indexes() if i.get('name')==index_name),None)
    print(json.dumps({'namespace':collection.full_name,'historical_duplicate_groups':historical,
                      'cutover':cutoff,'cutover_duplicate_groups':blocking,
                      'existing_index':existing,
                      'planned_index':{'keys':{'id':1},'unique':True,
                        'partialFilterExpression':{'id':{'$type':'string'},'created_at':{'$gte':cutoff}}},
                      'apply':args.apply},default=str))
    if args.apply:
        if blocking:
            raise SystemExit('Index not created: current-scope duplicate IDs require reconciliation.')
        if existing:
            print('The cutover index already exists; no index change made.')
        else:
            collection.create_index([('id',1)],unique=True,name=index_name,
                partialFilterExpression={'id':{'$type':'string'},'created_at':{'$gte':cutoff}})
            print('Partial unique index created. Historical records were not changed.')
    client.close()


if __name__=='__main__':
    main()

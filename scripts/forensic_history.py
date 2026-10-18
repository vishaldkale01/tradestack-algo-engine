"""Read-only historical evidence collector. Outputs never replace source data.

Usage: python scripts/forensic_history.py logs|mongo|snapshot
Mongo commands are limited to discovery, counts, and finds; credentials are not exported.
Log timestamps are the application's naive IST wall clock. Mongo timestamps are
exported without silently changing the application's naive datetime convention.
"""
from pathlib import Path
from datetime import datetime, timedelta, timezone
from collections import Counter
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'scratch/reports/forensic_2026_09_30'
OUT.mkdir(parents=True, exist_ok=True)
IST = timezone(timedelta(hours=5, minutes=30))
START, END = '2026-09-21', '2026-10-01'

def save(name, value):
    (OUT/name).write_text(json.dumps(value, indent=2, default=str, ensure_ascii=False), encoding='utf-8')

def metrics(trades):
    values = [t['logged_pnl'] for t in trades if isinstance(t.get('logged_pnl'), (int, float)) and t.get('status', 'CLOSED') == 'CLOSED']
    wins, losses = [v for v in values if v > 0], [v for v in values if v < 0]
    equity = peak = drawdown = 0
    streak = longest = 0
    for value in values:
        equity += value; peak = max(peak, equity); drawdown = max(drawdown, peak-equity)
        streak = streak+1 if value < 0 else 0; longest = max(longest, streak)
    return dict(trades=len(trades), closed=len(values), wins=len(wins), losses=len(losses),
        flat=len(values)-len(wins)-len(losses), gross_logged_pnl=round(sum(values), 2),
        net_pnl=None, costs_available=False, realized_equity_max_drawdown=round(drawdown,2),
        largest_loss=min(values) if values else None, max_consecutive_losses=longest,
        win_rate=len(wins)/len(values) if values else None,
        profit_factor=sum(wins)/abs(sum(losses)) if losses else None,
        average_win=sum(wins)/len(wins) if wins else None,
        average_loss=sum(losses)/len(losses) if losses else None,
        expectancy=sum(values)/len(values) if values else None,
        exit_reasons=dict(Counter(t.get('exit_reason','UNRESOLVED') for t in trades)))

def snapshot():
    destination = OUT/'baseline_source'
    if destination.exists():
        print('Baseline already exists; preserving it.'); return
    destination.mkdir()
    for directory in ('app','tests'):
        shutil.copytree(ROOT/directory, destination/directory, ignore=shutil.ignore_patterns('__pycache__'))
    paths = ['scripts/mongodb_diagnostics.py','scratch/run_fill_simulation_replay.py']
    for path in paths:
        target=destination/path; target.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(ROOT/path,target)
    save('baseline_manifest.json', {str(p.relative_to(destination)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in destination.rglob('*.py')})
    print('Saved current working-source baseline (including pre-existing edits).')

def logs():
    selected = os.environ.get('FORENSIC_DATES', '').split(',')
    selected = {day for day in selected if day}
    previous = OUT/'log_evidence.json'
    days = [d for d in json.loads(previous.read_text(encoding='utf-8')) if d['date'] not in selected] if selected and previous.exists() else []
    for path in sorted((ROOT/'logs').glob('trading_*.log')):
        day=path.stem.removeprefix('trading_')
        if not START <= day < END: continue
        if selected and day not in selected: continue
        trades=[]; candidates=[]; active=None; last=None; indicators={}; levels=Counter(); events=[]
        first=final=None; previous_eval=None; eval_gaps=[]; mode=None; quantity=None; order_id=None
        with path.open(encoding='utf-8',errors='replace') as stream:
            for number,line in enumerate(stream,1):
                # Restrict to intraday observed session, excluding night-time tests/replays.
                match=re.match(r'\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\]',line)
                if not match: continue
                timestamp=match[1]; hour=int(timestamp[11:13])
                if not 8 <= hour <= 18 and active is None: continue
                if any(tag in line for tag in ('Exec_REG_', 'USER_REGRESSION','REPLAY_USER','TEST_USER')): continue
                first=first or timestamp; final=timestamp
                level=re.search(r'\[(DEBUG|INFO|MANDATORY|WARNING|ERROR|CRITICAL)\s*\]',line)
                if level: levels[level[1]]+=1
                for value in re.finditer(r'\b(ADX|RSI|ATR|VWAP|PCR|EMA9|EMA21|EMA_9|EMA_21|ZScore)\s*[:=]\s*(-?\d+(?:\.\d+)?)',line,re.I):
                    indicators[value[1].upper()]={'value':float(value[2]),'time':timestamp,'line':number}
                if 'Initialized Trader' in line or 'FINALIZATION' in line or 'COMPLETED_CLEAN' in line:
                    events.append(dict(time=timestamp,line=number,kind='SESSION_BOUNDARY'))
                if any(s in line.lower() for s in ('mongo','serverselection','database','persistence','websocket','watchdog','heartbeat','feed gap','reconnect')):
                    if (level and level[1] in ('WARNING','ERROR','CRITICAL')) or '[HEARTBEAT]' in line:
                        kind='DATABASE' if any(s in line.lower() for s in ('mongo','database','serverselection','persistence')) else 'FEED_OR_HEARTBEAT'
                        # Only error type/category and location; no raw connection strings.
                        events.append(dict(time=timestamp,line=number,kind=kind,level=level[1] if level else None,
                            timeout='timeout' in line.lower(), connection_failure=any(s in line.lower() for s in ('refused','failed','unreachable'))))
                m=re.search(r'\[ANALYSIS\].*: (BUY_CALL|BUY_PUT) \| Setup: (\w+) \| Score: (\d+)',line)
                if m:
                    last=dict(time=timestamp,direction=m[1],setup=m[2],confidence=int(m[3]),line=number,outcome='UNRESOLVED',indicators=dict(indicators));candidates.append(last)
                if '[ANALYSIS]' in line:
                    now=datetime.fromisoformat(timestamp)
                    if previous_eval and (now-previous_eval).total_seconds()>180:
                        eval_gaps.append(dict(start=str(previous_eval),end=timestamp,seconds=(now-previous_eval).total_seconds(),line=number))
                    previous_eval=now
                if 'Signal REJECTED' in line and last:
                    reason=re.search(r'Signal REJECTED \(([^)]+)\)',line)
                    last.update(outcome='REJECTED',rejection=reason[1] if reason else 'OTHER',decision_line=number)
                m=re.search(r'\[ORDER\] Quantity=(\d+)',line)
                if m: quantity=int(m[1])
                m=re.search(r'SIGNAL: (BUY_CALL|BUY_PUT) \| IndexPrice: ([\d.]+) \| Strike: (NSE_FO\|[^ ]+) \(([^)]+)\) \| Score: ([\d.]+)',line)
                if m:
                    if last: last.update(outcome='ENTRY_SUBMITTED',decision_line=number)
                    active=dict(key=f'{day}:{number}',date=day,direction=m[1],instrument=m[3],strike=m[4],
                        setup=last['setup'] if last else None,confidence=float(m[5]),quantity=quantity,
                        signal_time=last['time'] if last else None,entry_time=timestamp,entry_index=float(m[2]),
                        entry_line=number,indicators_at_entry=dict(indicators),sl_updates=[])
                    trades.append(active)
                if active:
                    m=re.search(r'EXECUTION_LTP: NSE_FO\|[^ ]+ @ ([\d.]+)',line)
                    if m: active.update(entry_ltp=float(m[1]),entry_ltp_line=number)
                    if '[PAPER] Order PLACED:' in line: active['mode']='PAPER'
                    m=re.search(r'OrderID:\s*([\w-]+)',line)
                    if m: order_id=m[1]
                    if 'Trailing SL Updated' in line or 'Profit Lock Activated' in line or 'Moved SL to Break' in line:
                        price=re.search(r'(?:Updated to|profit zone|Floor)\s+([\d.]+)',line)
                        if price: active['sl_updates'].append(dict(time=timestamp,price=float(price[1]),line=number))
                    m=re.search(r"'reason': '(\w+)', 'price': ([\d.]+)",line)
                    if m: active.update(exit_trigger=m[1],exit_index_trigger=float(m[2]),exit_trigger_time=timestamp,exit_trigger_line=number)
                    m=re.search(r'(?:Using cached LTP for|Live LTP fetched for) NSE_FO\|[^:]+: ([\d.]+)',line)
                    if m: active.update(exit_quote=float(m[1]),exit_quote_line=number,quote_source='CACHED' if 'cached' in line else 'REST')
                    if 'Sanity check FAILED' in line: active.update(historical_pnl_override=True,override_line=number)
                    m=re.search(r'EXIT Trade CLOSED \((\w+)\) PnL: ([\d.e+-]+)',line)
                    if m:
                        active.update(exit_time=timestamp,exit_reason=m[1],logged_pnl=round(float(m[2]),2),exit_line=number,
                            exit_order_id=order_id,indicators_at_exit=dict(indicators))
                        if all(k in active and active[k] is not None for k in ('entry_ltp','exit_quote','quantity')):
                            active['quote_implied_pnl']=round((active['exit_quote']-active['entry_ltp'])*active['quantity'],2)
                        active=None
        record=dict(date=day,log_file=str(path.relative_to(ROOT)),session_start=first,session_end=final,
            completeness='observed log interval; not proof of full exchange-session coverage',metrics=metrics(trades),
            trades=trades,candidates=candidates,signal_count=len(candidates),rejections=dict(Counter(c.get('rejection') for c in candidates if c['outcome']=='REJECTED')),
            levels=dict(levels),operational_events=events,evaluation_log_gaps=eval_gaps)
        days.append(record);print(day,json.dumps(record['metrics']),flush=True)
    days.sort(key=lambda d: d['date'])
    save('log_evidence.json',days)
    all_trades=[t for d in days for t in d['trades']]
    with (OUT/'trades.csv').open('w',newline='',encoding='utf-8') as f:
        fields=['key','date','direction','instrument','strike','setup','confidence','quantity','entry_time','entry_ltp','entry_index','exit_time','exit_quote','exit_reason','logged_pnl','quote_implied_pnl','mode','entry_line','exit_line']
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(all_trades)

def redact(value):
    if isinstance(value,dict):
        return {k:redact(v) for k,v in value.items() if not any(s in k.lower() for s in ('token','secret','password','authorization','api_key','uri'))}
    if isinstance(value,list): return [redact(v) for v in value]
    return value

def mongo():
    from dotenv import dotenv_values
    from pymongo import MongoClient
    candidates=[('local-default','mongodb://localhost:27017')]
    env_paths=[ROOT/'.env',ROOT.parent/'.env']
    for path in env_paths:
        if path.exists():
            for key,value in dotenv_values(path).items():
                if value and value.startswith(('mongodb://','mongodb+srv://')):
                    candidates.append((f'{path.parent.name}:{key}',value))
    for key,value in os.environ.items():
        if value.startswith(('mongodb://','mongodb+srv://')): candidates.append((f'environment:{key}',value))
    seen=set();inventory=[]
    for label,uri in candidates:
        fingerprint=hashlib.sha256(uri.encode()).hexdigest()[:12]
        if fingerprint in seen: continue
        seen.add(fingerprint);record=dict(source=label,endpoint_fingerprint=fingerprint,collections=[])
        try:
            client=MongoClient(uri,serverSelectionTimeoutMS=5000,connectTimeoutMS=5000,socketTimeoutMS=15000,
                appname='read-only-forensic-investigation',tz_aware=False)
            db=client['upstox_trading'];names=db.list_collection_names();record['connected']=True
            for name in names:
                collection=db[name]
                item=dict(name=name)
                try:
                    item['estimated_count']=collection.estimated_document_count(maxTimeMS=5000)
                    sample=collection.find_one({},max_time_ms=5000)
                    item['sample_keys']=list(sample or {})
                    selected=os.environ.get('FORENSIC_COLLECTIONS')
                    if any(s in name.lower() for s in ('trade','signal','snapshot','audit','candle','tick','order','market','session','indicator')) and (not selected or name in selected.split(',')):
                        fields=['created_at','timestamp','time','entry.time','updated_at','date','session_date','entryTime','exitTime','createdAt','updatedAt']
                        lower=datetime.fromisoformat(START)-timedelta(days=1);upper=datetime.fromisoformat(END)+timedelta(days=1)
                        query={'$or':[{field:{'$gte':lo,'$lt':hi}} for field in fields for lo,hi in [(lower,upper),(START,END)]]}
                        count=0;outfile=OUT/f'mongo_{fingerprint}_{re.sub("[^a-zA-Z0-9_]","_",name)}.jsonl'
                        with outfile.open('w',encoding='utf-8') as f:
                            for document in collection.find(query).max_time_ms(15000).batch_size(1000):
                                f.write(json.dumps(redact(document),default=str,ensure_ascii=False)+'\n');count+=1
                        item.update(exported_count=count,export=outfile.name)
                except Exception as exc:
                    item['error_type']=type(exc).__name__
                record['collections'].append(item)
            client.close()
        except Exception as exc:
            record.update(connected=False,error_type=type(exc).__name__)
        inventory.append(record);save('mongo_inventory.json',inventory)
        print(json.dumps(record),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('stage',choices=['logs','mongo','snapshot'])
    globals()[parser.parse_args().stage]()

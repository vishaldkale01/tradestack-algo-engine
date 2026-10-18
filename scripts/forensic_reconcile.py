"""Correlate read-only exports; reconstruct tick excursions without inventing prices."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
from collections import Counter,defaultdict
import argparse
import csv
import json
import os
import statistics
import sys
os.environ['OPENBLAS_NUM_THREADS']='1'
os.environ['OMP_NUM_THREADS']='1'
sys.path.insert(0,str(Path(__file__).resolve().parent))
from forensic_history import OUT,ROOT,save,metrics,IST

def documents(collection):
    seen=set()
    for path in sorted(OUT.glob('mongo_*_'+collection+'.jsonl')):
        for line in path.open(encoding='utf-8'):
            document=json.loads(line);key=document.get('_id',document.get('id'))
            if key in seen:continue
            seen.add(key);yield document

def dt(value):
    if not value:return None
    try:
        result=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return result.astimezone(IST).replace(tzinfo=None) if result.tzinfo else result
    except ValueError:return None

def reconcile():
    existing_path=OUT/'reconciled_trades.json'
    existing={t['id']:t for t in json.loads(existing_path.read_text(encoding='utf-8'))} if existing_path.exists() else {}
    signals={s['_id']:s for s in documents('signals')}
    snapshots=sorted(documents('snapshots'),key=lambda x:x.get('timestamp',''))
    views={t.get('id'):t for t in documents('trades_with_signals')}
    log_days=json.loads((OUT/'log_evidence.json').read_text(encoding='utf-8')) if (OUT/'log_evidence.json').exists() else []
    log_trades=[t for d in log_days for t in d['trades']]
    records=[];excluded=[]
    trade_docs={};duplicates=[]
    for document in documents('trades'):
        key=document.get('id') or document.get('_id')
        if key in trade_docs:
            duplicates.append({'id':key,'document_ids':[trade_docs[key].get('_id'),document.get('_id')],'statuses':[trade_docs[key].get('status'),document.get('status')], 'reason':'same logical trade ID; prefer closed lifecycle for reporting, preserve original exports'})
            if trade_docs[key].get('status')=='CLOSED' and document.get('status')!='CLOSED':continue
        trade_docs[key]=document
    for trade in trade_docs.values():
        created=dt(trade.get('created_at') or trade.get('entryTime'))
        if not created or not 9<=created.hour<=16 or 'REGRESSION' in str(trade.get('user_id','')).upper():
            excluded.append({'id':trade.get('id'),'created_at':str(created),'reason':'sparse record or out-of-session/test creation'});continue
        entry=trade.get('entry',{});exit_=trade.get('exit',{})
        exit_time=dt(exit_.get('time'));signal=signals.get(entry.get('signal_id'),{})
        signal_link='exact signal_id' if signal else 'unavailable'
        if not signal:
            candidates=[s for s in signals.values() if s.get('user_id')==trade.get('user_id') and dt(s.get('timestamp')) and 0 <= (created-dt(s['timestamp'])).total_seconds() <= 2 and (s.get('signal_data') or {}).get('signal')=='BUY_'+str(trade.get('trade_type'))]
            if len(candidates)==1:signal=candidates[0];signal_link='inferred unique user/direction/prior timestamp within 2 seconds; original signal_id missing'
        signal_data=signal.get('signal_data') or views.get(trade.get('id'),{}).get('signal',{}).get('signal_data',{})
        if not isinstance(signal_data,dict):signal_data={}
        before=[s for s in snapshots if s.get('user_id')==trade.get('user_id') and dt(s.get('timestamp')) and dt(s['timestamp'])<=created]
        snapshot=before[-1] if before else None
        matched=[t for t in log_trades if t['instrument']==trade.get('symbol') and abs((dt(t['entry_time'])-created).total_seconds())<2]
        log=matched[0] if matched else None
        pnl=trade.get('pnl',{});gross=pnl.get('absolute') if isinstance(pnl,dict) else pnl
        signal_time=dt(signal_data.get('timestamp') or entry.get('time'))
        rec=dict(id=trade.get('id'),date=created.date().isoformat(),symbol=trade.get('symbol'),label=trade.get('label'),direction=trade.get('trade_type'),
            mode=trade.get('mode'),status=trade.get('status'),quantity=trade.get('quantity'),entry_time=str(created),
            candle_signal_time=str(signal_time),signal_record_time=signal.get('timestamp'),signal_age_seconds=(created-signal_time).total_seconds() if signal_time else None,
            entry_price=entry.get('price'),entry_index=entry.get('index_price'),entry_order=entry.get('order_id'),signal_id=entry.get('signal_id'),
            exit_time=str(exit_time) if exit_time else None,exit_price=exit_.get('price'),exit_order=exit_.get('order_id'),exit_reason=exit_.get('reason'),exit_quote_source=exit_.get('ltp_source'),
            logged_pnl=round(gross,2) if gross is not None else None,net_pnl=None,costs='unavailable; stored zero net/fee defaults are not verified costs',
            risk_params=trade.get('risk_params'),signal=signal_data,
            entry_snapshot=snapshot,entry_snapshot_age_seconds=(created-dt(snapshot['timestamp'])).total_seconds() if snapshot else None,
            log_match=log,updated_at=trade.get('updated_at'),execution_evidence='PAPER acknowledgement and quote prices; no confirmed broker fills')
        if log and log.get('historical_pnl_override'):
            rec['accounting_issue']='CONFIRMED CODE DEFECT: historical sign override zeroed quoted profit'
        rec['signal_link_method']=signal_link
        rec['matched_signal_id']=signal.get('_id')
        rec['duplicate_documents']=[d for d in duplicates if d['id']==rec['id']]
        if rec['signal_age_seconds'] is not None and rec['signal_age_seconds']>120:
            rec['signal_freshness_issue']='Signal candle more than two minutes before submission; includes candle-close offset; cause needs timeline correlation'
        for field in ('tick_excursions','option_mfe_rupees','option_mae_rupees','causal_touches','touch_gross_sensitivity','tick_artifact'):
            if field in existing.get(rec['id'],{}): rec[field]=existing[rec['id']][field]
        exit_snapshots=[s for s in snapshots if s.get('user_id')==trade.get('user_id') and dt(s.get('timestamp')) and exit_time and dt(s['timestamp'])<=exit_time]
        rec['exit_snapshot']=exit_snapshots[-1] if exit_snapshots else None
        rec['exit_snapshot_age_seconds']=(exit_time-dt(rec['exit_snapshot']['timestamp'])).total_seconds() if rec['exit_snapshot'] else None
        records.append(rec)
    records.sort(key=lambda x:x['entry_time'])
    grouped=defaultdict(list)
    for record in records:grouped[record['date']].append(record)
    summaries={day:metrics(ts) for day,ts in grouped.items()}
    comparisons={}
    for name in ('adx','atr','confidence','zscore'):
        comparisons[name]={}
        for outcome in ('win','loss'):
            vals=[t['signal'].get(name) for t in records if t['logged_pnl'] is not None and (t['logged_pnl']>0 if outcome=='win' else t['logged_pnl']<0)]
            vals=[v for v in vals if isinstance(v,(int,float))]
            comparisons[name][outcome]={'n':len(vals),'median':statistics.median(vals) if vals else None,'min':min(vals) if vals else None,'max':max(vals) if vals else None}
    save('reconciled_trades.json',records);save('reconciliation_summary.json',dict(sessions=summaries,excluded=excluded,duplicate_documents=duplicates,comparison=comparisons,
        timestamp_convention='Mongo naive BSON values retained as IST because exact created_at values match log timestamps; signal candle time is not order submission time',
        current_session='2026-09-30: refreshed as of evening audit; recording lacks readable footer; completeness unverified',last_five_observed_sessions=sorted(grouped)[-5:]))
    print(json.dumps(summaries,indent=2),flush=True)

def ticks():
    import duckdb
    records=json.loads((OUT/'reconciled_trades.json').read_text(encoding='utf-8'))
    connection=duckdb.connect(str(OUT/'tick_projection_cache.duckdb'));connection.execute("SET threads=2")
    evidence={}
    for source in sorted((ROOT/'data/market_data').glob('*/session_data.parquet')):
        day=source.parent.name;print('Scanning',day,flush=True)
        table_name='ticks_'+day.replace('-','_')
        try:
            connection.execute(f'CREATE TABLE IF NOT EXISTS {table_name} AS SELECT seq_id,recv_ts,recv_iso,instrument_key,ltp,best_bid_price,best_ask_price,best_bid_qty,best_ask_qty FROM read_parquet(?)',[str(source)])
        except duckdb.InvalidInputException as exc:
            with source.open('rb') as file:
                header=file.read(4);file.seek(-4,2);footer=file.read(4)
            evidence[day]={'status':'UNREADABLE_RECORDING','error':str(exc).split('\n')[0],
                'bytes':source.stat().st_size,'header_hex':header.hex(),'footer_hex':footer.hex(),
                'original_file_modified':False}
            save('tick_evidence.json',evidence)
            continue
        connection.execute(f'CREATE OR REPLACE VIEW tick_projection AS SELECT * FROM {table_name}')
        counts=connection.execute('SELECT count(*),count(distinct seq_id),min(recv_iso),max(recv_iso) FROM tick_projection').fetchone()
        gaps=connection.execute('WITH events AS (SELECT seq_id,min(recv_ts) ts FROM tick_projection GROUP BY seq_id),g AS (SELECT ts,ts-lag(ts) OVER(ORDER BY ts,seq_id) gap FROM events) SELECT ts,gap FROM g WHERE gap>10000000000 ORDER BY gap DESC LIMIT 10').fetchall()
        evidence[day]={'ticks':counts[0],'events':counts[1],'start':counts[2],'end':counts[3],
            'gaps_gt_10_seconds':[dict(end=datetime.fromtimestamp(t/1e9,IST).isoformat(),seconds=g/1e9) for t,g in gaps]}
        for trade in (t for t in records if t['date']==day and t['exit_time']):
            start=int(dt(trade['entry_time']).replace(tzinfo=IST).timestamp()*1e9)
            end=int(dt(trade['exit_time']).replace(tzinfo=IST).timestamp()*1e9)
            instrument=trade['symbol']
            rows=connection.execute('SELECT instrument_key,count(*),min(ltp),max(ltp),min(recv_iso),max(recv_iso) FROM tick_projection WHERE recv_ts BETWEEN ? AND ? AND instrument_key IN (?,?) AND ltp>0 GROUP BY instrument_key',[start,end,instrument,'NSE_INDEX|Nifty Bank']).fetchall()
            trade['tick_excursions']={r[0]:dict(ticks=r[1],min_price=r[2],max_price=r[3],start=r[4],end=r[5]) for r in rows}
            option=trade['tick_excursions'].get(instrument)
            if option:
                trade['option_mfe_rupees']=round(max(0,(option['max_price']-trade['entry_price'])*trade['quantity']),2)
                trade['option_mae_rupees']=round(max(0,(trade['entry_price']-option['min_price'])*trade['quantity']),2)
            touches={}
            for label,ts,price_field in [('entry',start,'best_ask_price'),('exit',end,'best_bid_price')]:
                quote=connection.execute(f'SELECT recv_iso,recv_ts,ltp,{price_field},best_bid_qty,best_ask_qty FROM tick_projection WHERE instrument_key=? AND recv_ts<=? ORDER BY recv_ts DESC,seq_id DESC LIMIT 1',[instrument,ts]).fetchone()
                if quote:touches[label]=dict(time=quote[0],age_ms=(ts-quote[1])/1e6,ltp=quote[2],touch=quote[3],bid_qty=quote[4],ask_qty=quote[5])
            trade['causal_touches']=touches
            if all(k in touches and touches[k]['touch'] and touches[k]['age_ms']<=2000 for k in ('entry','exit')):
                trade['touch_gross_sensitivity']=round((touches['exit']['touch']-touches['entry']['touch'])*trade['quantity'],2)
            target=OUT/f'ticks_{trade["id"]}.parquet'
            output_sql="'"+target.as_posix().replace("'","''")+"'"
            connection.execute(f'COPY (SELECT * FROM tick_projection WHERE recv_ts BETWEEN ? AND ? AND instrument_key IN (?,?) ORDER BY recv_ts,seq_id) TO {output_sql} (FORMAT PARQUET, COMPRESSION ZSTD)',[start,end,instrument,'NSE_INDEX|Nifty Bank'])
            trade['tick_artifact']=target.name
        save('reconciled_trades.json',records);save('tick_evidence.json',evidence)
    connection.close();print(json.dumps(evidence,indent=2),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('stage',choices=['reconcile','ticks']);globals()[parser.parse_args().stage]()

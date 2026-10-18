"""Build an evidence-linked report from the read-only investigation exports."""
from pathlib import Path
from datetime import datetime
from collections import Counter
import json
import statistics
from forensic_history import OUT, metrics


def load(name):
    return json.loads((OUT/name).read_text(encoding='utf-8'))


def fmt(value):
    return 'unavailable' if value is None else (f'{value:.2f}' if isinstance(value, float) else str(value))


def diagnosis(t):
    if t.get('exit_quote_source')=='ENTRY_FALLBACK':
        return 'CONFIRMED EXECUTION ISSUE', 'Exit used entry premium because no valid exit quote was available. The reported zero is an unknown economic outcome, not demonstrated break-even. No usable tick path permits replacement with an actual market price.'
    if t.get('accounting_issue'):
        return 'CONFIRMED CODE DEFECT', 'The historical sanity override replaced quote-implied profit with zero. Neither the original nor adjusted quote is a confirmed fill.'
    if t['date']=='2026-09-24' and t.get('exit_reason')=='LATE_DAY_CUTOFF':
        return 'CONFIRMED EXECUTION ISSUE', 'Exit persisted at 19:59 IST, using cached premium 610.8 with reported age 999 seconds. The scheduled exit did not complete during the market session; the true executable loss cannot be reconstructed without ticks.'
    if t.get('causal_touches'):
        touch=t['causal_touches']
        if all(k in touch for k in ('entry','exit')):
            discrepancy=max(abs(t['entry_price']-touch['entry']['ltp']),abs(t['exit_price']-touch['exit']['ltp']))
            if discrepancy>1:
                return 'DATA QUALITY ISSUE', f'Paper premiums disagree with contemporaneous recorded LTP (largest difference {discrepancy:.2f} points). Fixed-time bid/ask gross is {fmt(t.get("touch_gross_sensitivity"))}; stale metadata is a supported software mechanism, but its historical contribution is not separable from market movement.'
    if t.get('signal_age_seconds',0)>120:
        return 'DATA QUALITY ISSUE', f'Submission used a signal candle {t["signal_age_seconds"]:.1f}s old. This exceeds the usual one-minute closed-candle offset. No usable tick path establishes whether delay, stale indicators, or subsequent market movement dominated the outcome.'
    return 'INCONCLUSIVE', 'The paper record shows the exit and quoted outcome, but no usable tick path or broker execution establishes the dominant cause. Adverse movement, whipsaw and stale pricing cannot be separated. This is not evidence of a strategy defect.'


def main():
    trades=load('reconciled_trades.json'); summary=load('reconciliation_summary.json'); logs=load('log_evidence.json')
    lines=[]
    def add(text=''):lines.append(text)
    add('# Trading investigation — 30 September 2026')
    add('\nAll times are IST. Production MongoDB, original logs and original recordings were read only. Outputs and tests use separate local artifacts. This report describes paper trades; it does not establish live broker profit or loss.\n')
    add('## Findings that affect the conclusion')
    add(f'\nReconstructed **{len(trades)} paper trades**. Recorded gross is **₹{sum(t["logged_pnl"] or 0 for t in trades):,.2f}** across all observed dates below. These totals include pricing and accounting defects and are not verified execution returns. Actual fees and net P&L are unavailable.\n')
    add('The strongest evidence concerns execution accounting and replay integrity. Normal option metadata is keyed by strike label, while incoming quotes use instrument keys; the missing fallback lookup can leave prices stale. Recorded September 28 quotes disagree with paper premiums on winning and losing trades. Two historical STOP_LOSS exits zeroed quote-implied gains: ₹477 on September 28 and ₹906 on September 29. Those differences are accounting evidence, not recoverable cash profit.\n')
    add('The September 24 final position was closed in the database at **19:59:10**, using a stale cached quote. Its recorded loss was ₹2,041.50. A late-day rule that depends on the next tick cannot guarantee timely closure during silence. This remains unresolved.\n')
    add('The evening September 30 refresh adds nine distinct trades with recorded gross **−₹942**. Three exits use ENTRY_FALLBACK and therefore report zero without a valid exit quote. One trade ID has both OPEN and CLOSED documents: counted once, preferring its CLOSED record while retaining both originals. All nine lack signal IDs; unique matching user/direction signals within two seconds before submission were linked as inferences. These issues remain material limitations of today’s totals.\n')
    add('Baseline replay produced five trades where September 28 history contains six. It uses synthetic warm-up candles, fixed volume and a fixed option map. The candidate produced three trades. Neither meets historical decision parity; strategy optimization and profitability claims are therefore withheld.\n')
    add('## Coverage and provenance')
    add('\nCalendar window: September 24–30 inclusive. Session coverage was expanded to September 22–24, 28–29 at the initial premarket audit; September 21 is supplemental. September 30 was added during the evening refresh and is provisional because source logging continued and its recording was unreadable. No daytime September 25 trades were found; missing records do not establish inactivity.\n')
    add('Both configured Atlas endpoints returned matching records at the initial extraction. Local localhost:27017 was unreachable; its historical contents could not be checked. The refreshed inventory records current availability. A shared collection does not prove which URI each historical process used. Collections discovered include trades, signals, snapshots, audit_logs, virtualtrades and trades_with_signals. Exact inventories and export counts are in [mongo_inventory.json](mongo_inventory.json). Naive database timestamps match log wall-clock timestamps and are retained as IST; signal candle time is distinguished from submission time.\n')
    add('Correlations use trade ID, signal ID, instrument and entry time. Latest prior snapshots are proxies with explicit ages, not exact decision snapshots. Snapshot write time does not prove indicator freshness. Original sparse/test documents are listed in [reconciliation_summary.json](reconciliation_summary.json). Paper order IDs represent acknowledgements, not broker fills.\n')
    add('## Session results')
    add('\nGross is the stored paper figure. Drawdown is closed-trade equity drawdown; it excludes intratrade excursions and costs. Win rate includes flat trades in the denominator.\n')
    add('| Date | Trades | W/L/flat | Gross ₹ | Drawdown ₹ | Largest loss ₹ | Loss streak | Win rate | Profit factor | Average win/loss ₹ | Expectancy ₹ |')
    add('|---|---:|---|---:|---:|---:|---:|---:|---:|---|---:|')
    for day,m in summary['sessions'].items():
        add(f'| {day} | {m["trades"]} | {m["wins"]}/{m["losses"]}/{m["flat"]} | {fmt(m["gross_logged_pnl"])} | {fmt(m["realized_equity_max_drawdown"])} | {fmt(m["largest_loss"])} | {m["max_consecutive_losses"]} | {m["win_rate"]:.1%} | {fmt(m["profit_factor"])} | {fmt(m["average_win"])}/{fmt(m["average_loss"])} | {fmt(m["expectancy"])} |')
    add('\nNet for every day: unavailable. Zero-valued net/fee defaults were not treated as actual zero costs. [Full metrics and exit distributions](reconciliation_summary.json).\n')
    add('## Engine timeline and operations')
    add('\n| Date | Observed log interval | Directional candidates | Rejected | ERROR lines |')
    add('|---|---|---:|---|---:|')
    for d in logs:
        add(f'| {d["date"]} | {d["session_start"]} → {d["session_end"]} | {d["signal_count"]} | {d["rejections"]} | {d["levels"].get("ERROR",0)} |')
    add('\nThese are directional candidate counts, not every HOLD evaluation or all persisted signals. Chronological candidate decisions, indicators, stop changes and original log line numbers are in [log_evidence.json](log_evidence.json). Error counts are messages, not distinct outages. [Error categories](error_categories.json) classify database and callback messages without exposing credentials; the earlier broad FEED_OR_HEARTBEAT tag alone does not prove a feed outage.\n')
    add('The September 28 recorder contains 1,943,328 instrument rows representing 164,669 full frames. Multiple rows per sequence are expected. Sequence coverage is complete, but does not prove upstream delivery. A market-hours receive gap of 31.5666 seconds occurred at 12:51:44–12:52:15, after all six positions had closed; it cannot explain their losses. Analysis-log gaps also include active-position bypass and scheduled evaluation behavior, and must not automatically be labelled feed gaps. No tick reconstruction is available for other dates.\n')
    add('The full September 28 audit found 66 incomplete/nonpositive depth snapshots, 135 bad levels and 38 nonmonotonic books; no crossed or locked level-one quote. Three rows lacked complete positive level-one depth. Earlier small-sample claims of universally valid depth were too strong. September 29 and September 30 files lack readable Parquet footers. Originals were preserved; no repair was attempted. [Recording checks](../../session_audit_2026_09_28/data_audit_evidence.json), [current recording inventory](tick_evidence.json).\n')
    add('## Fixed-schedule execution sensitivity')
    add('\nFor the same six September 28 entry/exit times and instruments, buy at the latest recorded ask and sell at the latest bid at or before time + latency. Require quote age ≤2s, positive prices and displayed quantity ≥30. This is a counterfactual quote calculation, not confirmed execution or a strategy replay; visible liquidity need not remain available. No unavailable price is fabricated.\n')
    add('| Latency | Valid round trips | Gross ₹ | Estimated net ₹ |')
    add('|---:|---:|---:|---:|')
    for s in load('execution_sensitivity.json')['scenarios']:
        add(f'| {s["latency_ms"]}ms | {s["valid_trades"]} | {fmt(s["gross"])} | {fmt(s["estimated_net"])} |')
    add('\nRecorded September 28 gross was ₹6,631.50. The zero-latency touch result is ₹4,233.00 gross and ₹3,757.84 estimated net. It changes one recorded small loser into a small winner and materially reduces several reported winners. Dated estimates use ₹20/order brokerage, options sell STT 0.15%, exchange 0.03553%, SEBI, stamp duty and GST. These are estimates without contract-note reconciliation. [Upstox dated charges](https://upstox.com/brokerage-charges/). [Per-trade scenarios](execution_sensitivity.json).\n')
    add('## Replay baseline and candidate')
    add('\nBoth runs use the same September 28 recording and synthetic harness assumptions (100ms latency, 0.5% exhausted-market-depth penalty). Multiple correctness changes are combined in the candidate; this comparison does not isolate a strategy effect. The candidate preceded the final normal-label metadata lookup fix. Regression tests cover that final fix.\n')
    add('| Harness | Trades | Fill gross ₹ | Estimated fill net ₹ | Win/loss | Profit factor | Drawdown ₹ | Expectancy ₹ |')
    add('|---|---:|---:|---:|---|---:|---:|---:|')
    for label,filename in [('Baseline','replay_results.json'),('Candidate','candidate_replay_results.json')]:
        d=json.loads((OUT.parents[1]/'session_audit_2026_09_28'/filename).read_text())
        fills=d['fills']; paired=[]; net=0
        for buy,sell in zip(fills[::2],fills[1::2]):
            assert buy['transaction_type']=='BUY' and sell['transaction_type']=='SELL' and buy['instrument_key']==sell['instrument_key'] and buy['filled_qty']==sell['filled_qty']
            gross=(sell['avg_fill_price']-buy['avg_fill_price'])*buy['filled_qty']
            paired.append({'logged_pnl':gross});net+=gross-buy['fees']['total_fees']-sell['fees']['total_fees']
        m=metrics(paired)
        add(f'| {label} | {len(d["trades"])} | {fmt(m["gross_logged_pnl"])} | {net:.2f} | {m["wins"]}/{m["losses"]} | {fmt(m["profit_factor"])} | {fmt(m["realized_equity_max_drawdown"])} | {fmt(m["expectancy"])} |')
    add('')
    add('Fees differ because the baseline fee schedule was incorrect. Trade-manager P&L and simulated fill P&L are separate: the manager still uses quote/acknowledgement prices rather than confirmed fill averages. Full outputs retain exit reasons, orders and fees. Average execution risk/reward is unavailable because index stops do not define a guaranteed option fill risk. Synthetic warm-up, contract selection, missing historical chain state and incomplete fill integration prevent valid optimization.\n')
    add('## Changes and isolated evidence')
    add('\n| Observed defect | Change | Isolated verification / limitation |')
    add('|---|---|---|')
    for row in [
        ('Metadata keyed by strike labels; instrument fallback map absent','trading_manager: create/rebuild instrument lookup; timestamp positive quotes; ignore zero quotes','Tests exercise instrument and label lookup. Historical quote divergence supports relevance; exact historical revision is unknown.'),
        ('Post-loss gate reads missing score and treats confidence as zero','trading_manager: canonical confidence with legacy score fallback','Boundary tests below/at/above threshold. Rejected candidates are not assumed profitable.'),
        ('Profitable locked stop labelled ordinary STOP_LOSS','trade_lifecycle_manager: PROFIT_LOCK after partial profit lock; trading_manager loss counter based on negative P&L','CALL/PUT cases tested. Historical sign override was already absent from working source before this audit; production records untouched.'),
        ('Replay updates next book before dispatching previous frame','scratch/run_fill_simulation_replay.py: dispatch prior frame first','Baseline probe filled at future price 225 instead of causal 200. Guard tests cover clock/frame order.'),
        ('Full payload repeated for each instrument row','parquet_recorder data source: deduplicate seq/time, sort receive order; fast_replay_engine rejects backward events','Raw event dedup/order tests; recorder writes were not rewritten.'),
        ('Aggressive limit remainder filled past its limit; unchanged quotes depleted passive queue; missing depth invented size','fill_simulator: respect limit, return partial, require crossing opposing depth, reject absent depth','BUY/SELL, partial and passive tests. Aggressive remainder is not automatically rested; live fill-state integration remains incomplete.'),
        ('Undated or incorrect option costs','fill_simulator: execution-date fee schedule','Three date boundaries and itemized cost arithmetic tested. Does not replace broker contract notes.'),
        ('Diagnostics read wrong P&L/confidence/audit fields','mongodb_diagnostics: actual schemas, preserve zero','Diagnostics regression tests; database remains read-only.')]:add('| '+' | '.join(row)+' |')
    add('\nThe pre-change working-source snapshot includes the user’s existing edits and is preserved in baseline_source with hashes. Original targeted suite: 46 passed. New regressions run against baseline source: 13 failed, 2 passed, reproducing old defects. Current relevant suite: 73 passed; warnings include existing recorder tasks left pending at test shutdown and deprecations. Tests blocked outbound network, used isolated journals/logs and disabled dotenv credentials. This establishes specific behavior fixes, not production execution safety.\n')
    add('## Winning versus losing conditions')
    add('\nThe original 40-trade cohort had 19 winners, 19 losers and two flat accounting records. Median ADX was 34.80 for winners versus 37.78 for losers; median ATR 22.88 versus 22.97; median confidence 9 versus 8, with substantial overlap. A higher ADX threshold is not justified by these data. Updated descriptive statistics appear below and include today if available. No independent holdout exists.\n')
    for field,groups in summary['comparison'].items():add(f'- {field}: '+ '; '.join(f'{group}: n={v["n"]}, median={fmt(v["median"])}, range={fmt(v["min"])}–{fmt(v["max"])}' for group,v in groups.items()))
    add('\nRSI/EMA/VWAP/PCR, regime, time, duration and stop distance are exposed per trade below rather than treated as independent predictive signals. Missing, stale and differently sampled snapshots prevent a causal ranking. No threshold, sizing or stop/target strategy optimization was applied.\n')
    add('## Remaining barriers to reliable backtesting')
    add('\n1. Recover or obtain complete recordings for other dates, plus historical warm-up candles and option-chain state. Do not alter originals.\n2. Reproduce actual contract selection, decision timestamps, risk state and exits before optimizing.\n3. Integrate broker order acknowledgements, partial fills, fills and reconciliation into position state; quote acknowledgements are insufficient.\n4. Implement and validate a clock-driven late-day exit path during no-feed periods; the historical 19:59 exit remains a material open issue.\n5. Validate recorder finalization and crash recovery; pending-task warnings and missing footers require separate lifecycle reproduction.\n6. Obtain contract notes or fill reports and accessible local historical MongoDB if they exist.\n')
    add('## Trade-by-trade appendix')
    add('\nEvery reconstructed trade follows, including every recorded loss. Classifications describe the strongest supported evidence, not an invented causal explanation. All premiums and P&L are paper values. Complete linked raw signal/snapshot/order fields are in [reconciled_trades.json](reconciled_trades.json). Missing market structure, exact exit indicators, confirmed fills and MFE/MAE are explicitly unavailable when no valid recording exists.\n')
    for i,t in enumerate(trades,1):
        kind,reason=diagnosis(t);signal=t.get('signal') or {};snap=t.get('entry_snapshot') or {};risk=t.get('risk_params') or {};log=t.get('log_match') or {}
        add(f'### {i}. {t["date"]} {t["label"]} — ₹{fmt(t["logged_pnl"])}')
        add(f'\nID `{t["id"]}`; {t["symbol"]}; {t["direction"]}; quantity {t["quantity"]}; {t["mode"]}/{t["status"]}. **{kind}**: {reason}\n')
        add(f'- Signal: {signal.get("setup", "unavailable")}, confidence {fmt(signal.get("confidence"))}; candle {t["candle_signal_time"]}; persisted {t["signal_record_time"]}; candle age {fmt(t["signal_age_seconds"])}s. Signal ID `{t["signal_id"]}`. Link: {t.get("signal_link_method")}; matched ID `{t.get("matched_signal_id")}`.')
        if t.get('duplicate_documents'):add(f'- Persistence discrepancy: `{json.dumps(t["duplicate_documents"])}`. Counted once; source documents preserved.')
        add(f'- Entry {t["entry_time"]} at {fmt(t["entry_price"])}; index {fmt(t["entry_index"])}; order `{t["entry_order"]}`. Exit {t["exit_time"]} at {fmt(t["exit_price"])}; reason {t["exit_reason"]}; source {t["exit_quote_source"]}; order `{t["exit_order"]}`. Exact exit index {fmt(log.get("exit_index_trigger"))}. No confirmed broker execution.')
        rr=None
        if t.get('entry_index') and risk.get('initial_sl') and risk.get('target') and t['entry_index']!=risk['initial_sl']:rr=abs(risk['target']-t['entry_index'])/abs(t['entry_index']-risk['initial_sl'])
        duration=(datetime.fromisoformat(t['exit_time'])-datetime.fromisoformat(t['entry_time'])).total_seconds()/60 if t.get('exit_time') else None
        add(f'- Initial index SL {fmt(risk.get("initial_sl"))}; target {fmt(risk.get("target"))}; stored trailing SL {fmt(risk.get("trailing_sl"))}; planned index reward/risk {fmt(rr)}; duration {fmt(duration)}min. This ratio is not realized option reward/risk. Captured stop updates: {json.dumps(log.get("sl_updates",[]))}. Empty means no captured update, not proof none occurred.')
        add(f'- Signal ADX {fmt(signal.get("adx"))}, ATR {fmt(signal.get("atr"))}, regime {signal.get("regime","unavailable")}, 15m trend {signal.get("tf15_trend","unavailable")}. Prior entry snapshot age {fmt(t.get("entry_snapshot_age_seconds"))}s; PCR {fmt(snap.get("pcr"))}; indicators `{json.dumps(snap.get("indicators",{}))}`.')
        add(f'- Prior exit snapshot age {fmt(t.get("exit_snapshot_age_seconds"))}s; indicators `{json.dumps((t.get("exit_snapshot") or {}).get("indicators",{}))}`. Indicator calculation age may exceed snapshot age, particularly during active-position evaluation bypass.')
        add(f'- Option LTP MFE/MAE relative to recorded entry ₹{fmt(t.get("option_mfe_rupees"))}/₹{fmt(t.get("option_mae_rupees"))}. These excursions use LTP, not executable bid, and inherit entry-price uncertainty. Net/costs: unavailable.')
        if t.get('tick_artifact'):add(f'- [All recorded index/option ticks during this trade]({t["tick_artifact"]}); causal touch details `{json.dumps(t.get("causal_touches"))}`.')
        if log:add(f'- Original log entry line {log.get("entry_line")}, exit line {log.get("exit_line")}, quote line {log.get("exit_quote_line")}; quote-implied gross ₹{fmt(log.get("quote_implied_pnl"))}.')
        add('')
    (OUT/'REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
    print(f'Report contains {len(trades)} trades: {OUT / "REPORT.md"}')


if __name__=='__main__':main()

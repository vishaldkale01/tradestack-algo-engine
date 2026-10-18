# Immediate 1-minute entry-quality research

## Scope and safety

This is a replay/shadow experiment against the frozen `strategy-v2026.10.15` decision pipeline. The experiment monkey-patches `TrendAnalyzer.process_tick` only inside the research process. It does not change live or paper strategy configuration, thresholds, sizing, stops, or risk rules.

Two variants were evaluated:

- **Immediate 1-minute quality:** at the original decision time, reject a directional result when the completed 1-minute data shows either adverse EMA5/MACD-histogram slope or a two-candle exhaustion/rejection structure.
- **Completed 5-minute alignment:** require the most recently completed 5-minute candle direction and close relative to its EMA21 to agree with the trade.

Both variants use only data available at the decision timestamp. No future candle is read.

## October 16 controlled comparison, 09:15-11:40 IST

All variants used session `bfaaa7a63ae8486e96709f63a0f5069f`, 57,579 callback events, 380 analyzer evaluations, recorded warmup, depth-based fills, 100 ms latency, 0.5% depth-exhaustion impact, and recorded fee assumptions.

| Variant | Closed trades | Win rate | Gross P&L | Net P&L after costs | Profit factor |
|---|---:|---:|---:|---:|---:|
| Existing strategy baseline | 2 | 0% | -1,240.50 | -1,459.77 | 0.00 |
| Immediate 1-minute quality | 2 | 50% | -273.00 | -491.05 | 0.51 |
| Completed 5-minute alignment | 2 | 0% | -1,240.50 | -1,459.77 | 0.00 |

The immediate variant rejected the replay signals at 09:33, 09:58, and 10:56. It changed downstream cooldown, active-position, sizing, and drawdown state, producing different entries at 09:46 and 11:07. The result is therefore a full path-dependent counterfactual, not a claim that three losses can simply be removed from the paper trade book.

The completed 5-minute variant retained the two early losing trades at 09:33 and 09:52. It rejected later signals, including the 09:57/09:58 and 10:56 opportunities, after the early losses had already changed risk state. It provided no P&L improvement in this window.

## Original October 16 paper opportunities

At the original timestamps, using only completed 1-minute candles:

- The profitable 09:51 PUT did not show the tested exhaustion pattern and is not rejected by that structural check.
- The losing 09:57 PUT followed a large bearish candle with a much smaller bearish candle whose lower wick exceeded its body. The exhaustion check identifies it at the original entry time.
- The losing 10:55 PUT still appeared bearish at entry. It is rejected only by the momentum-deterioration component; this is less robust evidence than the 09:57 candle structure and requires broader validation.

Waiting for an additional completed 1-minute candle would have rejected both later losses, but it would also delay the 09:51 entry by about one minute and likely erode its small profit. That delayed approach was therefore not promoted.

## Cross-session evidence and limitations

- **October 14, 09:25-10:50:** the immediate gate rejected the known losing 10:46 CALL, but allowed a later 10:49 CALL that remained open at the cutoff. Only one closed trade was available, net -81.17. The window cannot establish performance improvement.
- **October 9, 09:15-10:15:** zero trades were reconstructable and the recording reports missing live-history warmup. It is excluded from performance conclusions.
- The usable sample is two partial sessions. It is too small for threshold selection, statistical confidence, or a production recommendation.
- Replay and paper execution are not fully identical for October 16. The experiment is suitable for hypothesis testing, while exact trade-level parity remains a limitation.
- The replay report currently labels trade setup as `UNKNOWN`; setup-level performance cannot be trusted from these trade rows.
- Recorded fee validation reports a local-versus-broker estimate mismatch. All comparisons used the same fee model, but absolute net P&L retains that limitation.

## Opportunity grouping finding

The 09:52 and 09:58 PUT evaluations belong to the same broad bearish movement but received different `opportunity_id` values. Current grouping is appropriate for fine-grained signal tracing, but it does not provide episode-level analytics and does not prevent repeated entries. A separate, analytics-only `market_episode_id` experiment would measure repeat-entry concentration without changing execution behavior during the observation cohort.

## Recommendation

Do not change `strategy-v2026.10.15` from this evidence. Continue collecting the 15-session paper cohort and run the immediate quality gate in shadow mode. Promote it to a Phase 3 candidate only after it shows, across several complete and replay-valid sessions:

1. improved net expectancy and drawdown after costs;
2. no material rejection of profitable opportunities;
3. stable results by setup and regime;
4. consistent results under trade-path changes; and
5. no dependence on thresholds calibrated to October 16.

The completed 5-minute gate is not preferred: in the controlled October 16 comparison it added confirmation delay and did not improve realized results.

## Verification

- Focused research tests: **2 passed**.
- Full suite: **168 passed**, zero failures.
- Warnings are existing/deprecation and synthetic-test NumPy warnings; no test failed.

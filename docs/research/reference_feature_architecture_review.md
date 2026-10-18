# Quantitative features and architecture review

Review completed: 2026-10-03. Project: algo-execution-service, development/paper mode.

This is a research and implementation proposal. No strategy, risk limit, execution behavior, database schema, or configuration has been changed by this review. Paths and findings refer to the current working tree, including the earlier replay work.

The supplied AGENTS.md invariants govern any subsequent implementation: strategy thresholds and filter order, current risk limits and ATR lifecycle multipliers, bounded/nonblocking persistence, unavailable-price handling, BSON compatibility and IClock parity remain authoritative. The strategy names in those instructions differ from the class names found in the working tree; record that naming discrepancy and preserve the actual existing behavior rather than rename or replace strategies. Likewise, the instructions mention 112 tests while the earlier suite run discovered 118: use the actual collected suite, not a fixed historical count. Active experimental overlays require separately agreed scope; the recommendations here authorize no implementation.

## Decision

The best near-term investments are **data correctness and freshness, liquidity-aware contract selection, and execution-cost measurement**. Next, test weighted order-book imbalance and a microprice proxy in shadow mode. Hawkes intensity and Hurst estimates are research candidates; neither has evidence of profitable incremental value for this engine yet.

Do not promise a Sharpe increase or win-rate improvement from these references. No calibrated, complete, multi-session out-of-sample experiment was available for this review. Every numerical example below is either calculated from the supplied payload or explicitly illustrative. Adoption thresholds are proposed experimental criteria, not expected returns.

The system is a broker-feed, asynchronous trading application. These methods can improve its decisions without treating it as an exchange-colocated HFT system.

## Source coverage and evidence boundaries

All ten files under `ref/` were inventoried: six PDFs and four data examples. Searchable PDFs were extracted for subject review; relevant equations, methodology and limitations were examined. The 595-page Johnson PDF is image-only: its contents and selected relevant pages were reviewed visually, not every page. The booklet's explanatory and payoff pages were also visually checked.

| ID | Source and relevant locations | What it supports |
|---|---|---|
| J | [Barry Johnson, Algorithmic Trading & DMA](<./ref/Barry Johnson - Algorithmic Trading & DMA.pdf>), printed pp. 120, 123, 127; 239–243; 293–296; 325. PDF page = printed page + 20. | TWAP/VWAP/POV, depth, aggressiveness, temporary/permanent impact, operational capacity. |
| O | [Bank Nifty booklet](<./ref/Nifty_Bank_Option_Strategies_Booklet.pdf>), PDF pp. 3–27. | Expiry payoff, premium and break-even arithmetic, long/short options and combinations. It does **not** establish the proposed 0.45–0.65 delta band, a theta cutoff, or empirical Greek-selection alpha. Its examples use an old 25-unit lot. |
| T | [NSE Technical Analysis workbook](<./ref/TA_wrkbk.pdf>), pp. 46–52, 79–80, 89–94, 123. | Key levels, momentum, indicator interpretation, avoiding redundant confirmations. |
| H | [Bacry, Mastromatteo and Muzy, Hawkes processes in finance](<./ref/researchPepers/Hawkesprocessesinfinance.pdf>), PDF pp. 3–5, 21–23, 29–30, 35, 40–42. | Conditional intensity, kernel stability, likelihood, financial applications, seasonality and throttled-data limitations. |
| I | [Tóth et al., Anomalous price impact and the critical nature of liquidity](<./ref/researchPepers/76-2011-anomalous-price-impact-and-the-critical-nature-of-liquidity-in-financial-markets.pdf>), PDF pp. 2, 5–6, 10–12. | Concave metaorder impact and latent liquidity. Not a calibrated Bank Nifty option fill model. |
| L | [Lillo, Mike and Farmer, A theory for long-memory in supply and demand](<./ref/researchPepers/TheoryForLongMemory.pdf>), PDF pp. 1, 8–10. | Persistence of **order signs**, order splitting, DFA, estimation uncertainty. It does not demonstrate a profitable candle-price Hurst gate. |
| D | [rowmessage.json](<./ref/rowmessage.json>), [option_chain.json](<./ref/option_chain.json>), [option_contract.json](<./ref/option_contract.json>), [historicalCandle.json](<./ref/historicalCandle.json>) | Actual schema examples, not synchronized historical observations or current contract specifications. |

Primary external checks: [Upstox V3 feed](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/), [option chain](https://upstox.com/developer/api-documentation/get-pc-option-chain/), [option contracts](https://upstox.com/developer/api-documentation/get-option-contracts/). These document the feed and contract fields; unit conventions still require explicit adapter validation. Supplemental microstructure sources: [Cont, Kukanov and Stoikov](https://arxiv.org/abs/1011.6402), and [Stoikov's microprice paper](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2970694). These are additional references, not files supplied in `ref/`.

## Current implementation: important findings

1. **All 11 strategy classes are present**, evaluated in the existing order in `app/analyzer/trend_analyzer.py`: ImpulseScalp, TrendPullbackContinuation, CprBounce, VwapBounce, EmaRetest, SupertrendReversal, InsideBarBreakout, BreakoutRetest, CompressionBreakout, DojiReversal and ReversalFormation. Preserve this list, precedence, current exception rules, scoring and existing filters in the baseline.
2. **OBI already exists.** `app/analyzer/filters.py::check_l2_dual_guard` uses top-five `(bid_qty-ask_qty)/(bid_qty+ask_qty)`, plus an absolute spread limit. Defaults in this function are +0.15 imbalance and ₹3.50 spread; the guard is optional and normally scoped to VWAP_BOUNCE. Current deployed values have not been inferred from these defaults.
3. **Delta selection already exists.** `UserTrader.handle_signal` targets absolute delta 0.65, with rounding fallback. `MarketDataService.extract_target_strikes` first selects near 0.50 using spread/POP screening, then adds ATM and up to ten strikes either side. Final selection does not guarantee that all those extra candidates passed the earlier quality screen. Improve a shared candidate policy rather than add another disconnected selector.
4. **Greeks are lost between raw input and decision metadata.** The chain extractor retains delta, OI and LTP, but not theta, gamma, vega or IV. The streaming callback updates LTP and depth, not the sample's live `optionGreeks`. The manifest's contract records currently retain delta/OI/LTP, not the full Greek set or lot/tick/freeze constraints.
5. **The execution integration point is UserTrader.** No `PositionManager(...)` or `OptionChainManager(...)` construction was found in `app/`. They are imported into the trader, which contains its own active entry/exit/selection logic. Modifying only those service classes would not establish a working feature on this path.
6. **PositionManager's “OFI” is static queue imbalance, not event-flow imbalance.** Its PUT branch treats bid-heavy depth oppositely to CALL depth. On the selected option's own book, both BUY_CALL and BUY_PUT buy a premium: a bullish PUT-premium imbalance must not be inverted as though it were a bullish underlying signal. Treat this as a separate integration/correctness issue before reusing that gate.
7. **Volume correctness needs a separate repair review.** The supplied option candle uses `vol`; the trading callback reads `c.get('volume', 0)`. The index sample has no traded-volume field, and historical index candles show zeros. `calculate_vwap` adds the whole candle volume on every evaluation, while `process_tick` can replace the same timestamp's candle repeatedly. Enabling a volume alias without correcting accumulation could double-count repeated snapshots. A cash-index price is not an exchange-traded order book with native turnover; choose and disclose any futures/constituent volume proxy.
8. **Risk-size capability is not connected to the entry quantity path.** No call site for `RiskEngine.calculate_trade_size` was found under `app/`. Actual quantity uses configured lots times a multiplier, rounded **up** to a full lot with at least one lot. A 0.5 multiplier on one 30-unit lot therefore still orders 30. Daily-loss and unresolved-price locks do exist and remain authoritative.
9. **Fill simulation is already substantial but not calibrated evidence.** It supports latency, book sweeps and dated fee estimates. Beyond displayed depth it fills the remainder using a linear overrun penalty. That is modeled liquidity, not an observed fill. Replay currently forces market entries where live entry code may submit a buffered limit. These existing differences must be disclosed before comparing execution improvements.
10. **Replay support is not proof of full fidelity.** Missing historical manifests remain a blocker. Recorded strategy constants are captured but `apply_config_snapshot` restores trader/analyzer dictionaries, not necessarily every class-level `Config` constant. The callback advances simulator time before the public callback updates the shared clock; review boundary ordering before adding event-time-sensitive features. Snapshot application, warmup, freshness and configuration need explicit parity tests.

## Payload audit

`rowmessage.json` is a Python dictionary literal with single quotes, not valid JSON. It was inspected with `ast.literal_eval`, never `eval`; production parsing should continue to use genuine decoded feed objects/JSON. There are three instruments in that sample, only one of them an option with five-level depth.

The chain contains 137 rows for expiry 2026-02-24; the contract example contains 906 entries. These examples cannot reconstruct September/October chain state. The streaming IV example is approximately 0.1105 while chain examples use values such as 11.12; they are not a matched observation of the same contract at the same instant. This strongly motivates provider-specific IV normalization, not a magnitude-based heuristic. Retain original units alongside normalized units. Likewise verify theta day convention, vega unit, quantity units and tick-size scaling before calculating costs or exposure.

The sample supplies bid/ask prices and quantities, last price/time/quantity, cumulative volume, OI, Greeks and timestamps. It supplies no individual resting order IDs, cancellation messages, queue priority, aggressor flag, or guarantee that every exchange event is delivered. Book differences are **observed changes**, not identifiable fills/cancels. `tbq/tsq` cover a different depth scope from the five displayed levels; do not interchange them.

## Recommended enhancements

### 1. Event-time feature snapshots and freshness qualification — implement first

**Source:** D; J's execution/infrastructure discussion; H's warning about data aggregation.

**Current state vs gap:** Raw payload recording and chain manifests exist, but decision-ready Greeks, per-field freshness, canonical volume and source lineage are incomplete. Other models depend on this layer.

**Formulation:** Each normalized value carries `source`, `observed_at`, `received_at`, `available_at`, `sequence`, `unit`, and validity. At decision time t, use only updates available by t; age is `t - field_available_at` for decision availability, with separate source age when trustworthy. A model-specific quality predicate checks finite values, noncrossed positive quotes, monotone book levels, nonnegative quantities, source age and sequence gaps. For cumulative volume, use `dV=max(0,V_t-V_prev)` only after checking session reset/reconnect; the first snapshot initializes the baseline. Do not interpret dV as a count of individual trades.

**Blueprint:** Create `app/services/market_features.py` for typed immutable snapshots and provider normalization. Integrate at `UserTrader.on_market_data`, after the correct event clock is set. Extend `market_data_service.py`, `session_manifest.py`, and `scripts/run_session_backtest.py` to retain complete dated contract metadata and as-of state. New features return UNAVAILABLE on bad inputs in shadow mode; they do not silently replace baseline inputs with zero. Put volume/VWAP repairs in their own reviewed change because they can alter existing strategy outputs.

**Expected performance impact:** No estimable Sharpe/win-rate delta. Measurable benefit is eliminating decisions using mislabeled, unavailable or future feature values. Test 100% provenance on new features and zero future-data violations. Measure runtime overhead rather than promise HFT latency.

**Risk / complexity:** Medium / Medium. Highest prerequisite value.

### 2. Weighted OBI plus observed quote-flow imbalance

**Source:** J pp. 239–240, D; supplemental Cont–Kukanov–Stoikov for OFI.

**Current state vs gap:** Extend the existing unweighted, single-snapshot OBI guard with persistence, price-aware changes and freshness. A new static OBI function alone duplicates existing functionality.

**Formulation:** For five valid levels, positive fixed weights w_i (initial research baseline: 1/i):

`OBI_w = sum_i w_i(B_i-A_i) / sum_i w_i(B_i+A_i)`.

For best bid b, ask a, bid quantity B and ask quantity A, successive observations n give:

`e_n = 1[b_n>=b_(n-1)] B_n - 1[b_n<=b_(n-1)] B_(n-1) - 1[a_n<=a_(n-1)] A_n + 1[a_n>=a_(n-1)] A_(n-1)`.

Aggregate e over a past-only window and divide by average depth. Call it sampled quote-flow imbalance: conflation can hide intermediate activity. Smooth with an event-time EWMA, `z_t=exp(-dt/tau)z_prev+(1-exp(-dt/tau))x_t`; require persistence before treating it as corroboration. Reject/reset observations after gaps rather than claim to know intervening order flow.

From the supplied option: total displayed bids=510, asks=420, so unweighted OBI=0.09677. Best-level imbalance=0.42857. Their disagreement is exactly why one top-level ratio should not be treated as proof of breakout pressure. Under the function's default 0.15 threshold, the full-depth imbalance fails; spread=1.60 passes its default spread limit.

**Blueprint:** Create `app/analyzer/microstructure.py` with bounded per-contract state. Feed it canonical snapshots from feature layer #1. Add a shadow overlay at the existing L2 gate in `trading_manager.py`; reuse `filters.py` for opt-in validation. Share the same module if PositionManager is later wired in. Record baseline outcome, feature values and hypothetical rejection separately.

**Expected performance impact:** Unknown Sharpe/win-rate change. Hypothesis: less adverse selection for existing entries, at the cost of missed trades. Compare next-1s/5s/30s signed midpoint markouts and paired net P&L, including rejected opportunities. Each 0.50 option point of genuine execution improvement is ₹15 at the example's 30-unit lot, before incremental fees; this is arithmetic, not a forecast.

**Risk / complexity:** Medium / Medium. Snapshot spoofing, stale books and option/underlying sign confusion are key failure modes.

### 3. Microprice proxy and displayed-depth depletion warning

**Source:** J's book mechanics; D; supplemental Stoikov. The simple weighted midpoint below is a proxy, not the full transition-calibrated microprice estimator.

**Current state vs gap:** No microprice/depletion feature is connected to the trader. Five-level snapshots permit a liquidity-pressure proxy, not actual queue position or institutional stop-run identification.

**Formulation:** `m=(a+b)/2`; `micro_proxy=(a*B+b*A)/(B+A)`; normalized pressure `u=(micro_proxy-m)/(a-b)`. The sample gives midpoint=537.65 and proxy=537.99286: a +0.34286-point tilt, still below the 538.45 ask. It does not establish a profitable market buy after spread and costs.

Track size at the **same price**, not just the same depth index. Estimate displayed depletion `d_t=EWMA(max(0,Q_prev(price)-Q_t(price))/dt)` and conditional time-to-empty `Q_t(price)/d_t`; mark it unavailable when the level leaves visibility or price moves. Replenishment is a separate feature. Fit past-trained probabilities for the next midpoint move using imbalance, spread and observed depletion, with held-out calibration. These probabilities cannot identify whether size disappeared through execution, cancellation or an unobserved update.

**Blueprint:** Add state/functions to `microstructure.py`; create `app/services/execution_policy.py` to score urgency for an already-generated entry or exit. In the first phase log pre-breakout pressure only. Generating an entry before any of the 11 strategies authorizes one would change strategy semantics and is outside the additive constraint.

**Expected performance impact:** No estimated Sharpe/win-rate delta. Measure incremental markout/Brier-score improvement versus plain OBI and midpoint baselines, then execution savings after latency. A proxy that moves by less than the spread may have zero monetizable edge.

**Risk / complexity:** High / Medium–High. Keep shadow until timestamp resolution and held-out calibration support it.

### 4. Liquidity-aware execution, calibrated impact and transaction-cost attribution

**Source:** J pp. 120/123/127 and 293–296; I pp. 2, 5–6 and 10–12; D.

**Current state vs gap:** Depth sweeps, fee estimates and latency already exist. The extrapolated depth-exhaustion fill uses a fixed impact fraction, and execution assumptions differ between replay and live paper paths. There is no demonstrated option-specific impact calibration.

**Formulation:** For executable slices, `P_book=sum(p_i*q_i)/sum(q_i)`. For a full fill, implementation shortfall in rupees is `side*Q*(P_fill-P_decision)+fees`, with side=+1 for buys and -1 for sells. Report unfilled quantity and opportunity cost separately.

The paper's candidate metaorder relationship is `I_rel=Y*sigma_h*sqrt(Q/V_hat_h)`, or `I_pts=m*I_rel`. Fit Y, horizon and exponent on matching instruments, expiry buckets and participation rates. `V_hat_h` must be a forecast based on past data; do not use the completed day's volume in a historical decision. The paper's latent book is not the visible five-level book. Its square-root law cannot automatically replace instantaneous option-book walking or guarantee lower exit slippage.

Use book-walk cost plus a **separately calibrated residual** for latency/unobserved liquidity, avoiding double-counting spread and impact. If displayed depth is insufficient, report a modeled bound or unfilled remainder instead of treating extrapolation as observed liquidity. Preserve `fill_source=SIMULATED`, model version and assumptions.

For larger positions only, candidate child size: `q_child=L*floor(min(q_remaining, rho*DeltaV_observed, depth_cap, freeze_limit)/L)`. TWAP supplies time quotas, VWAP uses a forecast volume profile, POV uses observed participation. At one lot there is usually no legal way to split further. Scheduled execution must never delay mandatory risk exits, EOD flattening or kill-switch actions. Passive orders need cancel/replace/deadline and nonfill accounting; snapshot depth cannot prove one's queue fill.

**Blueprint:** Create `app/services/execution_policy.py` and `app/services/execution_costs.py`; integrate policies into `UserTrader`'s actual order-submission sites and `fill_simulator.py`. Reuse in `position_manager.py` if that service becomes active. Add cost attribution to replay reporting and later broker execution telemetry; paper fills alone cannot validate actual slippage savings.

**Expected performance impact:** Unknown Sharpe/win-rate delta. Example: a genuine 1-point exit improvement saves ₹30 for 30 units; child-order fees and delayed exit losses can exceed it. Compare median and p95 shortfall, fill rate, delay, residual exposure, fee totals and net expectancy. Better cost modeling may lower reported backtest profit while making it more credible.

**Risk / complexity:** High / High. Prefer TCA and cost bounds before slicing or adaptive execution.

### 5. Hawkes activity stress and cooldown extension

**Source:** H pp. 3–5, 21–23 and 29–30; D.

**Current state vs gap:** Cooldown depends on recent losses and configured minutes; risk locks are already present. No calibrated event-arrival model exists. The feed lacks a complete labeled transaction/order-event stream.

**Formulation:** Start with a clearly defined **observed event**: a valid quote-price change or a detected cumulative-volume increase, not every websocket message. Do not label these institutional trades. With exponential kernels:

`lambda_i(t)=mu_i(time_of_day)+sum_j sum_(t_k^j<t) alpha_ij*beta_ij*exp(-beta_ij*(t-t_k^j))`.

For one kernel, retain `x(t+dt)=x(t)*exp(-beta*dt)` and increment x at an event; evaluate the pre-event intensity without including that event. Here alpha is integrated excitation; require alpha<1 in one dimension, or spectral radius of the integrated kernel matrix<1 in multiple dimensions. With an alternative amplitude convention the branching ratio changes, so record the convention.

Fit on past complete sessions using point-process log-likelihood; compare against time-of-day Poisson and simple EWMA count/volatility baselines. Evaluate held-out likelihood and time-rescaling residuals. Handle equal timestamps/conflation explicitly; do not invent random within-message transaction times. Infer no institutional identity or manipulation intent from high intensity.

Let `stress=lambda/mu` after seasonal normalization. A research risk multiplier could be `f=clip(1/(1+k*max(stress-1,0)),0,1)`, with k fitted only on training data. Allow re-entry only when the existing cooldown has expired **and** stress has stayed below an exit threshold for a specified event-time duration. This extends existing safeguards; it never shortens an existing cooldown or unlocks a risk lock. When data/model quality fails, the new overlay is unavailable and existing controls still apply.

**Blueprint:** Create `app/analyzer/arrival_intensity.py` and an offline fit/evaluation script under `scripts/`. Feed events via the canonical feature layer; consume a frozen-version stress snapshot in a new `risk_overlay.py` used by `UserTrader`. Store parameters, training cutoff, intensity state and warmup requirements in the manifest.

**Expected performance impact:** No credible numerical Sharpe/win-rate uplift. Hypothesis is reduced tail loss and clustered stop-outs, potentially fewer profitable momentum entries. Compare tail loss and lost opportunity against EWMA; Hawkes should not ship merely because it fits in-sample data better.

**Risk / complexity:** High / High. Defer behind simpler liquidity and volatility baselines.

### 6. Greek- and cost-aware strike ranking

**Source:** D provides the Greeks; O motivates payoff/exposure awareness, not this selector; J motivates cost-aware implementation. The 0.45–0.65 band is the user's research hypothesis.

**Current state vs gap:** Replace neither strategy nor direction. Improve the existing 0.65 target and 0.50 subscription preference with one optional ranker over valid, currently observable candidates. Persist all candidate rejection reasons.

**Formulation:** For CE use positive delta; for PE use `abs(delta)` for the band but retain signed delta in pricing. Candidate eligibility: selected direction, correct dated expiry, `0.45<=abs(delta)<=0.65`, executable quotes, valid units, affordable full lot, sufficient liquidity and fresh Greeks. Treat missing/zero Greeks as unavailable, not automatically cheap or safe.

For a scenario h: `dC_k ~= delta_k*dS + 0.5*gamma_k*dS^2 + vega_k*dIV + theta_k*dt`, with dIV and dt expressed in the Greek provider's verified units. Rank using expected/scenario premium move minus expected round-trip costs and downside penalties; an example normalized objective is `score_k=(expected_dC_k-cost_k)/max(stress_loss_k,epsilon)`. Without a validated underlying-move forecast, use this as scenario ranking rather than claimed expected return.

Build IV skew at a fixed expiry on log-moneyness or delta, with robust fitting and minimum coverage. Compare a candidate's IV with a matched smile, not arbitrary CALL–PUT IV differences. Vega penalizes costly IV risk; low vega or low IV alone is not an edge. Delta is not the strategy's win probability, and provider POP is not an empirically measured intraday success rate.

**Blueprint:** Create `app/services/strike_selector.py`; wire into `UserTrader.handle_signal`. Extend `market_data_service.py`, `market_features.py` and `session_manifest.py` so live and replay rank the same as-of candidate set. Return a recommendation and reasons; baseline selector remains the default behind a feature flag. If no candidate passes in enabled mode, reject explicitly or use a separately specified fallback—never silently violate the delta/quality constraints.

**Expected performance impact:** No measured Sharpe/win-rate delta. Illustrative delta-only arithmetic: a 20-point favorable underlying move yields about 9–13 premium points across delta 0.45–0.65 before gamma, IV, theta and costs; that is exposure, not profit evidence. Compare same-signal, same-timestamp paired strike outcomes, capital usage, fees and tail loss.

**Risk / complexity:** Medium–High / Medium. High practical priority after data qualification.

### 7. Horizon-aware theta and volatility-crush protection

**Source:** D's theta/vega/gamma/IV; O's premium/payoff framing. No universal afternoon threshold is established by the supplied booklet.

**Current state vs gap:** Time-of-day entry and EOD safeguards exist. They do not quantify premium decay relative to expected holding time or IV-reversion risk.

**Formulation:** For a long option, after confirming Greek units, `decay_cost=max(0,-theta_day)*holding_calendar_days`; `iv_stress_cost=max(0,-vega*dIV_stress)`. Compare their sum plus spread/fees against a validated directional premium edge, or report the ratio in shadow mode if no validated edge exists. Near expiry, use full repricing or conservative scenarios because local Greeks can become inaccurate. Time of day alone does not imply a fixed decay rate.

For illustration only, a verified theta of -24 premium points per calendar day corresponds to about 0.50 point over 30 calendar minutes: `24*30/1440`. At 30 units that is ₹15 before other effects. Do not divide by 375 trading minutes unless the vendor convention explicitly calls for it.

**Blueprint:** Add `app/analyzer/option_exposure.py`; use its snapshot in `strike_selector.py` and an optional entry overlay in `trading_manager.py`. Keep initial use to entry eligibility/ranking. Modifying running positions' stops would be a separate exit-policy experiment and may not relax existing stops.

**Expected performance impact:** Unknown Sharpe/win-rate delta. Potential benefit is lower decay/IV-crush drag; measure net expectancy by holding horizon and time-to-expiry. Tight filters may remove valid late-session opportunities.

**Risk / complexity:** Medium / Medium. Unit validation is mandatory.

### 8. Persistence estimates: short-memory baseline first, Hurst research second

**Source:** L pp. 1, 8–10; T's trend/context discussion.

**Current state vs gap:** Current regime labels are ADX-based; EMA trends, patterns and structure already overlap with trend evidence. Candle history is capped at 300. No Hurst estimator exists. The reference's persistence is in order signs, and it explicitly discusses liquidity adjustments that prevent easy price predictability.

**Formulation:** Start with completed 1-minute log returns `r_t=log(C_t/C_(t-1))` and autocorrelation `rho(k)=cov(r_t,r_(t-k))/var(r_t)` for a small preregistered lag set. Evaluate sign-persistence separately. A DFA candidate centers returns, integrates the centered sequence, detrends blocks of size s and estimates `F(s) proportional to s^H`. Do not apply a stationary-return H threshold blindly to raw price levels or integrate an already-integrated price series twice.

Under the paper's stationary long-memory assumptions, `rho(k)~k^-gamma` and `H=1-gamma/2`. This is not an identity for every financial return series. Require intervals, adequate scale separation, minimum samples, and null tests with short-memory/heavy-tailed alternatives. A 300-candle intraday estimate is weak evidence of genuine long memory. Use a separate, bounded, multi-session research buffer with explicit overnight/session treatment; do not extend or mutate the baseline strategy's candle history silently.

**Blueprint:** Create `app/analyzer/persistence.py`. Update only on new completed bars, log estimates/uncertainty through diagnostics, and compare incremental predictive value against the existing ADX/HTF features. If justified later, an overlay can veto an existing trend strategy in reliably mean-reverting conditions; it cannot manufacture a new signal or suppress reversal strategies through an indiscriminate global trend gate.

**Expected performance impact:** No defensible win-rate/Sharpe delta; persistence may add no independent information. Evaluate net paired outcomes and confidence bounds against ADX-only, not an assumed H>0.5 trading rule.

**Risk / complexity:** High / Medium–High. Lower priority than execution/data improvements.

### 9. Lot-aware risk composition and independent-confluence auditing

**Source:** J's risk/cost tradeoffs, T pp. 79–80 on complementary evidence; D's lot/freeze metadata. The risk composition below is an engineering design, not a formula claimed from those sources.

**Current state vs gap:** Existing hard risk gates must stay first. Upward lot rounding prevents small multipliers from reducing a one-lot trade. Multiple correlated technical indicators already contribute to scoring, so adding further momentum votes can create false confidence.

**Formulation:** Preserve base quantity Q_base and risk budget R_base. Compute optional overlay factors in [0,1], using a conservative composition such as `f=min(f_liquidity,f_volatility,f_intensity,f_greeks)`. Calculate contract-unit quantity `Q=L*floor(min(Q_base,R_base*f/loss_per_unit,liquidity_cap)/L)`. If Q<L, do not force a minimum one-lot entry; the enabled overlay recommends skipping. Estimate loss_per_unit in **option premium rupees**, including exit costs and scenarios; do not subtract an underlying-index stop from an option premium. Never expand Q above baseline or loosen a daily-loss/kill-switch/unpriced-exit block. Emergency exits cannot be blocked by entry filters.

For confluence, retain strategy scores unchanged and log feature families separately: price/trend, volume quality, microstructure, option exposure and execution costs. Measure conditional/ablation value and correlation. Key-level proximity can be `min_j(abs(S-level_j))/ATR`, using levels known at decision time. Do not award multiple new points for several transformations of essentially the same momentum input.

**Blueprint:** Create `app/services/risk_overlay.py`; integrate after the existing risk check and before order sizing in `UserTrader`. Share an optional quantity calculator with PositionManager only when its call path is established. Add explanatory shadow fields through `app/analyzer/diagnostics.py` and replay reports. Keep the external Mongo trade/signal schema and ObjectId conventions intact; store experimental diagnostics in a versioned sidecar keyed by existing signal/trade IDs until consumers are reviewed.

**Expected performance impact:** No measured Sharpe or win-rate change. The mechanical guarantee is bounded requested size under enabled overlays. At one lot, a 50% desired cut must become zero lots rather than an unchanged full lot. Measure exposure-adjusted drawdown alongside missed opportunities; reduced P&L volatility alone is not proof of better alpha.

**Risk / complexity:** Medium–High / Medium. Test sizing and hard-limit invariants before enabling any dynamic risk feature.

## Additive architecture and parity contract

Use one public callback and one UserTrader. Proposed data flow:

`recorded/live input -> ordered public callback -> event clock + canonical as-of snapshots -> bounded feature state -> unchanged 11-strategy baseline -> existing hard risk checks -> optional entry/size/execution overlays -> existing order lifecycle -> versioned audit sidecar`.

Modes per feature: OFF, SHADOW, ENFORCE. Default OFF; the first enabled mode is SHADOW. OFF and SHADOW must produce identical baseline signals, selected contracts, quantities, orders, fills and risk states. ENFORCE is expected to change decisions, but only inside approved constraints. Do not call an active new veto “behavior unchanged.”

Store immutable feature snapshots and model/config hashes. Use injected IClock and causal received/available times for decay, freshness and deadlines; never wall-clock time inside new decision mathematics. Define ordering for equal timestamps by recorded sequence, including when a simulated order arrives at the same instant as a quote. Define restart/reset and warmup behavior explicitly. A truncated replay needs pre-window state; resetting Hawkes/Hurst at 09:30 cannot represent 09:30 live state after an earlier warmup.

Keep new per-tick computations bounded: five-level sums and exponential recursions, per-contract state with eviction; no dataframe rebuilding or model fitting in the websocket callback. Fit parameters offline. Compute bar features once per completed bar in the new sidecar without changing baseline evaluation frequency. Benchmark p50/p95/p99 callback cost, queue delay and drops; use measured budgets, not a fabricated microsecond promise.

Do not duplicate entry/exit logic into a research engine. Route any eventual shared helper through the active UserTrader path, and establish actual use of PositionManager before moving functionality there. Keep the existing Mongo identity/types and structural simulated-fill marker.

## Validation and rollout

1. Capture complete sessions with raw events, observed/source/receive times, feed mode, gaps/reconnects, full as-of chain/Greeks, dated contract constraints, effective config/constants and code/model versions. Old static examples cannot repair absent historical state. One Monday session validates plumbing, not trading edge.
2. Independently review volume/VWAP, configuration restoration, clock ordering and actual execution-policy differences. These are baseline correctness questions; do not hide them inside feature implementation.
3. Implement snapshot quality and shadow liquidity/Greek diagnostics. Unit cases include crossed/zero/stale books, strings/aliases, missing Greeks, IV conventions, negative PUT delta, session volume resets, zero index volume, partial data and instrument changes.
4. Prove OFF/SHADOW equality at multiple replay speeds and batch sizes. Compare ordered signal outcomes, contract choices, quantities, orders, fills, fees and risk state; normalize nondeterministic IDs only for comparison, never erase meaningful causal ordering.
5. Use chronological train/validation/test sessions, purge overlapping forward labels and embargo by the maximum label/holding horizon. Include expiry and non-expiry regimes. Tune only on training/validation; record every attempted feature/threshold to control selection bias.
6. Run paired baseline/feature replay on the same events, with fees, latency, missed fills, unfilled opportunities and unchanged risk limits. Group uncertainty by trading day using block/bootstrap methods that respect serial dependence; do not treat thousands of correlated ticks as thousands of independent trials. Report net expectancy, daily-return Sharpe where sample size permits, drawdown, turnover, win-rate percentage-point change, missed trades, median/p95 execution cost and sample sizes. Use sensitivity to latency, stale depth and costs.
7. Promote only one overlay at a time after held-out value survives uncertainty and cost stress. Simulator execution improvements require later observed execution-cost evidence; paper-mode profits cannot validate real broker slippage.

## Recommended order

Review verification: all nine recommendations contain the six requested fields, and all ten local source links resolve. The full suite run on 2026-10-03 collected 118 tests: 117 passed and the outage tick-latency test failed its per-tick timing assertion. That same test passed when rerun alone. This suggests timing sensitivity but does not establish the cause or erase the full-suite failure. No application code was changed to accommodate it, and the suite is not reported as entirely green. Commands used: `python -m pytest tests/ -v --import-mode=importlib` and the isolated `test_05_sustained_ticks_during_outage_latency_profiling`. The import mode avoids collisions with baseline test copies under scratch.

| Priority | Work | Release criterion |
|---|---|---|
| P0 | Session/data normalization, freshness and baseline parity review | Valid session; causal inputs; shadow leaves baseline decisions unchanged. |
| P1 | TCA, lot-aware risk composition, full Greek capture and shared strike ranking in shadow | Auditable costs/exposures and hard-limit/lot invariants. |
| P2 | Weighted OBI, microprice/depletion diagnostics, theta/IV scenarios | Held-out incremental benefit beyond existing L2/ADX and realistic costs. |
| P3 | EWMA stress baseline, then Hawkes; short-lag autocorrelation, then DFA/Hurst | Beat simpler baselines with stable calibration and uncertainty estimates. |
| Deferred | Multi-leg spreads, autonomous pre-breakout entries, large-order TWAP/VWAP/POV | Separate lifecycle/risk scope and evidence that position size/urgency justifies them. |

The immediate recommendation is to prepare **data/feature observability and shadow strike/liquidity comparisons**. Preserve the 11-strategy engine and its current hard limits. Advanced models become justified only after the captured data can distinguish their incremental benefit from schema errors, stale context and optimistic execution assumptions.

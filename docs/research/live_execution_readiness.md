# Live execution readiness

Live routing is unavailable in the dashboard pending broker lifecycle verification.
Paper and Virtual are aliases; the dashboard displays Paper only and normalizes
the legacy VIRTUAL default to PAPER.

## Confirmed blockers

- In UserTrader's entry path, a successful non-simulator order response creates an
  OPEN trade using cached option LTP, without confirming broker filled quantity
  and average execution price. Order acknowledgement is not fill confirmation.
- `sync_simulated_order_fills` explicitly operates only on the replay simulator;
  it does not reconcile broker order history.
- The ordinary exit path marks a trade CLOSED using a quote after order
  submission. Live exit completion and partial fills need broker reconciliation.

A user confirmation dialog alone cannot address these issues. Before enabling
LIVE, implement and test pending orders, partial/rejected/cancelled fills,
broker-priced entry and exit accounting, and restart reconciliation using a
mock broker. Enabling the mode must then require explicit per-session confirmation.

## Existing loss controls

- Daily realized P&L (paper net P&L after estimated costs) is checked against
  capital multiplied by max_daily_loss. At or below the negative limit, the
  risk engine blocks new entries. This is not an unrealized-equity stop.
- Stop-loss cooldown defaults to five minutes.
- Optional dynamic cooldown is five minutes after one consecutive stop loss,
  twenty minutes after two or more, and one minute otherwise.
- Following two consecutive losses and a stop-loss timestamp, score below nine
  blocks recovery entries even after cooldown.
- Unpriced exits block new entries until reconciliation.

The dashboard now names the daily loss setting as an entry block and displays
its currency amount in the pre-start review. These changes do not modify the
strategy or reset existing locks.

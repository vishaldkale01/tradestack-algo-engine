import os
import sys
import re
import json
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")

def parse_full_trade_table():
    log_file = "logs/trading_2026-08-18.log"
    print(f"Extracting complete trade table from {log_file}...")

    # Pattern for Trade Entry
    entry_pattern = re.compile(
        r"\[(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\].*?Placed\s+(PAPER|LIVE)\s+Entry Order\s+([^\s]+)\s+for\s+([^\s]+)\s+@\s+Rs\.([\d\.]+).*?(\d+)\s+lots"
    )
    # Alternative Entry pattern
    entry_alt_pattern = re.compile(
        r"\[(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\].*?ENTRY\s+Order Placed\s+([^\s]+)\s+([^\s]+)\s+([A-Z_]+)\s+Qty:(\d+)\s+@\s+Rs\.([\d\.]+)"
    )
    
    # Pattern for Exit
    exit_pattern = re.compile(
        r"\[(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\].*?EXIT Trade CLOSED\s+\(([A-Z_]+)\)\s+PnL:\s*([\-\d\.]+)\s+\|\s+OrderID:\s*([^\s]+)"
    )

    # Signal details before entry
    last_signal = {}
    signal_pattern = re.compile(
        r"\[(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\].*?\[ANALYSIS\]\s+([^:]+):\s+(BUY_CALL|BUY_PUT)\s+\|\s+Setup:\s+([^\s|]+)\s+\|\s+Score:\s+(\d+)\s+\|\s+Vol:\s+([\d\.]+)x"
    )

    trades = {} # order_id -> trade dict
    current_active_order = None

    with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            sig_m = signal_pattern.search(line)
            if sig_m:
                last_signal = {
                    "time": sig_m.group(1),
                    "action": sig_m.group(3),
                    "setup": sig_m.group(4),
                    "score": int(sig_m.group(5)),
                    "vol_ratio": float(sig_m.group(6))
                }

            # Check Entry
            if "ENTRY" in line or "Entry Order" in line:
                m1 = re.search(r"Placed\s+(PAPER|LIVE)\s+Entry Order\s+([^\s]+)\s+for\s+([^\s]+)\s+@\s+Rs\.([\d\.]+)", line)
                if m1:
                    time_str = line[1:24]
                    order_id = m1.group(2)
                    symbol = m1.group(3)
                    price = float(m1.group(4))
                    trades[order_id] = {
                        "entry_time": time_str,
                        "order_id": order_id,
                        "symbol": symbol,
                        "entry_price": price,
                        "action": last_signal.get("action", "BUY"),
                        "setup": last_signal.get("setup", "N/A"),
                        "score": last_signal.get("score", 0),
                        "vol_ratio": last_signal.get("vol_ratio", 1.0)
                    }
                    current_active_order = order_id

                m2 = re.search(r"ENTRY\s+Order Placed\s+([^\s]+)\s+([^\s]+)\s+([A-Z_]+)\s+Qty:(\d+)\s+@\s+Rs\.([\d\.]+)", line)
                if m2:
                    time_str = line[1:24]
                    order_id = m2.group(1)
                    symbol = m2.group(2)
                    price = float(m2.group(5))
                    trades[order_id] = {
                        "entry_time": time_str,
                        "order_id": order_id,
                        "symbol": symbol,
                        "entry_price": price,
                        "action": m2.group(3),
                        "setup": last_signal.get("setup", "N/A"),
                        "score": last_signal.get("score", 0),
                        "vol_ratio": last_signal.get("vol_ratio", 1.0)
                    }
                    current_active_order = order_id

            # Check Exit
            ex_m = exit_pattern.search(line)
            if ex_m:
                exit_time = ex_m.group(1)
                exit_reason = ex_m.group(2)
                pnl = float(ex_m.group(3))
                order_id = ex_m.group(4)
                
                if order_id in trades:
                    trades[order_id]["exit_time"] = exit_time
                    trades[order_id]["exit_reason"] = exit_reason
                    trades[order_id]["pnl_inr"] = pnl
                    # Calculate exit price
                    # Assuming 30 qty
                    pts = pnl / 30.0
                    trades[order_id]["pnl_pts"] = pts
                    trades[order_id]["exit_price"] = trades[order_id]["entry_price"] + pts
                else:
                    # Match by current active or append
                    trades[order_id] = {
                        "entry_time": "N/A",
                        "order_id": order_id,
                        "symbol": "N/A",
                        "entry_price": 0.0,
                        "exit_time": exit_time,
                        "exit_reason": exit_reason,
                        "pnl_inr": pnl,
                        "pnl_pts": pnl / 30.0,
                        "exit_price": 0.0,
                        "setup": last_signal.get("setup", "N/A"),
                        "score": last_signal.get("score", 0)
                    }

    trade_list = list(trades.values())
    df = pd.DataFrame(trade_list)
    print("\n--- 2026-08-18 COMPLETE TRADE BOOK ---")
    print(df.to_string(index=False))

    # Calculate Key Metrics
    total_trades = len(df)
    wins = df[df["pnl_inr"] > 0]
    losses = df[df["pnl_inr"] <= 0]
    win_count = len(wins)
    loss_count = len(losses)
    win_rate = (win_count / total_trades) * 100 if total_trades else 0
    gross_profit = wins["pnl_inr"].sum() if not wins.empty else 0
    gross_loss = abs(losses["pnl_inr"].sum()) if not losses.empty else 0
    net_pnl = df["pnl_inr"].sum() if not df.empty else 0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
    avg_win = wins["pnl_inr"].mean() if not wins.empty else 0
    avg_loss = losses["pnl_inr"].mean() if not losses.empty else 0
    risk_reward = abs(avg_win / avg_loss) if avg_loss != 0 else 0

    print("\n" + "="*60)
    print("                PERFORMANCE METRICS SUMMARY                 ")
    print("="*60)
    print(f"Total Trades Taken:      {total_trades}")
    print(f"Winning Trades:          {win_count} ({win_rate:.1f}%)")
    print(f"Losing Trades:           {loss_count} ({100-win_rate:.1f}%)")
    print(f"Gross Profit:            Rs. {gross_profit:,.2f}")
    print(f"Gross Loss:              Rs. {gross_loss:,.2f}")
    print(f"Net Realized PnL:        Rs. {net_pnl:,.2f}")
    print(f"Profit Factor:           {profit_factor:.2f}")
    print(f"Average Win:             Rs. {avg_win:,.2f} (+{avg_win/30:.2f} pts)")
    print(f"Average Loss:            Rs. {avg_loss:,.2f} ({avg_loss/30:.2f} pts)")
    print(f"Realized Win/Loss Ratio: {risk_reward:.2f}")
    print("="*60)

if __name__ == "__main__":
    parse_full_trade_table()

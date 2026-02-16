import pandas as pd
from typing import List, Dict, Any
from datetime import datetime
from app.database import get_database

class PerformanceAnalytics:
    @staticmethod
    async def get_stats(user_id: str, days: int = 30) -> Dict[str, Any]:
        """
        Query MongoDB trades and calculate performance metrics.
        """
        db = await get_database()
        
        # Calculate date range
        start_date = datetime.now() - pd.Timedelta(days=days)
        
        # Query trades
        cursor = db.trades.find({
            "user_id": user_id,
            "exitTime": {"$gte": start_date},
            "status": "CLOSED"
        })
        
        trades = await cursor.to_list(length=1000)
        
        if not trades:
            return {
                "total_trades": 0,
                "win_rate": 0,
                "total_pnl": 0,
                "profit_factor": 0,
                "max_drawdown": 0,
                "avg_trade_pnl": 0
            }

        df = pd.DataFrame(trades)
        
        # Basic Metrics
        total_trades = len(df)
        wins = df[df['pnl'] > 0]
        losses = df[df['pnl'] <= 0]
        
        win_rate = (len(wins) / total_trades) * 100
        total_pnl = df['pnl'].sum()
        
        # Profit Factor: Gross Profit / Gross Loss
        gross_profit = wins['pnl'].sum()
        gross_loss = abs(losses['pnl'].sum())
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else 100 # Default high if no loss
        
        # Drawdown calculation
        df = df.sort_values('exitTime')
        df['cumulative_pnl'] = df['pnl'].cumsum()
        df['peak'] = df['cumulative_pnl'].cummax()
        df['drawdown'] = df['peak'] - df['cumulative_pnl']
        max_drawdown = df['drawdown'].max()
        
        avg_trade = total_pnl / total_trades
        
        return {
            "total_trades": total_trades,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(win_rate, 2),
            "total_pnl": round(total_pnl, 2),
            "profit_factor": round(profit_factor, 2),
            "max_drawdown": round(max_drawdown, 2),
            "avg_trade_pnl": round(avg_trade, 2),
            "period_days": days
        }

    @staticmethod
    def print_report(stats: Dict[str, Any]):
        print("\n" + "="*40)
        print("   TRADING PERFORMANCE REPORT")
        print("="*40)
        print(f"Total Trades:   {stats['total_trades']}")
        print(f"Wins / Losses:  {stats['wins']} / {stats['losses']}")
        print(f"Win Rate:       {stats['win_rate']}%")
        print(f"Net PnL:        ₹{stats['total_pnl']}")
        print(f"Profit Factor:  {stats['profit_factor']}")
        print(f"Max Drawdown:   ₹{stats['max_drawdown']}")
        print(f"Avg / Trade:    ₹{stats['avg_trade_pnl']}")
        print("="*40 + "\n")

if __name__ == "__main__":
    import asyncio
    
    async def test():
        stats = await PerformanceAnalytics.get_stats("REPLAY_USER")
        PerformanceAnalytics.print_report(stats)
        
    # asyncio.run(test()) # Run manually as needed

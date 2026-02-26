import pandas as pd
import sys

file_path = r"./logs\trading_2026-02-25.xlsx"
try:
    df = pd.read_excel(file_path)
    # Filter for signals around 09:38
    # 'Candle Time' is a string usually like '09:38:00'
    target = df[df['Candle Time'].astype(str).str.contains('09:3[789]:')]
    if target.empty:
        print("No matching rows found in 'Candle Time' for 09:37-09:39")
        print("Available columns:", df.columns.tolist())
        print("Sample times:", df['Candle Time'].head().tolist())
    else:
        print(target[['Log Time', 'Candle Time', 'RSI', 'ADX', 'ALMA', 'ZScore', 'Close', 'Potential Signal', 'Status', 'Reason']].to_string())
except Exception as e:
    print(f"Error: {e}")

import pandas as pd
import os

file_path = r'logs\summary_2026-02-26.xlsx'
if os.path.exists(file_path):
    # Read the excel file. Note: The formulas won't be evaluated by pandas/openpyxl unless we use a specific engine or evaluate them manually.
    # However, parse_logs.py writes formulas, so reading with pandas will give the formulas, not the results.
    # Wait, parse_logs.py writes:
    # df.to_excel(writer, index=False, sheet_name='Signal Analysis')
    # Then it adds formulas to columns.
    
    # Let's try to read it and see what we get.
    df = pd.read_excel(file_path)
    print("Columns:", df.columns.tolist())
    print("\nFirst 5 rows:")
    print(df.head())
    print("\nLast 5 rows:")
    print(df.tail())
    
    # Filter for potential signals manual evaluation
    potential_signals = df[df['ADX'] >= 20]
    print("\nRows with ADX >= 20:")
    if not potential_signals.empty:
        print(potential_signals[['Candle Time', 'Close', 'ALMA', 'ADX', 'RSI', 'ZScore']])
    else:
        print("No bars with ADX >= 20 found.")
else:
    print(f"File not found: {file_path}")

import re
import pandas as pd
import sys
import os

# Ensure terminal can handle UTF-8 output if redirected
if sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except AttributeError:
        pass # Older python versions

def parse_logs_enhanced(log_file_path, output_csv_path):
    print(f"Parsing {log_file_path} for Enhanced Trading Insights...")
    
    # Regex patterns (supports emojis and localized formatting)
    # [2026-02-24 09:26:06.081] [Trader   ] [INFO     ] ℹ️ 🔍 Analyzing NSE_INDEX|Nifty Bank for signals (T=09:25:00)...
    # Updated to handle [DEBUG] and garbage characters from custom logger
    analyze_pattern = re.compile(r"\[(.*?)\] \[Trader.*?\] \[(?:INFO|DEBUG).*?\] .*? Analyzing (.*?) for signals \(T=(.*?)\)")
    
    # [2026-02-24 09:26:06.085] [Analyzer ] [DEBUG    ] 🐛 Processing 1-min candle for NSE_INDEX|Nifty Bank (C=61191.55)
    processing_pattern = re.compile(r"\[Analyzer.*?\] \[DEBUG.*?\] .*? Processing 1-min candle for .*? \(C=(.*?)\)")
    
    # [2026-02-24 09:26:06.199] [Analyzer ] [DEBUG    ] 🐛 Technical Context: RSI=33.0, ADX=22.9, ALMA=61278.1, ZScore=-3.95, VWAP=61280.0, EMA21=61275.5, Pattern=STRONG_BEAR
    # Flexible pattern to handle both version 1 (no VWAP/EMA21) and version 2 (with VWAP/EMA21)
    context_pattern = re.compile(r"Technical Context: RSI=(.*?), ADX=(.*?), ALMA=(.*?), ZScore=(.*?),(?: VWAP=(.*?), EMA21=(.*?),)? Pattern=(.*)")
    
    # [2026-02-24 09:26:06.200] [Analyzer ] [MANDATORY] 🟢 Z-Score -3.95 too low for BUY_PUT. Capping risk.
    capping_pattern = re.compile(r"🟢 Z-Score (.*?) too (.*?) for (.*?). Capping risk.")
    
    # [2026-02-24 02:03:44.330] [WS       ] [MANDATORY] 🟢 Tick Received ... 'interval': 'I1', 'open': 61275.05, ...
    ohlc_pattern = re.compile(r"'interval': 'I1', 'open': (.*?), 'high': (.*?), 'low': (.*?), 'close': (.*?),")

    data = []
    
    # Session state
    # We group logs by (Symbol, Candle Time) because multiple logs contribute to one analysis record
    records = {} # (symbol, candle_time) -> dict
    
    last_open = "N/A" # Persistent fallback for open price from last tick

    try:
        with open(log_file_path, 'r', encoding='utf-8', errors='ignore') as file:
            for line in file:
                # 1. Capture Open Price from any I1 OHLC tick
                ohlc_match = ohlc_pattern.search(line)
                if ohlc_match:
                    last_open = ohlc_match.group(1)

                # 2. Analyze Line (Start of a record)
                analyze_match = analyze_pattern.search(line)
                if analyze_match:
                    log_time = analyze_match.group(1)
                    symbol = analyze_match.group(2).strip()
                    candle_time = analyze_match.group(3).strip()
                    
                    key = (symbol, candle_time)
                    if key not in records:
                        records[key] = {
                            "Log Time": log_time,
                            "Candle Time": candle_time,
                            "Symbol": symbol,
                            "Open": last_open,
                            "Close": "N/A",
                            "RSI": "N/A",
                            "ADX": "N/A",
                            "ALMA": "N/A",
                            "ZScore": "N/A",
                            "VWAP": "N/A",
                            "EMA21": "N/A",
                            "Pattern": "None",
                            "Potential Signal": "NONE",
                            "Status": "ANALYZED",
                            "Reason": "N/A"
                        }
                    continue

                # 3. Processing Line (Close Price)
                proc_match = processing_pattern.search(line)
                if proc_match:
                    # Find most recent record for this symbol
                    # We look for the most recently created record for this symbol that has "N/A" Close
                    # Or just use a simple state tracker if logs are perfectly sequential
                    # Given the logs, we can assume the last record added for this symbol is the target
                    for key in reversed(records.keys()):
                        if key[0] in line and records[key]["Close"] == "N/A":
                            records[key]["Close"] = proc_match.group(1)
                            break
                    continue

                # 4. Technical Context
                context_match = context_pattern.search(line)
                if context_match:
                    for key in reversed(records.keys()):
                        if records[key]["RSI"] == "N/A":
                            records[key]["RSI"] = context_match.group(1)
                            records[key]["ADX"] = context_match.group(2)
                            records[key]["ALMA"] = context_match.group(3)
                            records[key]["ZScore"] = context_match.group(4)
                            # Handle optional groups (VWAP/EMA21)
                            if context_match.group(5):
                                records[key]["VWAP"] = context_match.group(5)
                                records[key]["EMA21"] = context_match.group(6)
                                records[key]["Pattern"] = context_match.group(7)
                            else:
                                records[key]["Pattern"] = context_match.group(7)
                            break
                    continue

                # 5. Capping Risk (Suppression)
                cap_match = capping_pattern.search(line)
                if cap_match:
                    for key in reversed(records.keys()):
                        if records[key]["Status"] == "ANALYZED":
                            records[key]["ZScore"] = cap_match.group(1)
                            records[key]["Potential Signal"] = cap_match.group(3)
                            records[key]["Status"] = "CAPPED"
                            records[key]["Reason"] = f"ZScore too {cap_match.group(2)}"
                            break
                    continue

    except FileNotFoundError:
        print(f"Error: Log file not found at {log_file_path}")
        return
    except Exception as e:
        print(f"Unexpected error: {e}")
        return

    # Convert to List
    data = list(records.values())
    
    if not data:
        print("No records extracted.")
        return
        
    df = pd.DataFrame(data)
    
    # Initialize calculated columns
    df["Score"] = 0
    df["Potential Signal"] = ""
    df["Status"] = ""
    df["Reason"] = ""

    # Reorder columns for readability
    cols = ["Log Time", "Candle Time", "Symbol", "Open", "Close", "RSI", "ADX", "ALMA", "VWAP", "EMA21", "ZScore", "Pattern", "Potential Signal", "Score", "Status", "Reason"]
    df = df[cols]
    
    # Convert numeric columns
    numeric_cols = ["RSI", "ADX", "ALMA", "ZScore", "VWAP", "EMA21", "Open", "Close"]
    for col in numeric_cols:
        df[col] = pd.to_numeric(df[col], errors='coerce')

    try:
        # We use ExcelWriter for styling
        target_xlsx = output_csv_path.replace(".csv", ".xlsx")
        writer = pd.ExcelWriter(target_xlsx, engine='openpyxl')
        
        # We don't write the columns we're going to use formulas for yet, or we'll overwrite them
        # Let's keep the columns but fill them with None/formulas
        df.to_excel(writer, index=False, sheet_name='Signal Analysis')
        
        workbook  = writer.book
        worksheet = writer.sheets['Signal Analysis']
        
        from openpyxl.styles import PatternFill
        from openpyxl.formatting.rule import FormulaRule, CellIsRule
        from openpyxl.utils import get_column_letter

        # Fills
        green_fill = PatternFill(start_color='C6EFCE', end_color='C6EFCE', fill_type='solid')
        red_fill = PatternFill(start_color='FFC7CE', end_color='FFC7CE', fill_type='solid')

        # Map column names to letters
        col_letters = {col: get_column_letter(i+1) for i, col in enumerate(cols)}
        
        # Column Letters for Formulas
        close_col = col_letters["Close"]
        alma_col = col_letters["ALMA"]
        rsi_col = col_letters["RSI"]
        adx_col = col_letters["ADX"]
        zs_col = col_letters["ZScore"]
        open_col = col_letters["Open"] # New reference
        sig_col = col_letters["Potential Signal"]
        score_col = col_letters["Score"]
        stat_col = col_letters["Status"]
        re_col = col_letters["Reason"]

        max_row = len(df) + 1
        
        for r in range(2, max_row + 1):
            # 1. Potential Signal Formula (Improved: Checks Candle Color)
            # - BUY_CALL: ADX >= 20, Close > ALMA AND Close > Open (Green Candle)
            # - BUY_PUT: ADX >= 20, Close < ALMA AND Close < Open (Red Candle)
            sig_formula = (
                f'=IF(AND({adx_col}{r}>=20, {close_col}{r}>{alma_col}{r}, {close_col}{r}>{open_col}{r}), "BUY_CALL", '
                f'IF(AND({adx_col}{r}>=20, {close_col}{r}<{alma_col}{r}, {close_col}{r}<{open_col}{r}), "BUY_PUT", "NONE"))'
            )
            worksheet[f"{sig_col}{r}"] = sig_formula

            # 2. Score Formula (Base 4 + RSI/ZScore/Trend Confluences)
            # Logic from trend_analyzer.py:
            # - Base score +4
            # - RSI > 50 (Call) or < 50 (Put) +1
            # - RSI > 70 (Call) or < 30 (Put) -3 penalty
            # - ZScore > 2.0 (Call) or < -2.0 (Put) -5 penalty
            score_formula = (
                f'=IF({sig_col}{r}="NONE", 0, '
                f'4 ' # Base setup
                f'+ IF(AND({sig_col}{r}="BUY_CALL", {rsi_col}{r}>50), 1, IF(AND({sig_col}{r}="BUY_PUT", {rsi_col}{r}<50), 1, 0)) '
                f'- IF(AND({sig_col}{r}="BUY_CALL", {rsi_col}{r}>70), 3, IF(AND({sig_col}{r}="BUY_PUT", {rsi_col}{r}<30), 3, 0)) '
                f'- IF(AND({sig_col}{r}="BUY_CALL", {zs_col}{r}>2.0), 5, IF(AND({sig_col}{r}="BUY_PUT", {zs_col}{r}<-2.0), 5, 0))'
                f')'
            )
            worksheet[f"{score_col}{r}"] = score_formula

            # 3. Status Formula (Score threshold 5)
            # =IF(Potential Signal="NONE", "ANALYZED", IF(Score>=5, "SIGNAL", "IGNORED"))
            stat_formula = f'=IF({sig_col}{r}="NONE", "ANALYZED", IF({score_col}{r}>=5, "SIGNAL", "IGNORED"))'
            worksheet[f"{stat_col}{r}"] = stat_formula

            # 4. Reason Formula
            re_formula = (
                f'=IF({stat_col}{r}="SIGNAL", "Valid Signal", '
                f'IF({stat_col}{r}="ANALYZED", "No Setup (Trend/ALMA/Color)", '
                f'IF(AND({sig_col}{r}="BUY_CALL", {rsi_col}{r}>70), "RSI Overbought Penalty", '
                f'IF(AND({sig_col}{r}="BUY_PUT", {rsi_col}{r}<30), "RSI Oversold Penalty", '
                f'IF(OR({zs_col}{r}>2.0, {zs_col}{r}<-2.0), "Z-Score Over-extended", '
                f'IF({score_col}{r}<5, "Low Score Confluence", "Other"))))))'
            )
            worksheet[f"{re_col}{r}"] = re_formula

        # --- Dynamic Conditional Formatting (Fail/Pass Dashboard) ---
        
        # 1. ADX
        worksheet.conditional_formatting.add(f"{adx_col}2:{adx_col}{max_row}",
            CellIsRule(operator='greaterThanOrEqual', formula=['20'], fill=green_fill))
        worksheet.conditional_formatting.add(f"{adx_col}2:{adx_col}{max_row}",
            CellIsRule(operator='lessThan', formula=['20'], fill=red_fill))

        # 2. ZScore Safe Zone
        worksheet.conditional_formatting.add(f"{zs_col}2:{zs_col}{max_row}",
            FormulaRule(formula=[f"AND({zs_col}2>=-2.0,{zs_col}2<=2.0)"], fill=green_fill))
        worksheet.conditional_formatting.add(f"{zs_col}2:{zs_col}{max_row}",
            FormulaRule(formula=[f"OR({zs_col}2<-2.0,{zs_col}2>2.0)"], fill=red_fill))

        # 3. RSI Aligned (Green) / Misaligned (Red)
        worksheet.conditional_formatting.add(f"{rsi_col}2:{rsi_col}{max_row}",
            FormulaRule(formula=[f'OR(AND(${sig_col}2="BUY_CALL",${rsi_col}2>=50),AND(${sig_col}2="BUY_PUT",${rsi_col}2<=50))'], fill=green_fill))
        # Red if setup exists but RSI is wrong direction
        worksheet.conditional_formatting.add(f"{rsi_col}2:{rsi_col}{max_row}",
            FormulaRule(formula=[f'OR(AND(${sig_col}2="BUY_CALL",${rsi_col}2<50),AND(${sig_col}2="BUY_PUT",${rsi_col}2>50))'], fill=red_fill))

        # 4. ALMA Aligned (Green) / Misaligned (Red)
        worksheet.conditional_formatting.add(f"{alma_col}2:{alma_col}{max_row}",
            FormulaRule(formula=[f'OR(AND(${sig_col}2="BUY_CALL",${close_col}2>${alma_col}2),AND(${sig_col}2="BUY_PUT",${close_col}2<${alma_col}2))'], fill=green_fill))
        # Red if setup exists but price is wrong side of ALMA
        worksheet.conditional_formatting.add(f"{alma_col}2:{alma_col}{max_row}",
            FormulaRule(formula=[f'OR(AND(${sig_col}2="BUY_CALL",${close_col}2<=${alma_col}2),AND(${sig_col}2="BUY_PUT",${close_col}2>=${alma_col}2))'], fill=red_fill))

        # 5. Score
        worksheet.conditional_formatting.add(f"{score_col}2:{score_col}{max_row}",
            CellIsRule(operator='greaterThanOrEqual', formula=['5'], fill=green_fill))
        worksheet.conditional_formatting.add(f"{score_col}2:{score_col}{max_row}",
            CellIsRule(operator='lessThan', formula=['5'], fill=red_fill))

        # 6. Status
        worksheet.conditional_formatting.add(f"{stat_col}2:{stat_col}{max_row}",
            CellIsRule(operator='equal', formula=['"IGNORED"'], fill=red_fill))
        worksheet.conditional_formatting.add(f"{stat_col}2:{stat_col}{max_row}",
            CellIsRule(operator='equal', formula=['"SIGNAL"'], fill=green_fill))
        worksheet.conditional_formatting.add(f"{stat_col}2:{stat_col}{max_row}",
            CellIsRule(operator='equal', formula=['"ANALYZED"'], fill=PatternFill(start_color='E8E8E8', end_color='E8E8E8', fill_type='solid')))

        writer.close()
        print(f"Successfully saved fully dynamic report to {target_xlsx}")
        
    except Exception as e:
        print(f"Error saving to Excel: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python parse_logs.py <input_log_path> <output_csv_path>")
    else:
        parse_logs_enhanced(sys.argv[1], sys.argv[2])

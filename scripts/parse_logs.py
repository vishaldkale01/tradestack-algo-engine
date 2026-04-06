import re
import pandas as pd
import sys
import os
import glob
from datetime import datetime

# Ensure terminal can handle UTF-8 output if redirected
if sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except AttributeError:
        pass # Older python versions

# --- Regex Patterns ---
analyze_pattern = re.compile(r"\[(.*?)\] \[Trader.*?\] \[(?:INFO|DEBUG).*?\] .*? Analyzing (.*?) for signals \(T=(.*?)\)")
processing_pattern = re.compile(r"\[Analyzer.*?\] \[DEBUG.*?\] .*? Processing 1-min candle for (.*?) \(C=(.*?)\)")
context_pattern = re.compile(r"Technical Context: RSI=(.*?), ADX=(.*?), ALMA=(.*?), ZScore=(.*?),(?: VWAP=(.*?), EMA21=(.*?),)? Pattern=(.*)")
analysis_pattern = re.compile(r"\[ANALYSIS\] (.*?): (.*?) \| (.*)")
signal_line_pattern = re.compile(r"SIGNAL: (.*?) \| IndexPrice: (.*?) \| Strike: (.*?) \| Score: (.*)")
execution_pattern = re.compile(r"EXECUTION_LTP: (.*?) @ (.*)")
ohlc_pattern = re.compile(r"'interval': 'I1', 'open': (.*?), 'high': (.*?), 'low': (.*?), 'close': (.*?),")

def get_status(row):
    sig = str(row.get('System Signal', 'NONE'))
    if sig in ['BUY_CALL', 'BUY_PUT']: return "SIGNAL"
    if sig == 'IGNORED': return "IGNORED"
    return "ANALYZED"

def parse_log_to_df(log_file_path):
    print(f"Parsing {log_file_path}...")
    records = {} # (symbol, candle_time) -> dict
    recent_keys = [] # To bound the backward search to O(1)
    last_open = "N/A" 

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
                            "Index Price": 0.0,
                            "Execution LTP": "N/A",
                            "Selected Strike": "N/A",
                            "System Signal": "NONE",
                            "System Score": 0,
                            "System Reason": "N/A"
                        }
                        recent_keys.append(key)
                        if len(recent_keys) > 100:
                            recent_keys.pop(0)
                    continue

                # 3. Processing Line (Close Price)
                proc_match = processing_pattern.search(line)
                if proc_match:
                    sym = proc_match.group(1).strip()
                    close_price = proc_match.group(2)
                    for key in reversed(recent_keys):
                        if key[0] == sym and records[key]["Close"] == "N/A":
                            records[key]["Close"] = close_price
                            break
                    continue

                # 4. Technical Context
                context_match = context_pattern.search(line)
                if context_match:
                    for key in reversed(recent_keys):
                        if records[key]["RSI"] == "N/A":
                            records[key]["RSI"] = context_match.group(1)
                            records[key]["ADX"] = context_match.group(2)
                            records[key]["ALMA"] = context_match.group(3)
                            records[key]["ZScore"] = context_match.group(4)
                            if context_match.group(5):
                                records[key]["VWAP"] = context_match.group(5)
                                records[key]["EMA21"] = context_match.group(6)
                            records[key]["Pattern"] = context_match.group(7)
                            break
                    continue

                # 5. Final Analysis Results
                analysis_match = analysis_pattern.search(line)
                if analysis_match:
                    sym = analysis_match.group(1).strip()
                    signal = analysis_match.group(2).strip()
                    details = analysis_match.group(3).strip()
                    
                    for key in reversed(recent_keys):
                        if key[0] == sym and records[key]["System Signal"] == "NONE":
                            records[key]["System Signal"] = signal
                            
                            # Parse details like "Setup: ... | Score: ... | Vol: ..."
                            if "Score:" in details:
                                try:
                                    score_match = re.search(r"Score: (\d+)", details)
                                    if score_match:
                                        records[key]["System Score"] = int(score_match.group(1))
                                    
                                    setup_match = re.search(r"Setup: (.*?) \|", details)
                                    records[key]["System Reason"] = setup_match.group(1) if setup_match else details
                                except:
                                    records[key]["System Reason"] = details
                            else:
                                records[key]["System Reason"] = details
                    continue

                # 6. Strike/Instrument Detail Line (Updated format)
                sig_line_match = signal_line_pattern.search(line)
                if sig_line_match:
                    for key in reversed(recent_keys):
                        if records[key]["System Signal"] == "NONE": # Match to the current analysis
                            records[key]["System Signal"] = sig_line_match.group(1).strip()
                            records[key]["Index Price"] = float(sig_line_match.group(2))
                            records[key]["Selected Strike"] = sig_line_match.group(3).strip()
                            records[key]["System Score"] = int(sig_line_match.group(4))
                            break
                    continue

                # 7. Execution LTP Line (New)
                exec_match = execution_pattern.search(line)
                if exec_match:
                    for key in reversed(recent_keys):
                        if records[key]["Selected Strike"] != "N/A":
                             records[key]["Execution LTP"] = exec_match.group(2).strip()
                             break
                    continue

    except Exception as e:
        print(f"Error parsing logs: {e}")
        return None

    data = list(records.values())
    if not data:
        print(f"  -> No records extracted from {log_file_path}.")
        return None
        
    df = pd.DataFrame(data)
    
    # Ensure numeric columns
    numeric_cols = ["RSI", "ADX", "ALMA", "ZScore", "VWAP", "EMA21", "Open", "Close", "System Score"]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    df["Status"] = df.apply(get_status, axis=1)

    # Reorder columns
    cols = ["Log Time", "Candle Time", "Symbol", "Open", "Close", "RSI", "ADX", "ALMA", "VWAP", "EMA21", "ZScore", "Pattern", "Index Price", "Selected Strike", "Execution LTP", "System Signal", "System Score", "Status", "System Reason"]
    df = df[[c for c in cols if c in df.columns]]
    
    print(f"  -> Parsed {len(df)} records.")
    return df

def extract_logs_to_df(log_file_path):
    """Extracts important log lines into a structured dataframe."""
    print(f"Extracting logs from {log_file_path}...")
    log_records = []
    
    # Patterns for important log categories
    important_keywords = ["SIGNAL:", "EXECUTION_LTP:", "MANDATORY", "ERROR", "WARN", "START", "STOP", "RECOVERY", "REJECTED", "SUCCESS", "Trade Update"]
    
    try:
        with open(log_file_path, 'r', encoding='utf-8', errors='ignore') as file:
            for line in file:
                # Basic check for timestamp [YYYY-MM-DD HH:MM:SS]
                ts_match = re.search(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}.*?)\]", line)
                if ts_match:
                    timestamp = ts_match.group(1)
                    # Check if line contains any important keyword
                    if any(kw in line for kw in important_keywords):
                        # Extract the message part (after the last bracket)
                        msg_parts = line.split("] ")
                        message = msg_parts[-1] if len(msg_parts) > 1 else line
                        
                        # Determine Category
                        category = "INFO"
                        if "SIGNAL:" in line: category = "SIGNAL"
                        elif "EXECUTION_LTP:" in line: category = "EXECUTION"
                        elif "Trade Update" in line: category = "TRADE_UPDATE"
                        elif "ERROR" in line: category = "ERROR"
                        elif "WARN" in line: category = "WARN"
                        elif "SUCCESS" in line: category = "SUCCESS"
                        elif "REJECTED" in line: category = "REJECTION"
                        elif "MANDATORY" in line: category = "MANDATORY"
                        
                        # Extra Detail Extraction for Orders/Trades
                        order_id = "N/A"
                        instrument = "N/A"
                        if "Order SUCCESS" in line or "Order REJECTED" in line:
                            oid_match = re.search(r"OrderID: (.*?)(?:$|\s|\|)", line)
                            inst_match = re.search(r"Order (?:SUCCESS|REJECTED): (.*?)(?:$|\s|\|)", line)
                            if oid_match: order_id = oid_match.group(1).strip()
                            if inst_match: instrument = inst_match.group(1).strip()
                        
                        if "Trade Update" in line:
                            # Extract action and reason from the dict-like string
                            action_match = re.search(r"'action': '(.*?)'", line)
                            reason_match = re.search(r"'reason': '(.*?)'", line)
                            price_match = re.search(r"'price': (?:np\.float64\()?([\d.]+)\)?", line)
                            
                            details = []
                            if action_match: details.append(action_match.group(1))
                            if reason_match: details.append(reason_match.group(1))
                            if price_match: details.append(f"@{price_match.group(1)}")
                            instrument = " ".join(details)

                        log_records.append({
                            "Timestamp": timestamp,
                            "Category": category,
                            "Instrument": instrument,
                            "OrderID": order_id,
                            "Message": message.strip()
                        })
    except Exception as e:
        print(f"Error extracting logs: {e}")
        
    if not log_records:
        return None
    
    return pd.DataFrame(log_records)

def generate_summary_df(df_dict):
    """Generates a summary dataframe aggregating data across all sheets."""
    summary_data = []
    
    # Combine all valid dataframes
    all_dfs = [df for df in df_dict.values() if isinstance(df, pd.DataFrame) and not df.empty]
    
    if not all_dfs:
        summary_data.append(("Total Analytics Processed", 0))
        return pd.DataFrame(summary_data, columns=["Metric", "Value"])

    master_df = pd.concat(all_dfs, ignore_index=True)
    
    total_signals = len(master_df)
    actual_signals = master_df[master_df['Status'] == 'SIGNAL']
    total_actual_signals = len(actual_signals)
    
    if total_signals > 0:
        summary_data.append(("Total Analytics Processed across Log Files", total_signals))
        summary_data.append(("Total Trading Signals Generated", total_actual_signals))
        
        if total_actual_signals > 0:
            summary_data.append(("Overall Signal Generation Rate", f"{(total_actual_signals/total_signals)*100:.2f}%"))
            avg_score = actual_signals['System Score'].mean()
            summary_data.append(("Average Signal Confidence Score", f"{avg_score:.2f} / 10"))
            
            top_setup = actual_signals['System Reason'].mode()
            if not top_setup.empty:
                summary_data.append(("Most Common Trading Setup", top_setup.iloc[0]))
                
        summary_data.append(("", "")) 
        summary_data.append(("--- GLOBAL BREAKDOWN BY STATUS ---", ""))
        status_counts = master_df['Status'].value_counts()
        for status, count in status_counts.items():
            summary_data.append((status, count))
            
        if total_actual_signals > 0:
            summary_data.append(("", "")) 
            summary_data.append(("--- GLOBAL BREAKDOWN BY SIGNAL DIRECTION ---", ""))
            signal_counts = actual_signals['System Signal'].value_counts()
            for sig, count in signal_counts.items():
                summary_data.append((sig, count))
                
            summary_data.append(("", ""))
            summary_data.append(("--- ALL-TIME TOP 5 TRADING SETUPS ---", ""))
            setup_counts = actual_signals['System Reason'].value_counts().head(5)
            for setup, count in setup_counts.items():
                summary_data.append((setup, count))
    else:
        summary_data.append(("Total Analytics Processed", 0))

    return pd.DataFrame(summary_data, columns=["Metric", "Value"])

def save_formatted_excel(df_dict, output_xlsx_path):
    """Saves multiple dataframes to an excel file with formatting."""
    print(f"Generating formatted Excel file: {output_xlsx_path}...")
    try:
        from openpyxl.styles import PatternFill
        from openpyxl.formatting.rule import CellIsRule
        from openpyxl.utils import get_column_letter

        writer = pd.ExcelWriter(output_xlsx_path, engine='openpyxl')
        
        # 1. Write the Summary/Dashboard sheet first
        summary_df = generate_summary_df(df_dict)
        summary_df.to_excel(writer, index=False, sheet_name='Dashboard')
        summary_ws = writer.sheets['Dashboard']
        summary_ws.column_dimensions['A'].width = 45
        summary_ws.column_dimensions['B'].width = 20

        # 2. Add all daily sheets
        green_fill = PatternFill(start_color='C6EFCE', end_color='C6EFCE', fill_type='solid')
        red_fill = PatternFill(start_color='FFC7CE', end_color='FFC7CE', fill_type='solid')
        gray_fill = PatternFill(start_color='E8E8E8', end_color='E8E8E8', fill_type='solid')

        # Sort keys so sheets appear in chronological order from newest to oldest
        sorted_sheet_names = sorted(list(df_dict.keys()), reverse=True)

        for sheet_name in sorted_sheet_names:
            df = df_dict[sheet_name]
            if df is None or df.empty:
                continue

            safe_sheet_name = sheet_name[:31] # Excel limit is 31 chars
            df.to_excel(writer, index=False, sheet_name=safe_sheet_name)
            worksheet = writer.sheets[safe_sheet_name]
            
            # Freeze top row
            worksheet.freeze_panes = "A2"
            
            # Auto-fit columns
            for idx, col in enumerate(df.columns):
                max_len = max(
                    df[col].astype(str).map(len).max(),
                    len(str(col))
                ) + 2
                worksheet.column_dimensions[get_column_letter(idx + 1)].width = min(max_len, 60)

            # Colors
            if "Status" in df.columns:
                stat_idx = list(df.columns).index("Status") + 1
                stat_col = get_column_letter(stat_idx)
                max_row = len(df) + 1
                
                worksheet.conditional_formatting.add(f"{stat_col}2:{stat_col}{max_row}",
                    CellIsRule(operator='equal', formula=['"SIGNAL"'], fill=green_fill))
                worksheet.conditional_formatting.add(f"{stat_col}2:{stat_col}{max_row}",
                    CellIsRule(operator='equal', formula=['"IGNORED"'], fill=red_fill))
                worksheet.conditional_formatting.add(f"{stat_col}2:{stat_col}{max_row}",
                    CellIsRule(operator='equal', formula=['"ANALYZED"'], fill=gray_fill))

            if "System Score" in df.columns:
                score_idx = list(df.columns).index("System Score") + 1
                score_col = get_column_letter(score_idx)
                worksheet.conditional_formatting.add(f"{score_col}2:{score_col}{max_row}",
                    CellIsRule(operator='greaterThanOrEqual', formula=['4'], fill=green_fill))
            
            # Special formatting for Log sheets
            if "_Logs" in sheet_name:
                if "Category" in df.columns:
                    cat_idx = list(df.columns).index("Category") + 1
                    cat_col = get_column_letter(cat_idx)
                    max_row = len(df) + 1
                    
                    worksheet.conditional_formatting.add(f"{cat_col}2:{cat_col}{max_row}",
                        CellIsRule(operator='equal', formula=['"SIGNAL"'], fill=green_fill))
                    worksheet.conditional_formatting.add(f"{cat_col}2:{cat_col}{max_row}",
                        CellIsRule(operator='equal', formula=['"EXECUTION"'], fill=green_fill))
                    worksheet.conditional_formatting.add(f"{cat_col}2:{cat_col}{max_row}",
                        CellIsRule(operator='equal', formula=['"SUCCESS"'], fill=green_fill))
                    worksheet.conditional_formatting.add(f"{cat_col}2:{cat_col}{max_row}",
                        CellIsRule(operator='equal', formula=['"TRADE_UPDATE"'], fill=gray_fill))
                    worksheet.conditional_formatting.add(f"{cat_col}2:{cat_col}{max_row}",
                        CellIsRule(operator='equal', formula=['"ERROR"'], fill=red_fill))
                    worksheet.conditional_formatting.add(f"{cat_col}2:{cat_col}{max_row}",
                        CellIsRule(operator='equal', formula=['"WARN"'], fill=red_fill))

        writer.close()
        print(f"Successfully saved tracking master report to {output_xlsx_path}")
        
    except Exception as e:
        print(f"Error saving to Excel: {e}")

def get_date_from_filename(filename):
    """Extracts YYYY-MM-DD from 'trading_YYYY-MM-DD.log' pattern"""
    match = re.search(r'trading_(\d{4}-\d{2}-\d{2})\.log', filename)
    return match.group(1) if match else filename[:31]

def build_master_report(logs_dir=r"logs", output_path=r"logs\master_trading_report.xlsx"):
    print(f"\n[BUILDING FULL MASTER REPORT from {logs_dir}]")
    log_files = glob.glob(os.path.join(logs_dir, "trading_*.log"))
    
    if not log_files:
        print(f"No log files found in directory '{logs_dir}' matching 'trading_*.log'.")
        return

    df_dict = {}
    for log_file in log_files:
        date_str = get_date_from_filename(os.path.basename(log_file))
        df = parse_log_to_df(log_file)
        if df is not None and not df.empty:
            df_dict[date_str] = df
            
        logs_df = extract_logs_to_df(log_file)
        if logs_df is not None and not logs_df.empty:
            df_dict[f"{date_str}_Logs"] = logs_df
            
    if not df_dict:
        print("No log files parsed successfully. Master report not created.")
        return
        
    save_formatted_excel(df_dict, output_path)

def append_to_master(log_file, master_file=r"logs\master_trading_report.xlsx"):
    print(f"\n[APPENDING TODAY'S LOG TO MASTER REPORT]")
    if not os.path.exists(log_file):
        print(f"Error: Log file {log_file} does not exist!")
        return
        
    date_str = get_date_from_filename(os.path.basename(log_file))
    
    # 1. Parse new log
    new_df = parse_log_to_df(log_file)
    if new_df is None or new_df.empty:
        print("No valid data found in the new log file. Aborting append.")
        return

    df_dict = {}
    
    # 2. Load existing Master Excel if it exists
    if os.path.exists(master_file):
        print(f"Reading existing master file: {master_file}...")
        try:
            # Load all sheets except Dashboard
            xls = pd.ExcelFile(master_file)
            for sheet_name in xls.sheet_names:
                if sheet_name != 'Dashboard':
                    df_dict[sheet_name] = pd.read_excel(xls, sheet_name=sheet_name)
                    
            print(f"Loaded existing sheets: {list(df_dict.keys())}")
        except Exception as e:
            print(f"Warning: Could not read existing master file: {e}. Will create a new one instead.")
    else:
        print(f"Master file '{master_file}' not found. Will be created as a new file.")
            
    # 3. Add/Update the current date's data
    df_dict[date_str] = new_df
    
    logs_df = extract_logs_to_df(log_file)
    if logs_df is not None and not logs_df.empty:
        df_dict[f"{date_str}_Logs"] = logs_df
        
    print(f"Injecting data for sheet: [{date_str}] and [{date_str}_Logs]")
    
    # 4. Save formatted (this will overwrite and recalculate the Dashboard)
    save_formatted_excel(df_dict, master_file)

def parse_single_file(log_path, out_path):
    print(f"\n[PARSING SINGLE FILE]")
    df = parse_log_to_df(log_path)
    if df is not None:
        log_df = extract_logs_to_df(log_path)
        output_data = {'Signal Analysis': df}
        if log_df is not None:
             output_data['Trading Logs'] = log_df
        save_formatted_excel(output_data, out_path)

def interactive_menu():
    while True:
        print("\n" + "="*50)
        print("   Trading Log Parser - Main Menu")
        print("="*50)
        print("1. Build full Master Report from all historical logs")
        print("2. Append today's log to existing Master Report")
        print("3. Parse a specific log file")
        print("4. Exit")
        print("="*50)
        
        choice = input("Enter your choice (1-4): ").strip()
        
        if choice == '1':
            logs_dir = input(r"Enter logs directory (default: 'logs'): ").strip() or r"logs"
            out_path = input(r"Enter output path (default: 'logs\master_trading_report.xlsx'): ").strip() or r"logs\master_trading_report.xlsx"
            build_master_report(logs_dir, out_path)
            
        elif choice == '2':
            today_date = datetime.now().strftime("%Y-%m-%d")
            default_log = rf"logs\trading_{today_date}.log"
            log_file = input(f"Enter today's log file path (default: '{default_log}'): ").strip() or default_log
            master_file = input(r"Enter master file path (default: 'logs\master_trading_report.xlsx'): ").strip() or r"logs\master_trading_report.xlsx"
            append_to_master(log_file, master_file)
            
        elif choice == '3':
            log_path = input("Enter input log file path: ").strip()
            if not log_path:
                print("Operation cancelled.")
                continue
            default_out = log_path.replace('.log', '.xlsx')
            out_path = input(f"Enter output xlsx path (default: '{default_out}'): ").strip() or default_out
            parse_single_file(log_path, out_path)
            
        elif choice == '4':
            print("Exiting.")
            sys.exit(0)
        else:
            print("Invalid choice. Please try again.")

if __name__ == "__main__":
    if len(sys.argv) == 1:
        interactive_menu()
    elif len(sys.argv) == 3:
        parse_single_file(sys.argv[1], sys.argv[2])
    else:
        print("\nUsage:")
        print("Interactive Mode: python scripts/parse_logs.py")
        print("Direct Parse:     python scripts/parse_logs.py <log_file> <output_xlsx>")

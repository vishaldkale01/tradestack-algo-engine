import os
import logging
from datetime import datetime
from typing import Any

# ANSI Colors for Terminal Aesthetics
class Colors:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    GREEN = "\033[92m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    GRAY = "\033[90m"
    MAGENTA = "\033[95m"

class LogLevel:
    MANDATORY = 0
    INFO = 1
    DEBUG = 2

class CustomLogger:
    """
    Stateful logger that supports toggleable levels and persistent file logging.
    Stylized for an exceptional terminal reading experience.
    """
    def __init__(self, name: str, debug_enabled: bool = False, log_to_file: bool = True):
        self.name = name
        self.debug_enabled = debug_enabled
        self.log_to_file = log_to_file
        self.log_dir = "logs"
        self.console_enabled = True
        
        # Ensure Windows terminal supports ANSI colors
        if os.name == 'nt':
            os.system('color')
            
        if self.log_to_file:
            if not os.path.exists(self.log_dir):
                os.makedirs(self.log_dir)
        
    def _log(self, level_name: str, message: str, color: str = "", icon: str = ""):
        if not getattr(self, 'console_enabled', True) and not getattr(self, 'log_to_file', True):
            return
        now = datetime.now()
        # Concise time for console (no date), full for file
        console_time = now.strftime("%H:%M:%S.%f")[:-3]
        file_time = now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        
        # Determine current date for the log filename
        current_date_str = now.strftime("%Y-%m-%d")
        log_file = os.path.join(self.log_dir, f"trading_{current_date_str}.log")
        
        # Formatting elements for alignment
        name_pad = self.name.ljust(9)[:9]  
        level_pad = level_name.ljust(9)      
        
        # Clean file entry (No ANSI)
        file_entry = f"[{file_time}] [{name_pad}] [{level_pad}] {icon} {message}".strip()
        
        # Gorgeous Console Entry with Pipes
        console_entry = (
            f"{Colors.DIM}{console_time}{Colors.RESET} {Colors.GRAY}│{Colors.RESET} "
            f"{Colors.CYAN}{name_pad}{Colors.RESET} {Colors.GRAY}│{Colors.RESET} "
            f"{color}{Colors.BOLD}{icon} {level_pad}{Colors.RESET} {Colors.GRAY}│{Colors.RESET} "
            f"{color}{message}{Colors.RESET}"
        )
        
        if self.console_enabled:
            try:
                print(console_entry)
            except UnicodeEncodeError:
                import sys
                try:
                    encoding = sys.stdout.encoding or 'utf-8'
                    print(console_entry.encode(encoding, errors='replace').decode(encoding))
                except Exception:
                    print(message)
        
        # File output (persistent)
        if self.log_to_file:
            try:
                with open(log_file, "a", encoding="utf-8") as f:
                    f.write(file_entry + "\n")
            except Exception as e:
                print(f"{Colors.RED}[ERROR]{Colors.RESET} Could not write to log file: {e}")

    def mandatory(self, message: str):
        self._log("MANDATORY", message, color=Colors.GREEN, icon="🟢")

    def info(self, message: str):
        self._log("INFO", message, color=Colors.BLUE, icon="ℹ️")

    def debug(self, message: str):
        if self.debug_enabled:
            self._log("DEBUG", message, color=Colors.GRAY, icon="🐛")

    def warning(self, message: str):
        self._log("WARNING", message, color=Colors.YELLOW, icon="⚠️")

    def error(self, message: str):
        self._log("ERROR", message, color=Colors.RED, icon="❌")

    def critical(self, message: str):
        self._log("CRITICAL", message, color=Colors.RED, icon="🚨")

    def exception(self, message: str):
        import traceback
        stack_trace = traceback.format_exc()
        self.error(f"{message}\n{Colors.DIM}{stack_trace}{Colors.RESET}")

    def set_debug(self, enabled: bool):
        self.debug_enabled = enabled

import os
import logging
from datetime import datetime
from typing import Any

class LogLevel:
    MANDATORY = 0
    INFO = 1
    DEBUG = 2

class CustomLogger:
    """
    Stateful logger that supports toggleable levels and persistent file logging.
    """
    def __init__(self, name: str, debug_enabled: bool = False, log_to_file: bool = True):
        self.name = name
        self.debug_enabled = debug_enabled
        self.log_to_file = log_to_file
        self.log_dir = "logs"
        self.log_file = os.path.join(self.log_dir, "trading.log")
        
        if self.log_to_file:
            if not os.path.exists(self.log_dir):
                os.makedirs(self.log_dir)
        
    def _log(self, level_name: str, message: str, color: str = ""):
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        log_entry = f"[{timestamp}] [{self.name}] [{level_name}] {message}"
        
        # Console output with colors
        reset = "\033[0m" if color else ""
        print(f"{color}{log_entry}{reset}")
        
        # File output (persistent)
        if self.log_to_file:
            try:
                with open(self.log_file, "a", encoding="utf-8") as f:
                    f.write(log_entry + "\n")
            except Exception as e:
                # Fallback to print if file write fails
                print(f"[ERROR] Could not write to log file: {e}")

    def mandatory(self, message: str):
        # Always visible, highlighted
        self._log("MANDATORY", message, color="\033[92m") # Green

    def info(self, message: str):
        self._log("INFO", message)

    def debug(self, message: str):
        if self.debug_enabled:
            self._log("DEBUG", message, color="\033[90m") # Gray

    def error(self, message: str):
        self._log("ERROR", message, color="\033[91m") # Red

    def exception(self, message: str):
        """Log a message with a full traceback (JS-style error stacks)."""
        import traceback
        stack_trace = traceback.format_exc()
        self.error(f"{message}\n{stack_trace}")

    def set_debug(self, enabled: bool):
        self.debug_enabled = enabled

# Global-like access with a default instance if needed, 
# but usually initialized per component

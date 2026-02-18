import os
from datetime import datetime
from typing import Any

class LogLevel:
    MANDATORY = 0
    INFO = 1
    DEBUG = 2

class CustomLogger:
    """
    Stateful logger that supports toggleable levels via config.
    """
    def __init__(self, name: str, debug_enabled: bool = False):
        self.name = name
        self.debug_enabled = debug_enabled
        
    def _log(self, level_name: str, message: str, color: str = ""):
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        reset = "\033[0m" if color else ""
        print(f"{color}[{timestamp}] [{self.name}] [{level_name}] {message}{reset}")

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

    def set_debug(self, enabled: bool):
        self.debug_enabled = enabled

# Global-like access with a default instance if needed, 
# but usually initialized per component

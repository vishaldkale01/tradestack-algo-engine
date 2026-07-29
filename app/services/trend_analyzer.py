"""
app/services/trend_analyzer.py
------------------------------
Backward-compatible shim. Re-exports the modularized TrendAnalyzer
and Config classes from the new app/analyzer package so no existing callers break.
"""

from app.analyzer.trend_analyzer import TrendAnalyzer
from app.analyzer.config import Config

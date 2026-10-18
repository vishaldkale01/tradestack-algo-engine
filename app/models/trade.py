from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from datetime import datetime
from enum import Enum
import uuid

# --- Trades ---
class TradeType(str, Enum):
    CALL = "CALL"
    PUT = "PUT"

class TradeStatus(str, Enum):
    SUBMITTED = "SUBMITTED"
    OPEN = "OPEN"           
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    CLOSED = "CLOSED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    ERROR = "ERROR"

class TradeEntry(BaseModel):
    order_id: Optional[str] = None
    price: Optional[float] = None
    time: Optional[datetime] = None
    signal_id: Optional[str] = None
    index_price: Optional[float] = None

class TradeExit(BaseModel):
    order_id: Optional[str] = None
    price: Optional[float] = None
    time: Optional[datetime] = None
    reason: Optional[str] = None # SL_HIT, TARGET_HIT, RISK_LIMIT, MANUAL
    ltp_source: Optional[str] = None # LIVE_LTP, CACHED_LTP, ENTRY_FALLBACK
    ltp_age_seconds: Optional[float] = None

class RiskParams(BaseModel):
    initial_sl: Optional[float] = None
    trailing_sl: Optional[float] = None
    target: Optional[float] = None

class TradePnL(BaseModel):
    absolute: Optional[float] = 0.0
    percentage: Optional[float] = 0.0
    brokerage_est: float = 0.0
    net_pnl: Optional[float] = 0.0

class VirtualTrade(BaseModel):
    """
    Python-side model for Trades. 
    Node.js is the primary owner of this in the DB, but Python creates 
    the initial VirtualTrade to track it locally during the session.
    """
    id: str = Field(default_factory=lambda: str(uuid.uuid4()), alias="trade_id")
    user_id: str
    session_id: Optional[str] = None
    strategy_version: Optional[str] = None
    opportunity_id: Optional[str] = None
    symbol: str
    label: Optional[str] = None # e.g. "55000_PE"
    trade_type: TradeType
    mode: str = "PAPER"
    fill_source: Optional[str] = None
    status: TradeStatus = TradeStatus.OPEN
    quantity: int = 1
    
    entry: TradeEntry = Field(default_factory=TradeEntry)
    exit: TradeExit = Field(default_factory=TradeExit)
    risk_params: RiskParams = Field(default_factory=RiskParams)
    pnl: TradePnL = Field(default_factory=TradePnL)
    
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)

    class Config:
        use_enum_values = True
        populate_by_name = True

    def to_mongo(self):
        return self.model_dump(by_alias=True)

# --- Signals ---
class SignalStatus(str, Enum):
    EXECUTED = "EXECUTED"
    REJECTED_RISK = "REJECTED_RISK"
    REJECTED_AI = "REJECTED_AI"
    IGNORED = "IGNORED"

class TechnicalContext(BaseModel):
    price: Optional[float] = None
    vwap: Optional[float] = None
    ema9: Optional[float] = None
    ema21: Optional[float] = None
    rsi: Optional[float] = None
    adx: Optional[float] = None
    pcr: Optional[float] = None

class AIValidationInfo(BaseModel):
    requested: bool = False
    verdict: Optional[str] = None
    reason: Optional[str] = None
    latency_ms: Optional[float] = None

class TradingSignal(BaseModel):
    """
    Python is the primary owner of this collection.
    """
    id: str = Field(default_factory=lambda: str(uuid.uuid4()), alias="_id")
    user_id: str
    session_id: Optional[str] = None
    strategy_version: Optional[str] = None
    opportunity_id: Optional[str] = None
    instrument_key: str
    timestamp: datetime = Field(default_factory=datetime.now)
    strategy: str
    direction: str # BUY_CALL, BUY_PUT
    confidence_score: float
    status: SignalStatus
    rejection_reason: Optional[str] = None
    
    technical_context: TechnicalContext = Field(default_factory=TechnicalContext)
    ai_validation: AIValidationInfo = Field(default_factory=AIValidationInfo)

    class Config:
        use_enum_values = True
        populate_by_name = True

    def to_mongo(self):
        # Prevent PyMongo from complaining about string _id if it auto-generates ObjectId
        dump = self.model_dump(by_alias=True)
        dump.pop('_id', None) 
        return dump

# --- Market Snapshots ---
class OptionChainSummary(BaseModel):
    pcr: float = 0.0
    total_ce_oi: float = 0.0
    total_pe_oi: float = 0.0
    atm_iv: float = 0.0

class CPRLevels(BaseModel):
    tc: float = 0.0
    pivot: float = 0.0
    bc: float = 0.0

class MarketSnapshot(BaseModel):
    """
    Python is the primary owner of this collection.
    """
    symbol: str
    timestamp: datetime = Field(default_factory=datetime.now)
    spot_price: float
    decision: Optional[str] = None
    rejection_reason: Optional[str] = None
    option_chain_summary: OptionChainSummary = Field(default_factory=OptionChainSummary)
    cpr: CPRLevels = Field(default_factory=CPRLevels)

    class Config:
        use_enum_values = True

    def to_mongo(self):
        return self.model_dump(by_alias=True)

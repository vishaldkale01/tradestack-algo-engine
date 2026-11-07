import asyncio

import pytest
from pydantic import ValidationError

from app.main import StartTradingRequest, control_panel_config, trading_status


def test_control_panel_request_exposes_supported_safe_controls():
    request = StartTradingRequest(user_id="u", access_token="token")

    assert request.trade_mode == "VIRTUAL"
    assert request.risk_per_trade == 0.02
    assert request.max_daily_loss == 0.05
    assert request.ENABLE_DEPTH_GATING is True
    assert request.ENABLE_MARKET_DATA_RECORDER is True


@pytest.mark.parametrize(
    ("field", "value"),
    (("trade_mode", "LIVE"), ("risk_per_trade", 0.021), ("max_daily_loss", 0.051), ("lots", 0)),
)
def test_control_panel_rejects_unsafe_or_unsupported_values(field, value):
    payload = {"user_id": "u", "access_token": "token", field: value}
    with pytest.raises(ValidationError):
        StartTradingRequest(**payload)


def test_control_panel_capabilities_keep_strategy_and_risk_protection_locked():
    result = asyncio.run(control_panel_config())

    assert result["paper_only"] is True
    assert result["risk_engine"] == {
        "enabled": True,
        "can_disable": False,
        "max_risk_per_trade": 0.02,
        "max_daily_loss": 0.05,
    }
    assert result["strategy"]["editable"] is False
    assert result["strategy_version"].startswith("strategy-")


def test_inactive_status_is_safe_and_traceable():
    result = asyncio.run(trading_status("not-running"))

    assert result["active"] is False
    assert result["paper_only"] is True
    assert result["user_id"] == "not-running"
    assert result["strategy_version"].startswith("strategy-")

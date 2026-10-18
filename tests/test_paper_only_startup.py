import pytest
from pydantic import ValidationError

from app.main import StartTradingRequest


def test_observation_start_request_is_paper_only():
    assert StartTradingRequest(user_id="u", access_token="token").trade_mode == "VIRTUAL"
    assert StartTradingRequest(user_id="u", access_token="token", trade_mode="PAPER").trade_mode == "PAPER"
    with pytest.raises(ValidationError):
        StartTradingRequest(user_id="u", access_token="token", trade_mode="LIVE")

"""Authentication for the private gateway-to-engine HTTP boundary."""
import hmac
import os

from fastapi import Header, HTTPException


def validate_api_token() -> str:
    token = os.getenv("ENGINE_API_TOKEN", "")
    if len(token) < 32 or token.startswith("replace-"):
        raise RuntimeError("Set ENGINE_API_TOKEN to a random secret of at least 32 characters")
    return token


async def require_gateway(x_engine_token: str = Header(default="")) -> None:
    try:
        expected = validate_api_token()
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Service authentication is not configured")
    if not hmac.compare_digest(x_engine_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")

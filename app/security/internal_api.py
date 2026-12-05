import hashlib
import hmac
import secrets

from fastapi import HTTPException, Request

from app.config import settings

INTERNAL_API_HEADER = "X-Aimsbot-Internal-Token"
INTERNAL_USER_HEADER = "X-Aimsbot-User-Identity"
_INTERNAL_API_TOKEN = settings.AIMSBOT_INTERNAL_API_TOKEN or secrets.token_urlsafe(32)


def internal_api_headers(user_info: dict | None = None) -> dict[str, str]:
    headers = {INTERNAL_API_HEADER: _INTERNAL_API_TOKEN}
    identifier = user_info.get("identifier") if isinstance(user_info, dict) else None
    if isinstance(identifier, str) and identifier:
        headers[INTERNAL_USER_HEADER] = user_identity_token(identifier)
    return headers


def user_identity_token(identifier: str) -> str:
    return hmac.new(
        _INTERNAL_API_TOKEN.encode("utf-8"), identifier.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def require_internal_api(request: Request) -> None:
    supplied = request.headers.get(INTERNAL_API_HEADER, "")
    if not hmac.compare_digest(supplied, _INTERNAL_API_TOKEN):
        raise HTTPException(status_code=401, detail="Unauthorized")

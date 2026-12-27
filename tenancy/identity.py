"""Ask BuildAI who a login token belongs to."""
import hashlib
import re
import time

import httpx

from config import logger
from tenancy import db
from tenancy.errors import ApiError

CACHE_SECONDS = 60
_cache: dict[str, tuple[float, dict]] = {}


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


async def fetch_profile(token: str) -> dict:
    """Return {id, email, name} for a BuildAI login token, or raise 401.

    Only `id` is trustworthy: users may be able to edit the other fields themselves.
    """
    if not re.fullmatch(r"[\x21-\x7e]{1,8192}", token):
        raise ApiError(401, "Please sign in again")
    key = hashlib.sha256(token.encode()).hexdigest()
    now = time.monotonic()
    cached = _cache.get(key)
    if cached and cached[0] > now:
        return cached[1]

    app_id, base_url = db.buildai_app()
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                f"{base_url}/api/live_api/apps/{app_id}/entities/User/me",
                headers={"Authorization": f"Bearer {token}", "X-App-Id": app_id, "X-Environment": "prod"},
            )
        if response.status_code in {401, 403, 404}:
            raise ApiError(401, "Please sign in again")
        response.raise_for_status()
        record = response.json()
    except (httpx.HTTPError, ValueError) as error:
        logger.warning("BuildAI login check failed (%s)", type(error).__name__)
        raise ApiError(503, "Could not check your login; try again shortly") from None

    user_id = record.get("id") if isinstance(record, dict) else None
    if isinstance(user_id, bool) or not isinstance(user_id, (str, int)) or not str(user_id).strip():
        raise ApiError(401, "Please sign in again")
    name = _text(record.get("name")) or f"{_text(record.get('firstName'))} {_text(record.get('lastName'))}".strip()
    profile = {"id": str(user_id), "email": _text(record.get("email")).lower()[:320], "name": name[:200]}

    for old in [k for k, (expires, _) in _cache.items() if expires <= now]:
        del _cache[old]
    _cache[key] = (now + CACHE_SECONDS, profile)
    return profile

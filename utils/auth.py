from functools import wraps

from quart import request, jsonify
from config import EXECUTOR_SECRET
from tenancy import db as tenancy_db

def require_token(f):
    """
    Protect endpoints with a simple bearer / header token.
    Set EXECUTOR_SECRET env var to enable. If unset, auth is skipped.
    With multi-tenancy on, the user's own login is checked instead (see authorize_execution).
    """
    @wraps(f)
    async def decorated(*args, **kwargs):
        if EXECUTOR_SECRET and not tenancy_db.enabled():
            token = request.headers.get("X-API-Key", "")
            if token != EXECUTOR_SECRET:
                return jsonify({"error": "Unauthorized"}), 401
        return await f(*args, **kwargs)
    return decorated
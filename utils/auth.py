from functools import wraps

# try:
#     from quart import request, jsonify
# except ImportError:
from flask import request, jsonify
from config import EXECUTOR_SECRET

def require_token(f):
    """
    Protect endpoints with a simple bearer / header token.
    Set EXECUTOR_SECRET env var to enable. If unset, auth is skipped.
    """
    @wraps(f)
    async def decorated(*args, **kwargs):
        if EXECUTOR_SECRET:
            token = request.headers.get("X-API-Key", "")
            if token != EXECUTOR_SECRET:
                return jsonify({"error": "Unauthorized"}), 401
        return await f(*args, **kwargs)
    return decorated
import os
import logging

# ---------------------------------------------------------------------------
# Global Logging Configuration
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("pariksha")

# ---------------------------------------------------------------------------
# Environment Variables & Secrets
# ---------------------------------------------------------------------------
AI_MODELS = {
    "openai":  os.environ.get("OPENAI_MODEL",  "gpt-4o"),
    "claude":  os.environ.get("CLAUDE_MODEL",   "claude-3-5-sonnet-20241022"),
    "gemini":  os.environ.get("GEMINI_MODEL",   "gemini-1.5-pro"),
}

EXECUTOR_SECRET = os.environ.get("EXECUTOR_SECRET")
EXTERNAL_API_KEY = os.environ.get("EXTERNAL_API_KEY") or EXECUTOR_SECRET

# Multi-tenancy is on when both of these are set (see README).
DATABASE_URL = os.environ.get("DATABASE_URL", "")
BUILDAI_APP_ID = os.environ.get("BUILDAI_APP_ID", "")
BUILDAI_BASE_URL = os.environ.get("BUILDAI_BASE_URL", "https://www.buildai.space").rstrip("/")
# With multi-tenancy on, upload steps may only read <TEST_UPLOAD_DIR>/<organization id>/.
TEST_UPLOAD_DIR = os.environ.get("TEST_UPLOAD_DIR", "uploads")

BUILD_AI_API_URL = os.environ.get("BUILD_AI_API_URL", "").rstrip("/")
BUILD_AI_API_TOKEN = os.environ.get("BUILD_AI_API_TOKEN", "")
BUILD_AI_TEST_RUN_URL = os.environ.get("BUILD_AI_TEST_RUN_URL", "")

def check_env_keys():
    """Warn at startup if any AI provider keys are missing."""
    keys = {
        "OPENAI_API_KEY":    "OpenAI",
        "ANTHROPIC_API_KEY": "Claude (Anthropic)",
        "GEMINI_API_KEY":    "Gemini (Google)",
    }
    for env_var, label in keys.items():
        if not os.environ.get(env_var):
            logger.warning("Missing API key for %s (%s). That provider will be unavailable.", label, env_var)
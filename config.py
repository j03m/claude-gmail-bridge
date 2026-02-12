import os

def _load_env():
    """Load .env file into os.environ if it exists."""
    try:
        with open(os.path.join(os.path.dirname(__file__), ".env")) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())
    except FileNotFoundError:
        pass

_load_env()

GMAIL_ADDRESS = os.environ["GMAIL_ADDRESS"]
KEY_FILE = os.environ.get("KEY_FILE", "key.txt")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "10"))
SUBJECT_PREFIX = os.environ["SUBJECT_PREFIX"]
ALLOWED_SENDERS = [s.strip() for s in os.environ["ALLOWED_SENDERS"].split(",")]
CLAUDE_CWD = os.environ["CLAUDE_CWD"]
THINKING_TIMEOUT = int(os.environ.get("THINKING_TIMEOUT", "1800"))
DANGEROUSLY_SKIP_PERMISSIONS = os.environ.get("DANGEROUSLY_SKIP_PERMISSIONS", "false").lower() == "true"

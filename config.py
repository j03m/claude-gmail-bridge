import json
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

# Gmail credentials (shared across all projects)
GMAIL_ADDRESS = os.environ["GMAIL_ADDRESS"]
KEY_FILE = os.environ.get("KEY_FILE", "key.txt")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "30"))
ALLOWED_SENDERS = [s.strip() for s in os.environ["ALLOWED_SENDERS"].split(",")]
THINKING_TIMEOUT = int(os.environ.get("THINKING_TIMEOUT", "1800"))

# Projects (each with its own prefix, cwd, session, permissions)
PROJECTS_FILE = os.environ.get("PROJECTS_FILE", "projects.json")

def load_projects() -> list[dict]:
    path = os.path.join(os.path.dirname(__file__), PROJECTS_FILE)
    with open(path) as f:
        return json.load(f)

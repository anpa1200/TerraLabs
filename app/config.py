import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = Path(os.getenv("LAB_CATALOG", ROOT / "labs")).resolve()
DATA = Path(os.getenv("LAB_DATA", ROOT / ".data")).resolve()
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA / 'lab.db'}")
TOKEN = os.getenv("LAB_ADMIN_TOKEN", "")
ENCRYPTION_KEY = os.getenv("LAB_ENCRYPTION_KEY", "")
TF_BINARY = os.getenv("TF_BINARY", "terraform")


def ensure_config():
    if len(TOKEN) < 32 or not ENCRYPTION_KEY:
        raise RuntimeError("Run python scripts/setup.py first; admin token and encryption key are required.")
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)

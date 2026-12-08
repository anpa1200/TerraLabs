"""Create local configuration once. Never print credentials or replace an existing .env."""

import base64
import os
import secrets
from pathlib import Path

root = Path(__file__).resolve().parent.parent
path = root / ".env"
if path.exists():
    print(".env already exists; retained without changes.")
else:
    content = "\n".join(
        [
            "LAB_PORT=8088",
            "LAB_ADMIN_TOKEN=" + secrets.token_urlsafe(36),
            "LAB_ENCRYPTION_KEY=" + base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "POSTGRES_PASSWORD=" + secrets.token_hex(24),
            "",
        ]
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(content)
    print("Created .env with private permissions. Use LAB_ADMIN_TOKEN to sign into the local UI.")

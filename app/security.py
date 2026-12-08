import hmac
import json
import re

from cryptography.fernet import Fernet
from fastapi import HTTPException, Request

from app import config


def encrypt(value):
    return Fernet(config.ENCRYPTION_KEY.encode()).encrypt(json.dumps(value).encode()).decode()


def decrypt(value):
    return json.loads(Fernet(config.ENCRYPTION_KEY.encode()).decrypt(value.encode()))


def authenticate(request: Request):
    header = request.headers.get("authorization", "")
    if not config.TOKEN or not hmac.compare_digest(header, f"Bearer {config.TOKEN}"):
        raise HTTPException(401, "Enter the administrator token from your local .env file.")


class Redactor:
    def __init__(self, secrets=()):
        self.secrets = sorted(
            {str(s) for s in secrets if s is not None and len(str(s)) >= 4}, key=len, reverse=True
        )

    def __call__(self, message):
        message = str(message)
        for secret in self.secrets:
            message = message.replace(secret, "[redacted]")
        message = re.sub(
            r"(?i)(password|secret_access_key|session_token|authorization)([\"']?\s*[:=]\s*[\"']?)(?:Bearer\s+)?[^\s,\"}]+",
            r"\1\2[redacted]",
            message,
        )
        message = re.sub(r"(?i)(authorization\s+Bearer\s+)\S+", r"\1[redacted]", message)
        return (
            message
            if len(message) <= 12000
            else message[:12000] + "\n[Long event truncated at 12000 characters]"
        )

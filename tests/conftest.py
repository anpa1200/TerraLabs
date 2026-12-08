import os
import tempfile

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

os.environ["LAB_DATA"] = tempfile.mkdtemp(prefix="range-test-")
os.environ["DATABASE_URL"] = "sqlite:///" + os.environ["LAB_DATA"] + "/test.db"
os.environ["LAB_ADMIN_TOKEN"] = "test-administrator-token-with-more-than-32-characters"
os.environ["LAB_ENCRYPTION_KEY"] = Fernet.generate_key().decode()

from app.main import app  # noqa: E402
from app.db import Base, engine  # noqa: E402


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + os.environ["LAB_ADMIN_TOKEN"]
        yield client


@pytest.fixture
def variables():
    return {
        "availability_zone": "us-east-1a",
        "windows_ami_id": "ami-0123456789abcdef0",
        "admin_allowed_cidr": "203.0.113.4/32",
        "windows_admin_password": "Sample-Test-Only!12345",
        "image_prepared": True,
    }


@pytest.fixture
def connection(client):
    return client.post(
        "/api/connections",
        json={
            "name": "Test AWS",
            "access_key_id": "A" * 20,
            "secret_access_key": "s" * 40,
            "session_token": "temporary-token-value",
        },
    ).json()["id"]


@pytest.fixture
def deployment(client, connection, variables):
    response = client.post(
        "/api/deployments",
        json={
            "name": "Test deployment",
            "lab_id": "windows-standalone-aws",
            "connection_id": connection,
            "variables": variables,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]

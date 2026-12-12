import pytest

from app.config import Settings


@pytest.fixture
def settings() -> Settings:
    """Settings với giá trị mặc định, không đọc .env của máy."""
    return Settings(_env_file=None)

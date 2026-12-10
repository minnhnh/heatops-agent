import pytest
from fastapi import FastAPI

from heatops.core.config import get_settings
from heatops.main import create_app


@pytest.fixture
def app() -> FastAPI:
    """Create an application with a fresh settings cache."""
    get_settings.cache_clear()
    return create_app()

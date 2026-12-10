import os

import pytest

from heatops.core.config import Settings
from heatops.providers.fortyguard import FortyGuardMcpClient, FortyGuardTemperatureProvider


async def test_live_fortyguard_tool_catalog() -> None:
    """Read-only MCP discovery; no billable analysis is submitted."""
    if os.getenv("RUN_FORTYGUARD_LIVE_TESTS") != "1":
        pytest.skip("Set RUN_FORTYGUARD_LIVE_TESTS=1 to enable the live MCP test")
    settings = Settings()
    key = settings.fortyguard_api_key
    if key is None or not key.get_secret_value():
        pytest.skip("FORTYGUARD_API_KEY is not configured")
    provider = FortyGuardTemperatureProvider(
        FortyGuardMcpClient(key, url=settings.fortyguard_mcp_url)
    )
    await provider.check_connection()

from typing import cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from heatops.api.errors import ApiError
from heatops.api.routes.health import readiness


async def test_readiness_fails_closed_when_database_is_unavailable() -> None:
    session = AsyncMock(spec=AsyncSession)
    session.execute.side_effect = SQLAlchemyError("private database connection detail")

    with pytest.raises(ApiError) as captured:
        await readiness(cast(AsyncSession, session))

    assert captured.value.status_code == 503
    assert captured.value.code == "database_unavailable"
    assert "private database connection detail" not in captured.value.message

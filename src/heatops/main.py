from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from heatops import __version__
from heatops.api.body_limit import RequestBodyLimitMiddleware
from heatops.api.error_handlers import request_validation_exception_handler
from heatops.api.errors import ApiError, api_error_handler
from heatops.api.middleware import CorrelationIdMiddleware
from heatops.api.router import api_router
from heatops.core.config import get_settings
from heatops.core.logging import configure_logging
from heatops.db.session import create_database
from heatops.providers.factory import create_temperature_provider


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage application startup and shutdown resources."""
    settings = get_settings()
    database = create_database(
        settings.database_url.get_secret_value(),
        echo=settings.app_debug,
    )
    app.state.settings = settings
    app.state.database = database
    app.state.temperature_provider = create_temperature_provider(settings)
    try:
        yield
    finally:
        await database.dispose()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()
    configure_logging(settings.log_level)
    application = FastAPI(
        title=settings.app_name,
        debug=settings.app_debug,
        version=__version__,
        lifespan=lifespan,
    )
    application.add_middleware(RequestBodyLimitMiddleware)
    application.add_middleware(CorrelationIdMiddleware)
    application.add_exception_handler(
        RequestValidationError,
        request_validation_exception_handler,
    )
    application.add_exception_handler(ApiError, api_error_handler)
    application.include_router(api_router)
    return application


app = create_app()

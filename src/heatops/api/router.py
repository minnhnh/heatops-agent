from fastapi import APIRouter

from heatops.api.routes.assessments import internal_router as internal_assessments_router
from heatops.api.routes.assessments import router as assessments_router
from heatops.api.routes.health import router as health_router
from heatops.api.routes.metrics import router as metrics_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(metrics_router)
api_router.include_router(assessments_router)
api_router.include_router(internal_assessments_router)

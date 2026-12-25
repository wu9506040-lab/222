"""模块化 API 子路由包。"""

from backend.app.api.routers.agent import router as agent_router
from backend.app.api.routers.aps_calendar import router as aps_calendar_router
from backend.app.api.routers.aps_constraints import router as aps_constraints_router
from backend.app.api.routers.aps_core import router as aps_core_router
from backend.app.api.routers.aps_ops import router as aps_ops_router
from backend.app.api.routers.autonomy import router as autonomy_router
from backend.app.api.routers.cleaning_factors import router as cleaning_factors_router
from backend.app.api.routers.cockpit import router as cockpit_router
from backend.app.api.routers.config_center import router as config_center_router
from backend.app.api.routers.config_core import router as config_core_router
from backend.app.api.routers.decisions import router as decisions_router
from backend.app.api.routers.demand import router as demand_router
from backend.app.api.routers.demand_events import router as demand_events_router
from backend.app.api.routers.enterprise import router as enterprise_router
from backend.app.api.routers.governance import router as governance_router
from backend.app.api.routers.inventory import router as inventory_router
from backend.app.api.routers.master_data import router as master_data_router
from backend.app.api.routers.profiles_ingestion import router as profiles_ingestion_router
from backend.app.api.routers.sandbox import router as sandbox_router
from backend.app.api.routers.sop import router as sop_router

ALL_DOMAIN_ROUTERS = (
    cockpit_router,
    demand_router,
    demand_events_router,
    sop_router,
    aps_core_router,
    aps_ops_router,
    aps_calendar_router,
    aps_constraints_router,
    inventory_router,
    master_data_router,
    sandbox_router,
    agent_router,
    autonomy_router,
    decisions_router,
    governance_router,
    profiles_ingestion_router,
    config_center_router,
    config_core_router,
    cleaning_factors_router,
    enterprise_router,
)

__all__ = [
    "ALL_DOMAIN_ROUTERS",
    "agent_router",
    "aps_calendar_router",
    "aps_constraints_router",
    "aps_core_router",
    "aps_ops_router",
    "autonomy_router",
    "cleaning_factors_router",
    "cockpit_router",
    "config_center_router",
    "config_core_router",
    "decisions_router",
    "demand_events_router",
    "demand_router",
    "enterprise_router",
    "governance_router",
    "inventory_router",
    "master_data_router",
    "profiles_ingestion_router",
    "sandbox_router",
    "sop_router",
]

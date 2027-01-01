"""模块化 API 子路由包。"""

from backend.app.api.routers.agent import router as agent_router
from backend.app.api.routers.aps_calendar import router as aps_calendar_router
from backend.app.api.routers.aps_constraints import router as aps_constraints_router
from backend.app.api.routers.aps_core import router as aps_core_router
from backend.app.api.routers.aps_ops import router as aps_ops_router
from backend.app.api.routers.autonomy import router as autonomy_router
from backend.app.api.routers.cleaning_factors import router as cleaning_factors_router
from backend.app.api.routers.cockpit import router as cockpit_router
from backend.app.api.routers.collaboration_hub import router as collaboration_hub_router
from backend.app.api.routers.config_center import router as config_center_router
from backend.app.api.routers.config_core import router as config_core_router
from backend.app.api.routers.connectors_jobs import router as connectors_jobs_router
from backend.app.api.routers.decisions import router as decisions_router
from backend.app.api.routers.demand import router as demand_router
from backend.app.api.routers.demand_events import router as demand_events_router
from backend.app.api.routers.enterprise import router as enterprise_router
from backend.app.api.routers.enterprise_ext import router as enterprise_ext_router
from backend.app.api.routers.execution_loop import router as execution_loop_router
from backend.app.api.routers.governance import router as governance_router
from backend.app.api.routers.inventory import router as inventory_router
from backend.app.api.routers.master_data import router as master_data_router
from backend.app.api.routers.mfg_modeling import router as mfg_modeling_router
from backend.app.api.routers.platform_extensibility import router as platform_extensibility_router
from backend.app.api.routers.platform_p4 import router as platform_p4_router
from backend.app.api.routers.profiles_ingestion import router as profiles_ingestion_router
from backend.app.api.routers.review_and_readiness import router as review_and_readiness_router
from backend.app.api.routers.sandbox import router as sandbox_router
from backend.app.api.routers.simulation import router as simulation_router
from backend.app.api.routers.sku_profile import router as sku_profile_router
from backend.app.api.routers.sop import router as sop_router
from backend.app.api.routers.supply_chain_ext import router as supply_chain_ext_router
from backend.app.api.routers.v2_ai import router as v2_ai_router
from backend.app.api.routers.v2_control_plane import router as v2_control_plane_router
from backend.app.api.routers.v2_planning import router as v2_planning_router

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
    execution_loop_router,
    master_data_router,
    mfg_modeling_router,
    supply_chain_ext_router,
    enterprise_ext_router,
    platform_extensibility_router,
    platform_p4_router,
    sandbox_router,
    agent_router,
    autonomy_router,
    decisions_router,
    collaboration_hub_router,
    governance_router,
    profiles_ingestion_router,
    review_and_readiness_router,
    config_center_router,
    config_core_router,
    cleaning_factors_router,
    enterprise_router,
    connectors_jobs_router,
    simulation_router,
    sku_profile_router,
    v2_ai_router,
    v2_control_plane_router,
    v2_planning_router,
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
    "collaboration_hub_router",
    "config_center_router",
    "config_core_router",
    "connectors_jobs_router",
    "decisions_router",
    "demand_events_router",
    "demand_router",
    "enterprise_ext_router",
    "enterprise_router",
    "execution_loop_router",
    "governance_router",
    "inventory_router",
    "master_data_router",
    "mfg_modeling_router",
    "platform_extensibility_router",
    "platform_p4_router",
    "profiles_ingestion_router",
    "review_and_readiness_router",
    "sandbox_router",
    "simulation_router",
    "sku_profile_router",
    "sop_router",
    "supply_chain_ext_router",
    "v2_ai_router",
    "v2_control_plane_router",
    "v2_planning_router",
]

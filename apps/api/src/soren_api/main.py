from fastapi import FastAPI

from soren_api import __version__
from soren_api.agents import router as agents
from soren_api.alerts import router as alerts
from soren_api.audit import router as audit
from soren_api.connectors import router as connectors
from soren_api.core import errors, request_meta, telemetry
from soren_api.correlation import router as correlation
from soren_api.dashboard import router as dashboard
from soren_api.demo_requests import router as demo_requests
from soren_api.diagnoses import router as diagnoses
from soren_api.executions import router as executions
from soren_api.health import router as health
from soren_api.imports import router as imports
from soren_api.incidents import router as incidents
from soren_api.ingestion import agent_router
from soren_api.ingestion import router as ingestion
from soren_api.integrations import router as integrations
from soren_api.itsm import router as itsm
from soren_api.knowledge import router as knowledge
from soren_api.orgs import router as orgs
from soren_api.policies import router as policies
from soren_api.privacy import router as privacy
from soren_api.reports import router as reports
from soren_api.sso import router as sso
from soren_api.sso import scim
from soren_api.usage import router as usage
from soren_api.webhooks import router as webhooks


def create_app() -> FastAPI:
    app = FastAPI(
        title="Soren API",
        version=__version__,
        openapi_url="/api/v1/openapi.json",
    )
    errors.install(app)
    request_meta.install(app)
    app.include_router(health.router)
    app.include_router(orgs.router)
    app.include_router(integrations.router)
    app.include_router(correlation.router)
    app.include_router(imports.router)
    app.include_router(ingestion.tokens)
    app.include_router(ingestion.events)
    app.include_router(agent_router.agent)
    app.include_router(agents.router)
    app.include_router(alerts.router)
    app.include_router(webhooks.router)
    app.include_router(itsm.router)
    app.include_router(itsm.hooks)
    app.include_router(connectors.router)
    app.include_router(executions.router)
    app.include_router(incidents.router)
    app.include_router(dashboard.router)
    app.include_router(demo_requests.router)
    app.include_router(knowledge.router)
    app.include_router(diagnoses.router)
    app.include_router(audit.router)
    app.include_router(privacy.router)
    app.include_router(usage.router)
    app.include_router(reports.router)
    app.include_router(reports.shared)
    app.include_router(sso.router)
    app.include_router(policies.router)
    app.include_router(sso.public)
    app.include_router(scim.router)
    telemetry.configure(app)
    return app


app = create_app()

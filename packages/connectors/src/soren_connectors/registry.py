"""Conectores disponíveis, por `provider`. A API (validação e teste de conexão) e o worker
(Sincronização) usam o mesmo registro."""

from soren_connectors.base import Connector
from soren_connectors.fake import FakeConnector
from soren_connectors.gcp.connector import GcpLoggingConnector
from soren_connectors.gcp.monitoring import GcpMonitoringConnector
from soren_connectors.odata.connector import ODataConnector
from soren_connectors.salesforce.connector import SalesforceConnector
from soren_connectors.sap.integration_suite import SapIntegrationSuiteConnector

REGISTRY: dict[str, type[Connector]] = {
    "fake": FakeConnector,
    "gcp": GcpLoggingConnector,
    "gcp_monitoring": GcpMonitoringConnector,
    "odata": ODataConnector,
    "salesforce": SalesforceConnector,
    "sap": SapIntegrationSuiteConnector,
}

"""The GCP derived attributes survive ingestion cleaning unchanged (RNF01 of the "GCP +
latency" spec, delivery 2): duration_ms stays a number and app_type stays the mapped type,
from the mapped Cloud Logging entry to the cleaned event that gets stored.

Synthetic entry in the Cloud Logging documentation format. Not tested against real GCP.
"""

from soren_connectors.gcp.mapping import to_event
from soren_contracts.events import validate_event
from soren_ingestion.cleaning import EventSanitizer

INTEGRATION = "00000000-0000-4000-8000-0000000001a1"
TENANT = "00000000-0000-4000-8000-00000000ac01"


def test_duracao_e_tipo_de_app_sobrevivem_a_sanitizacao() -> None:
    mapped = to_event(
        {
            "insertId": "a1b2c3",
            "timestamp": "2026-11-02T14:05:00.123456789Z",
            "severity": "ERROR",
            "resource": {
                "type": "cloud_run_revision",
                "labels": {"service_name": "orders-sync"},
            },
            "httpRequest": {"requestMethod": "POST", "status": 504, "latency": "12.345678901s"},
            "jsonPayload": {"message": "upstream timed out", "operation": "create_order"},
        }
    )
    assert mapped["attributes"]["duration_ms"] == 12346
    assert mapped["attributes"]["app_type"] == "cloud_run"
    cleaned, _ = EventSanitizer(b"0" * 32, TENANT)({**mapped, "integration_id": INTEGRATION})
    validate_event(cleaned)
    # Numbers stay numbers: the ingestion never turns them into text.
    assert cleaned["attributes"]["duration_ms"] == 12346
    assert isinstance(cleaned["attributes"]["duration_ms"], int)
    assert cleaned["attributes"]["app_type"] == "cloud_run"

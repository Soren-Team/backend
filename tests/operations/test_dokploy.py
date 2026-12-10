"""The Dokploy compose (ADR-0031) matches the code: one service per worker that consumes a topic
(workers/relay/src/soren_relay/topics.py), the workers the scheduler calls, the API and RabbitMQ
with a named volume. Same intent as the `.railway/railway.test.ts` it replaces.

The file is also validated by `docker compose config` in CI, which is what catches a broken
YAML, an unknown key or a missing required variable.
"""

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "infrastructure" / "dokploy" / "docker-compose.yml"
ENV_EXAMPLE = ROOT / "infrastructure" / "dokploy" / ".env.example"
TOPICS = ROOT / "workers" / "relay" / "src" / "soren_relay" / "topics.py"
SCHEDULER = ROOT / "workers" / "runtime" / "src" / "soren_worker" / "scheduler.py"

# The full package set: the slim image has no shell tools to probe with.
PDF_PACKAGES = "libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core"


def document() -> dict[str, Any]:
    loaded = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def services() -> dict[str, dict[str, Any]]:
    loaded = document()["services"]
    assert isinstance(loaded, dict)
    return loaded


def env_of(service: str) -> dict[str, str]:
    loaded = services()[service].get("environment") or {}
    assert isinstance(loaded, dict)
    return {name: str(value) for name, value in loaded.items()}


def build_args(service: str) -> dict[str, str]:
    loaded = services()[service].get("build") or {}
    assert isinstance(loaded, dict)
    args = loaded.get("args") or {}
    assert isinstance(args, dict)
    return {name: str(value) for name, value in args.items()}


def consumers() -> set[str]:
    """`"ingestion.raw": ("ingestion", 300)` in the topic table."""
    return {
        f"worker-{match}"
        for match in re.findall(r'"[a-z.]+": \("(\w+)", \d+\)', TOPICS.read_text(encoding="utf-8"))
    }


def scheduled() -> set[str]:
    """`("* * * * *", "relay", "/relay")` in the job list."""
    return {
        f"worker-{match}"
        for match in re.findall(r'\("[^"]+", "(\w+)", "/', SCHEDULER.read_text(encoding="utf-8"))
    }


def test_has_a_service_per_worker_plus_the_api_the_scheduler_and_rabbitmq() -> None:
    expected = consumers() | scheduled() | {"api", "scheduler", "rabbitmq"}
    assert set(services()) == expected
    # The six workers of the design: the relay, the ingestion, the correlation, the diagnosis,
    # the connectors and the notifier.
    assert len(consumers() | scheduled()) == 6


def test_workers_consume_rabbitmq_and_answer_on_the_compose_network() -> None:
    for name in consumers() | scheduled():
        env = env_of(name)
        assert env["AMQP_URL"].endswith("@rabbitmq:5672"), name
        assert env["WORKER_NAME"] == name.removeprefix("worker-"), name
        assert build_args(name)["PACKAGE"] == "soren-worker", name
        assert env["PORT"] == "8080", name
        assert services()[name]["healthcheck"]["test"], name


def test_scheduler_calls_the_workers_by_service_name() -> None:
    scheduler = services()["scheduler"]
    assert env_of("scheduler")["SOREN_WORKER_URL"] == "http://worker-{worker}:8080"
    assert scheduler["command"] == ["python", "-m", "soren_worker.scheduler"]
    # No HTTP port and no HTTP client: a probe would only tell that Python runs.
    assert "healthcheck" not in scheduler


def test_rabbitmq_keeps_the_queues_in_a_named_volume_with_a_fixed_node_name() -> None:
    rabbitmq = services()["rabbitmq"]
    assert str(rabbitmq["image"]).startswith("rabbitmq:4.1")
    assert env_of("rabbitmq")["RABBITMQ_NODENAME"] == "rabbit@localhost"
    assert "/var/lib/rabbitmq" in [str(mount).split(":")[1] for mount in rabbitmq["volumes"]]
    assert "rabbitmq-data" in document()["volumes"]


def test_only_the_api_has_a_domain_and_nothing_publishes_a_port() -> None:
    for name, service in services().items():
        # `ports` would publish on the host, past the firewall; Dokploy routes the domain to
        # the container port on the compose network.
        assert "ports" not in service, name
    assert [str(port) for port in services()["api"]["expose"]] == ["8080"]


def test_no_secret_is_written_in_the_file() -> None:
    for name, service in services().items():
        env = service.get("environment") or {}
        assert isinstance(env, dict)
        for key, value in env.items():
            if re.search(r"KEY|SECRET|PASS|TOKEN|DB_URL", str(key)):
                assert str(value).startswith("${"), f"{name}/{key}"


def test_keeps_five_connections_where_the_database_is_used() -> None:
    for name, service in services().items():
        env = env_of(name) if service.get("environment") else {}
        uses_db = "SUPABASE_DB_URL" in env
        assert env.get("DB_POOL_SIZE") == ("5" if uses_db else None), name


def test_only_the_diagnosis_worker_builds_the_pdf_libraries() -> None:
    for name in consumers() | scheduled():
        args = build_args(name)
        if name == "worker-diagnosis":
            assert args["SYSTEM_PACKAGES"] == PDF_PACKAGES
        else:
            assert "SYSTEM_PACKAGES" not in args, name


def test_every_service_restarts_and_caps_its_logs() -> None:
    for name, service in services().items():
        assert service["restart"] == "unless-stopped", name
        logging = service["logging"]
        assert logging["driver"] == "json-file", name
        assert logging["options"]["max-size"] == "10m", name
        # Dokploy warns that a fixed container name breaks its logs and metrics.
        assert "container_name" not in service, name


def test_the_env_example_lists_exactly_the_variables_the_file_reads() -> None:
    referenced = set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)", COMPOSE.read_text(encoding="utf-8")))
    listed = {
        line.split("=", 1)[0].strip()
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert listed == referenced

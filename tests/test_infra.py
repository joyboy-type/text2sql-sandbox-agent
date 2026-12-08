from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_docker_compose_ports_and_services():
    compose_path = ROOT / "docker-compose.yml"
    assert compose_path.exists(), "docker-compose.yml must exist"
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))

    services = data["services"]
    assert {"postgres", "redis", "api"}.issubset(services.keys())

    # Fixed port constraints: FastAPI 8002, PostgreSQL 5432, Redis db1
    assert "5432:5432" in services["postgres"]["ports"]
    assert "8002:8002" in services["api"]["ports"]
    assert services["api"]["environment"]["APP_PORT"] == 8002
    assert services["api"]["environment"]["REDIS_URL"].endswith("/1")
    assert services["api"]["environment"]["POSTGRES_PORT"] == 5432

    # Init SQL scripts mounted into Postgres
    volumes = services["postgres"]["volumes"]
    assert any("./db/init:/docker-entrypoint-initdb.d" in v for v in volumes)


def test_db_init_scripts_present_and_valid():
    schema_sql = (ROOT / "db/init/01_schema_and_seed.sql").read_text(encoding="utf-8")
    ro_sql = (ROOT / "db/init/02_readonly_user.sql").read_text(encoding="utf-8")

    expected_tables = [
        "regions",
        "customers",
        "merchants",
        "categories",
        "products",
        "orders",
        "order_items",
        "payments",
        "shipments",
        "refunds",
        "marketing_campaigns",
        "campaign_attributions",
    ]
    for tbl in expected_tables:
        assert f"CREATE TABLE IF NOT EXISTS {tbl}" in schema_sql

    assert "text2sql_readonly" in ro_sql
    assert "default_transaction_read_only = on" in ro_sql
    assert "GRANT SELECT ON ALL TABLES IN SCHEMA public TO text2sql_readonly" in ro_sql
    assert "REVOKE CREATE ON SCHEMA public" in ro_sql

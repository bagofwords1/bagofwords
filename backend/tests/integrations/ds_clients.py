"""
Data Source Integration Tests

Tests connectivity and schema access for data source clients.
Run locally: pytest backend/tests/integrations/ds_clients.py -v
Run specific: pytest backend/tests/integrations/ds_clients.py -k "snowflake" -v
"""
import os
import json
import importlib
import pytest
import logging
from typing import Dict, Any, Generator
from contextlib import contextmanager
from pathlib import Path

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# =============================================================================
# SOURCE OF TRUTH: Data sources to test
# =============================================================================
# kms_lighthouse is deliberately absent: it has no catalog (get_schemas() returns []),
# so _run_connection_test's table-count assertion can never pass. Verify it with
# tools/kms_lighthouse/mock_kms_server.py and its unit/e2e tests.
# confluence_dc is absent for the same reason: verify it with
# tools/confluence/mock_confluence_server.py and its unit/e2e tests.
DATA_SOURCES = [
    "netapp_ontap",  # customer-run ONTAP validation; see tools/netapp/README.md
    "brocade",  # Real switch or tools/brocade/simulated_api.py; credentials via integrations.json.
    # Infra appliance connectors: a real appliance, or the loopback simulator in
    # tools/<vendor>/simulated_api.py (set <VENDOR>_TEST_URL + credentials; the
    # simulator needs <VENDOR>_TEST_ALLOW_HTTP=true).
    "f5_bigip",
    "checkpoint",
    "dell_ome",
    "hpe_oneview",
    "cisco_apic",
    "sharepoint_onprem",  # Real SharePoint Server; configure in integrations.json.
    # Real SharePoint Server lists (SHAREPOINT_LISTS_TEST_* env vars), or
    # tools/agent/mock_sharepoint_lists_server.py for a loopback NTLM lab.
    "sharepoint_onprem_lists",
    "postgresql",
    "mysql",
    # Remote mode: a Starburst Galaxy (or Enterprise) cluster configured in
    # integrations.json with a service account; Galaxy's free tier works.
    #   {"starburst": {"enabled": true, "host": "<account>-<cluster>.trino.galaxy.starburst.io",
    #                  "port": 443, "protocol": "https", "catalog": "tpch", "schema": "sf1",
    #                  "additional_catalogs": "tpcds", "role": "public",
    #                  "user": "<service-account>@<account>.galaxy.starburst.io", "password": "..."}}
    "starburst",
    # Temporarily skipped: the CI Snowflake trial account is suspended for lack
    # of a payment method, so every connection fails in the driver
    # (ProgrammingError 000666 / SQLSTATE 57014) before any client code runs.
    # Not a client defect — re-enable as soon as billing is restored, since
    # #1069 added Snowflake foreign-key introspection that this is the only
    # live coverage for.
    pytest.param("snowflake", marks=pytest.mark.skip(reason="CI Snowflake account suspended (billing); tracked separately")),
    # Temporarily skipped: the CI BigQuery test dataset returns 0 tables
    # (empty dataset / lapsed permissions), unrelated to client code. Re-enable
    # once the CI service account's dataset is restored.
    pytest.param("bigquery", marks=pytest.mark.skip(reason="CI BigQuery dataset empty/permissions; tracked separately")),
    "databricks_sql",
    # Remote mode: point integrations.json at a real Glue/Athena account; a
    # multi-database `database` spec (e.g. "*_db, !billing_db") exercises the
    # `<db>.<table>` naming, a single name the legacy path.
    "aws_athena",
    "powerbi",
    "qvd",
    "teradata",
    "opensearch",
    "loki",
    "tempo",
    # Container mode: {"neo4j": {"enabled": true, "container": true}} in
    # integrations.json (neo4j:5.26, a small movies graph). The deeper live
    # checks are in tests/integrations/test_neo4j_live.py.
    "neo4j",
    # Remote mode: Zabbix is a multi-container stack (server + web + db), so it
    # doesn't fit the single-`container_cls` testcontainer pattern. Point
    # integrations.json at a live instance — `tools/zabbix/docker-compose.yaml`
    # + `seed_zabbix.py` stand one up locally with an API token.
    "zabbix",
    # Remote mode: XPLG ships a container (`tools/xplg/docker-compose.yaml`), but
    # its logs are loaded through the console, so point integrations.json at a
    # running one —
    #   {"xplg": {"enabled": true, "url": "http://localhost:30303"}}
    "xplg",
    # Remote mode: SolarWinds is a licensed Windows install, so integrations.json
    # points at either a real server or `tools/solarwinds/mock_swis.py` —
    #   {"solarwinds": {"enabled": true, "host": "localhost", "verify_ssl": false,
    #                   "username": "svc_bow", "password": "SwisMock!1"}}
    "solarwinds",
    # Remote mode: no real AppDynamics controller can run in CI (licensed
    # binaries, GBs of RAM), so integrations.json points at either a live
    # controller or the doc-shaped simulator:
    # `tools/appdynamics/docker-compose.yaml` (mock_controller.py) —
    #   {"appdynamics": {"enabled": true, "controller_url": "http://localhost:8090",
    #                    "account_name": "customer1", "username": "admin",
    #                    "password": "Secret123!"}}
    "appdynamics",
    # Remote mode: CrowdStrike ships no emulator/container for the Falcon API,
    # so integrations.json points at either a real tenant (API client with read
    # scopes) or the SDK-shaped simulator:
    # `tools/crowdstrike/docker-compose.yaml` (mock_falcon.py) —
    #   {"crowdstrike": {"enabled": true, "base_url": "http://localhost:8095",
    #                    "client_id": "bow_api", "client_secret": "FalconSecret123!"}}
    "crowdstrike",
    # Remote mode: no Aria Operations appliance can run in CI (OVA, needs ESXi
    # + a Broadcom entitlement), so integrations.json points at either a live
    # appliance or the spec-shaped simulator:
    # `tools/aria_operations/docker-compose.yaml` (mock_suite_api.py) —
    #   {"aria_operations": {"enabled": true, "url": "http://localhost:8443",
    #                        "auth_source": "LOCAL", "username": "admin",
    #                        "password": "Aria!2024"}}
    "aria_operations",
    # Remote mode: no vCenter appliance can run in CI (OVA on ESXi + a Broadcom
    # entitlement). Point VCENTER_TEST_HOST / _USERNAME / _PASSWORD (and
    # optionally VCENTER_TEST_PORT, VCENTER_TEST_CA_PEM, VCENTER_TEST_VERIFY_SSL)
    # at a real vCenter or ESXi, or at the vim25 mock
    # `tools/vcenter/docker-compose.yaml` (mock_vcenter.py, pyVmomi's own wire
    # serializer) — or use integrations.json:
    #   {"vcenter": {"enabled": true, "host": "localhost", "port": 8989,
    #                "username": "bow-ro@vsphere.local", "password": "VMware1!RO",
    #                "ca_certificate": "<tools/vcenter/.certs/ca.pem contents>"}}
    "vcenter",
    # Remote mode: no DX NetOps Spectrum OneClick can run in CI (Broadcom
    # entitlement, licensed Docker tarballs), so integrations.json points at
    # either a customer OneClick or the doc-shaped simulator:
    # `tools/spectrum/docker-compose.yaml` (mock_oneclick.py) —
    #   {"spectrum": {"enabled": true, "url": "http://localhost:8880",
    #                 "username": "bow_api", "password": "Spectrum!2024"}}
    "spectrum",
    # Remote mode: Intune is SaaS-only (no container). integrations.json points
    # at a real tenant's Entra app — or at the doc-shaped Graph stand-in
    # `tools/intune/docker-compose.yaml` (mock_graph.py), in which case the run
    # also needs BOW_GRAPH_BASE_URL=http://localhost:8095/v1.0 and
    # BOW_GRAPH_TOKEN_BASE_URL=http://localhost:8095 in the environment:
    #   {"intune": {"enabled": true, "tenant_id": "<tenant guid>",
    #               "client_id": "intune-reader", "client_secret": "Reader123!"}}
    "intune",
    # Remote mode: `tools/elastic/docker-compose.yaml` + `seed_elastic.py` stand
    # up a local Elasticsearch 8 with an API key. Not a bundled testcontainer to
    # avoid pulling in elasticsearch-py's strict server-version handshake.
    "elasticsearch",
    # Remote mode: `tools/splunk/docker-compose.yaml` + `seed_splunk.py` stand up
    # a local Splunk 9 with an auth token. Splunk's image is heavy and slow to
    # boot, so it's driven from integrations.json rather than a testcontainer.
    "splunk",
    # Remote mode: `tools/hana/docker-compose.yaml` + `seed_hana.py` stand up a
    # local SAP HANA Express (also covers SAP Datasphere's SQL path — same
    # client). ~8GB RAM and minutes to boot, so it's driven from
    # integrations.json rather than a testcontainer:
    #   {"sap_hana": {"enabled": true, "host": "localhost", "port": 39041,
    #                 "user": "SYSTEM", "password": "HXEHana1", "encrypt": false}}
    "sap_hana",
    # Container mode (testcontainers Db2 Community, ~2.6GB image, privileged,
    # ~2 min first boot): `{"db2": {"enabled": true, "container": true}}`.
    # Remote mode points at any Db2 LUW / z/OS / IBM i server instead:
    #   {"db2": {"enabled": true, "host": "db2.example.com", "port": 50000,
    #            "database": "BLUDB", "user": "...", "password": "..."}}
    # tests/integrations/test_db2_live.py covers all three products in depth.
    "db2",
    # Container mode simulates IBM i: the Db2 container with QSYS2 catalog
    # stand-ins (db2_sim.py) behind the fake Mapepire server. Remote mode
    # points at a real IBM i running mapepire-server:
    #   {"ibmi": {"enabled": true, "host": "ibmi.example.com", "port": 8076,
    #             "user": "...", "password": "...", "ssl_ca": "-----BEGIN..."}}
    "ibmi",
    # Remote mode: no free/redistributable BusinessObjects or BW server exists,
    # so these run only against a live tenant configured in integrations.json
    # (they skip otherwise). The XMLA transport can also be smoke-tested against
    # an open-source XMLA provider (Mondrian/icCube) by pointing sap_bw at it.
    #   {"businessobjects": {"enabled": true, "host": "https://bo:6405",
    #                        "user": "Administrator", "password": "...",
    #                        "auth_type": "secEnterprise"}}
    #   {"sap_bw": {"enabled": true, "host": "https://bw:44300",
    #               "username": "BWUSER", "password": "...", "catalog": "0D_NW_C01"}}
    "businessobjects",
    "sap_bw",
    # Remote mode: no redistributable Cognos Analytics server exists, so
    # integrations.json points at a live server or at the simulator
    # `tools/cognos/docker-compose.yaml` (mock_cognos_server.py):
    #   {"cognos": {"enabled": true, "server_url": "http://localhost:9300",
    #               "namespace": "CognosEx", "username": "admin", "password": "admin123"}}
    "cognos",
    # Remote mode: no redistributable Documentum Content Server exists (licensed
    # OpenText binaries), so integrations.json points at either a live
    # `/dctm-rest` + OTDS pair or the spec-shaped simulator:
    # `tools/documentum/docker-compose.yaml` (mock_documentum_server.py) —
    #   {"documentum": {"enabled": true, "rest_url": "http://localhost:8081/dctm-rest",
    #                   "repository": "bow_demo", "allow_http": true,
    #                   "username": "dmadmin", "password": "dmadmin123"}}
    "documentum",
    # Remote mode: monday.com has no self-hostable server, so this runs only
    # against a live account configured in integrations.json (skips otherwise):
    #   {"monday": {"enabled": true, "api_token": "..."}}
    "monday",
    # Remote mode: Freshdesk has no self-hostable server. Point integrations.json at a
    # live account, or run tools/freshdesk/mock_server.py with BOW_FRESHDESK_BASE_URL:
    #   {"freshdesk": {"enabled": true, "subdomain": "acme", "api_key": "..."}}
    "freshdesk",
    # Remote mode: Configuration Manager needs Windows Server + SQL + AD, so no
    # container exists. Point integrations.json at a real lab (e.g. Microsoft's
    # "Configuration Manager current branch" Azure quickstart template) or the
    # protocol simulator `tools/mecm/mock_adminservice.py` (HTTPS + real NTLM):
    #   {"mecm": {"enabled": true, "server_url": "localhost:8443",
    #             "username": "CONTOSO\\svc_bow", "password": "Passw0rd!",
    #             "ca_certificate": "-----BEGIN CERTIFICATE-----\n..."}}
    "mecm",
    # Container mode (testcontainers k3s): the k3s admin kubeconfig is used ONLY
    # to seed tools/kubernetes/{rbac.yaml,manifests}; the client under test then
    # authenticates with the service-account access file exactly the way a
    # customer connection does. `{"kubernetes": {"enabled": true, "container": true}}`.
    "kubernetes",
    # Remote mode: Azure Cost Management has no emulator, so this runs only
    # against a live tenant configured in integrations.json (skips otherwise):
    #   {"azure_cost": {"enabled": true, "scope": "/subscriptions/<id>",
    #                   "tenant_id": "...", "client_id": "...", "client_secret": "..."}}
    # For a deeper probe of the live API shape see verify_azure_cost.py.
    "azure_cost",
]


# =============================================================================
# Container Support (requires Docker + testcontainers)
# =============================================================================
CONTAINER_REGISTRY: Dict[str, Any] = {}

try:
    from testcontainers.db2 import Db2Container

    _DB2_PASSWORD = "BowDb2Test1"

    def _db2_dsn(c) -> str:
        return (f"DATABASE=TESTDB;HOSTNAME={c.get_container_host_ip()};"
                f"PORT={c.get_exposed_port(50000)};PROTOCOL=TCPIP;UID=db2inst1;PWD={_DB2_PASSWORD};")

    def _db2_container(image):
        return Db2Container(image, password=_DB2_PASSWORD, dbname="testdb")

    def _db2_seed(c):
        from tests.integrations.db2_sim import seed

        seed(_db2_dsn(c))

    def _ibmi_kwargs(c):
        import ibm_db_dbi

        from tests.mocks.fake_mapepire import FakeMapepireServer

        dsn = _db2_dsn(c)
        srv = FakeMapepireServer(lambda: ibm_db_dbi.connect(dsn, "", "")).start()
        return {"host": "127.0.0.1", "port": srv.port, "user": srv.user,
                "password": srv.password, "ssl_ca": srv.cert_pem, "schema": "SALES"}

    CONTAINER_REGISTRY["db2"] = {
        "container_cls": _db2_container,
        "image": "icr.io/db2_community/db2:latest",
        "seed_fn": _db2_seed,
        "get_kwargs": lambda c: {
            "host": c.get_container_host_ip(), "port": int(c.get_exposed_port(50000)),
            "database": "TESTDB", "user": "db2inst1", "password": _DB2_PASSWORD,
        },
    }
    CONTAINER_REGISTRY["ibmi"] = {
        "container_cls": _db2_container,
        "image": "icr.io/db2_community/db2:latest",
        "seed_fn": _db2_seed,
        "get_kwargs": _ibmi_kwargs,
    }
except ImportError:
    pass

try:
    from testcontainers.postgres import PostgresContainer
    CONTAINER_REGISTRY["postgresql"] = {
        "container_cls": PostgresContainer,
        "image": "postgres:15",
        "get_kwargs": lambda c: {
            "host": c.get_container_host_ip(),
            "port": c.get_exposed_port(5432),
            "database": c.dbname,
            "schema": "public",
            "user": c.username,
            "password": c.password,
        },
        "seed_sql": [
            "CREATE TABLE users (id SERIAL PRIMARY KEY, name VARCHAR(100), email VARCHAR(100))",
            "CREATE TABLE orders (id SERIAL PRIMARY KEY, user_id INT REFERENCES users(id), total DECIMAL(10,2))",
            # Materialized view: not exposed via information_schema, must be
            # discovered via pg_catalog (see PostgresqlClient).
            "CREATE MATERIALIZED VIEW user_order_totals AS "
            "SELECT u.id, u.name, SUM(o.total) AS total "
            "FROM users u LEFT JOIN orders o ON o.user_id = u.id GROUP BY u.id, u.name",
        ],
    }
except ImportError:
    pass

try:
    from testcontainers.core.container import DockerContainer

    class _OpenSearchContainer(DockerContainer):
        """Single-node OpenSearch with the security plugin disabled.

        testcontainers' bundled OpenSearch module pulls in opensearch-py,
        which the app deliberately avoids (the client is plain REST), so
        this thin core-API wrapper is used instead.
        """

        def __init__(self, image: str = "opensearchproject/opensearch:2.19.1"):
            super().__init__(image)
            self.with_exposed_ports(9200)
            self.with_env("discovery.type", "single-node")
            self.with_env("DISABLE_SECURITY_PLUGIN", "true")
            self.with_env("OPENSEARCH_JAVA_OPTS", "-Xms512m -Xmx512m")

        def base_url(self) -> str:
            return f"http://{self.get_container_host_ip()}:{self.get_exposed_port(9200)}"

    def _seed_opensearch(container: "_OpenSearchContainer") -> None:
        import time
        import requests

        base = container.base_url()
        deadline = time.time() + 120
        while True:
            try:
                if requests.get(base, timeout=2).status_code == 200:
                    break
            except Exception:
                pass
            if time.time() > deadline:
                raise TimeoutError("OpenSearch container did not become ready in 120s")
            time.sleep(2)

        requests.put(
            f"{base}/orders",
            json={"mappings": {"properties": {
                "order_id": {"type": "keyword"},
                "status": {"type": "keyword"},
                "total": {"type": "double"},
                "customer": {"properties": {"tier": {"type": "keyword"}}},
            }}},
            timeout=10,
        ).raise_for_status()
        bulk = (
            '{"index":{"_index":"orders"}}\n'
            '{"order_id":"o1","status":"active","total":120.5,"customer":{"tier":"gold"}}\n'
            '{"index":{"_index":"orders"}}\n'
            '{"order_id":"o2","status":"cancelled","total":15.0,"customer":{"tier":"silver"}}\n'
        )
        resp = requests.post(
            f"{base}/_bulk?refresh=true",
            data=bulk,
            headers={"Content-Type": "application/x-ndjson"},
            timeout=10,
        )
        resp.raise_for_status()
        assert not resp.json().get("errors"), f"bulk seed failed: {resp.text}"

    CONTAINER_REGISTRY["opensearch"] = {
        "container_cls": _OpenSearchContainer,
        "image": "opensearchproject/opensearch:2.19.1",
        "get_kwargs": lambda c: {
            "host": c.get_container_host_ip(),
            "port": c.get_exposed_port(9200),
        },
        "seed_fn": _seed_opensearch,
    }
except ImportError:
    pass

try:
    from testcontainers.core.container import DockerContainer

    class _LokiContainer(DockerContainer):
        def __init__(self, image: str = "grafana/loki:3.5.0"):
            super().__init__(image)
            self.with_exposed_ports(3100)

        def base_url(self) -> str:
            return f"http://{self.get_container_host_ip()}:{self.get_exposed_port(3100)}"

    def _seed_loki(container: "_LokiContainer") -> None:
        import time
        import requests

        base = container.base_url()
        deadline = time.time() + 120
        while True:
            try:
                if requests.get(f"{base}/ready", timeout=2).status_code == 200:
                    break
            except requests.exceptions.RequestException:
                pass
            if time.time() > deadline:
                raise TimeoutError("Loki container did not become ready in 120s")
            time.sleep(1)

        now = time.time_ns()
        requests.post(
            f"{base}/loki/api/v1/push",
            json={"streams": [
                {"stream": {"service_name": "checkout", "env": "test"}, "values": [
                    [str(now - 2_000_000_000), '{"level":"ERROR","message":"payment timeout"}'],
                    [str(now - 1_000_000_000), '{"level":"INFO","message":"paid"}'],
                ]},
            ]},
            timeout=10,
        ).raise_for_status()

    CONTAINER_REGISTRY["loki"] = {
        "container_cls": _LokiContainer,
        "image": "grafana/loki:3.5.0",
        "get_kwargs": lambda c: {"base_url": c.base_url()},
        "seed_fn": _seed_loki,
    }
except ImportError:
    pass

try:
    import tempfile

    from testcontainers.core.container import DockerContainer

    _TEMPO_CONFIG = """
server: {http_listen_port: 3200}
distributor: {receivers: {otlp: {protocols: {http: {endpoint: "0.0.0.0:4318"}}}}}
storage: {trace: {backend: local, wal: {path: /tmp/tempo/wal}, local: {path: /tmp/tempo/blocks}}}
"""

    class _TempoContainer(DockerContainer):
        def __init__(self, image: str = "grafana/tempo:2.10.3"):
            super().__init__(image)
            config_dir = tempfile.mkdtemp(prefix="bow-tempo-")
            os.chmod(config_dir, 0o755)
            with open(os.path.join(config_dir, "tempo.yaml"), "w") as f:
                f.write(_TEMPO_CONFIG)
            self.with_exposed_ports(3200, 4318)
            self.with_volume_mapping(config_dir, "/etc/tempo", "ro")
            self.with_command("-config.file=/etc/tempo/tempo.yaml")

        def url(self, port: int) -> str:
            return f"http://{self.get_container_host_ip()}:{self.get_exposed_port(port)}"

    def _seed_tempo(container: "_TempoContainer") -> None:
        import time
        import requests

        base = container.url(3200)

        def wait_until(what, check):
            deadline = time.time() + 120
            while True:
                try:
                    if check():
                        return
                except requests.exceptions.RequestException:
                    pass
                if time.time() > deadline:
                    raise TimeoutError(f"Tempo: {what} did not happen in 120s")
                time.sleep(1)

        wait_until("ready", lambda: requests.get(f"{base}/ready", timeout=2).status_code == 200)
        now = time.time_ns()
        requests.post(
            f"{container.url(4318)}/v1/traces",
            json={"resourceSpans": [{
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]},
                "scopeSpans": [{"spans": [{
                    "traceId": "0" * 31 + "1", "spanId": "0" * 15 + "1", "name": "GET /cart", "kind": 2,
                    "startTimeUnixNano": str(now - 2_000_000_000), "endTimeUnixNano": str(now - 1_000_000_000),
                }]}],
            }]},
            timeout=10,
        ).raise_for_status()
        services = f"{base}/api/v2/search/tag/resource.service.name/values"
        wait_until("the seeded trace", lambda: requests.get(services, timeout=5).json().get("tagValues"))

    CONTAINER_REGISTRY["tempo"] = {
        "container_cls": _TempoContainer,
        "image": "grafana/tempo:2.10.3",
        "get_kwargs": lambda c: {"base_url": c.url(3200)},
        "seed_fn": _seed_tempo,
    }
except ImportError:
    pass

try:
    from testcontainers.k3s import K3SContainer

    _K8S_TOOLS = os.path.join(os.path.dirname(__file__), "..", "..", "..", "tools", "kubernetes")

    class _K3sContainer(K3SContainer):
        """k3s with tools/kubernetes mounted read-only at /bow so the seed can
        `kubectl apply` inside the container — no host kubectl needed."""

        def __init__(self, image="rancher/k3s:v1.31.4-k3s1"):
            super().__init__(image)
            self.with_volume_mapping(os.path.abspath(_K8S_TOOLS), "/bow", "ro")

    def _k3s_exec(container, *cmd: str) -> str:
        code, out = container.exec(list(cmd))
        text = out.decode("utf-8", errors="replace") if isinstance(out, bytes) else str(out)
        assert code == 0, f"{' '.join(cmd)} failed ({code}): {text[-800:]}"
        return text

    def _seed_kubernetes(container) -> None:
        import time
        _k3s_exec(container, "kubectl", "apply", "-f", "/bow/rbac.yaml")
        _k3s_exec(container, "kubectl", "apply", "-f", "/bow/manifests/50-crd.yaml")
        _k3s_exec(container, "kubectl", "wait", "--for=condition=established", "--timeout=60s", "crd/widgets.example.com")
        _k3s_exec(container, "kubectl", "apply", "-f", "/bow/manifests/")
        # The token controller populates the Secret asynchronously.
        for _ in range(60):
            tok = _k3s_exec(container, "kubectl", "-n", "bagofwords", "get", "secret", "bagofwords-reader-token",
                            "-o", "jsonpath={.data.token}").strip()
            if tok:
                return
            time.sleep(1)
        raise AssertionError("service-account token was never populated")

    def _k3s_access_file(container) -> str:
        import base64
        import yaml
        ca_b64 = _k3s_exec(container, "kubectl", "-n", "bagofwords", "get", "secret", "bagofwords-reader-token",
                           "-o", "jsonpath={.data.ca\\.crt}").strip()
        tok_b64 = _k3s_exec(container, "kubectl", "-n", "bagofwords", "get", "secret", "bagofwords-reader-token",
                            "-o", "jsonpath={.data.token}").strip()
        server = yaml.safe_load(container.config_yaml())["clusters"][0]["cluster"]["server"]
        # What tools/kubernetes/print_access_file.sh prints.
        return yaml.safe_dump({
            "apiVersion": "v1", "kind": "Config",
            "clusters": [{"name": "bagofwords", "cluster": {"server": server, "certificate-authority-data": ca_b64}}],
            "users": [{"name": "bagofwords-reader", "user": {"token": base64.b64decode(tok_b64).decode()}}],
            "contexts": [{"name": "bagofwords", "context": {"cluster": "bagofwords", "user": "bagofwords-reader"}}],
            "current-context": "bagofwords",
        })

    CONTAINER_REGISTRY["kubernetes"] = {
        "container_cls": _K3sContainer,
        "image": "rancher/k3s:v1.31.4-k3s1",
        "get_kwargs": lambda c: {"access_file": _k3s_access_file(c)},
        "seed_fn": _seed_kubernetes,
    }
except ImportError:
    pass

try:
    from testcontainers.neo4j import Neo4jContainer

    def _seed_neo4j(container) -> None:
        with container.get_driver() as driver, driver.session() as s:
            s.run(
                "CREATE (k:Person {name: 'Keanu Reeves'})-[:ACTED_IN {roles: ['Neo']}]->"
                "(m:Movie {title: 'The Matrix', released: 1999})"
            ).consume()

    CONTAINER_REGISTRY["neo4j"] = {
        "container_cls": Neo4jContainer,
        "image": "neo4j:5.26-community",
        "get_kwargs": lambda c: {
            "uri": f"bolt://{c.get_container_host_ip()}:{c.get_exposed_port(7687)}",
            "username": c.username,
            "password": c.password,
        },
        "seed_fn": _seed_neo4j,
    }
except ImportError:
    pass

try:
    from testcontainers.mysql import MySqlContainer
    CONTAINER_REGISTRY["mysql"] = {
        "container_cls": MySqlContainer,
        "image": "mysql:8",
        "get_kwargs": lambda c: {
            "host": c.get_container_host_ip(),
            "port": c.get_exposed_port(3306),
            "database": c.dbname,
            "user": c.username,
            "password": c.password,
        },
        "seed_sql": [
            "CREATE TABLE users (id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(100), email VARCHAR(100))",
            "CREATE TABLE orders (id INT AUTO_INCREMENT PRIMARY KEY, user_id INT, total DECIMAL(10,2), FOREIGN KEY (user_id) REFERENCES users(id))",
        ],
    }
except ImportError:
    pass


# =============================================================================
# Credentials Loading
# =============================================================================
def load_credentials() -> Dict[str, Any]:
    """Load credentials from integrations.json in the tests folder."""
    credentials_path = os.path.join(os.path.dirname(__file__), "integrations.json")
    if not os.path.exists(credentials_path):
        return {}
    with open(credentials_path, "r") as file:
        return json.load(file)


CREDENTIALS: Dict[str, Any] = load_credentials()
# Support both flat and nested structures
DS_CREDENTIALS: Dict[str, Any] = CREDENTIALS.get("data_sources", CREDENTIALS)


def ds_kwargs(name: str) -> Dict[str, Any]:
    """
    Extract and normalize kwargs for a data source from credentials.
    Skips the test if the data source is missing or disabled.
    """
    if name == "aria_operations" and os.environ.get("ARIA_TEST_URL"):
        return {
            "url": os.environ["ARIA_TEST_URL"],
            "username": os.environ["ARIA_TEST_USERNAME"],
            "password": os.environ["ARIA_TEST_PASSWORD"],
            "auth_source": os.environ.get("ARIA_TEST_AUTH_SOURCE", "LOCAL"),
        }
    if name == "spectrum" and os.environ.get("SPECTRUM_TEST_URL"):
        return {
            "url": os.environ["SPECTRUM_TEST_URL"],
            "username": os.environ.get("SPECTRUM_TEST_USERNAME"),
            "password": os.environ.get("SPECTRUM_TEST_PASSWORD"),
            "token": os.environ.get("SPECTRUM_TEST_TOKEN"),
            "verify_ssl": os.environ.get("SPECTRUM_TEST_VERIFY_SSL", "true") != "false",
        }
    if name == "vcenter" and os.environ.get("VCENTER_TEST_HOST"):
        return {
            "host": os.environ["VCENTER_TEST_HOST"],
            "port": int(os.environ.get("VCENTER_TEST_PORT", "443")),
            "username": os.environ["VCENTER_TEST_USERNAME"],
            "password": os.environ["VCENTER_TEST_PASSWORD"],
            "ca_certificate": os.environ.get("VCENTER_TEST_CA_PEM"),
            "verify_ssl": os.environ.get("VCENTER_TEST_VERIFY_SSL", "true") != "false",
        }
    if name == "netapp_ontap" and os.environ.get("NETAPP_URL"):
        return {
            "url": os.environ["NETAPP_URL"],
            "username": os.environ["NETAPP_USERNAME"],
            "password": os.environ["NETAPP_PASSWORD"],
            "ca_certificate": os.environ.get("NETAPP_CA_PEM"),
            "allow_http": os.environ.get("NETAPP_SIMULATOR") == "true",
        }
    if name == "f5_bigip" and os.environ.get("F5_TEST_URL"):
        return {
            "url": os.environ["F5_TEST_URL"],
            "username": os.environ["F5_TEST_USERNAME"],
            "password": os.environ["F5_TEST_PASSWORD"],
            "ca_certificate": os.environ.get("F5_TEST_CA_PEM"),
            "allow_http": os.environ.get("F5_TEST_ALLOW_HTTP") == "true",
        }
    if name == "checkpoint" and os.environ.get("CHECKPOINT_TEST_URL"):
        creds = (
            {"api_key": os.environ["CHECKPOINT_TEST_API_KEY"]}
            if os.environ.get("CHECKPOINT_TEST_API_KEY")
            else {"username": os.environ["CHECKPOINT_TEST_USERNAME"], "password": os.environ["CHECKPOINT_TEST_PASSWORD"]}
        )
        return {
            "url": os.environ["CHECKPOINT_TEST_URL"],
            **creds,
            "domain": os.environ.get("CHECKPOINT_TEST_DOMAIN"),
            "ca_certificate": os.environ.get("CHECKPOINT_TEST_CA_PEM"),
            "allow_http": os.environ.get("CHECKPOINT_TEST_ALLOW_HTTP") == "true",
        }
    if name == "dell_ome" and os.environ.get("OME_TEST_URL"):
        return {
            "url": os.environ["OME_TEST_URL"],
            "username": os.environ["OME_TEST_USERNAME"],
            "password": os.environ["OME_TEST_PASSWORD"],
            "ca_certificate": os.environ.get("OME_TEST_CA_PEM"),
            "allow_http": os.environ.get("OME_TEST_ALLOW_HTTP") == "true",
        }
    if name == "hpe_oneview" and os.environ.get("ONEVIEW_TEST_URL"):
        return {
            "url": os.environ["ONEVIEW_TEST_URL"],
            "username": os.environ["ONEVIEW_TEST_USERNAME"],
            "password": os.environ["ONEVIEW_TEST_PASSWORD"],
            "ca_certificate": os.environ.get("ONEVIEW_TEST_CA_PEM"),
            "allow_http": os.environ.get("ONEVIEW_TEST_ALLOW_HTTP") == "true",
        }
    if name == "cisco_apic" and os.environ.get("APIC_TEST_URL"):
        secret = (
            {"private_key": Path(os.environ["APIC_TEST_PRIVATE_KEY_FILE"]).read_text(), "certificate_name": os.environ["APIC_TEST_CERT_NAME"]}
            if os.environ.get("APIC_TEST_PRIVATE_KEY_FILE")
            else {"password": os.environ["APIC_TEST_PASSWORD"]}
        )
        return {
            "url": os.environ["APIC_TEST_URL"],
            "username": os.environ["APIC_TEST_USERNAME"],
            **secret,
            "login_domain": os.environ.get("APIC_TEST_LOGIN_DOMAIN"),
            "ca_certificate": os.environ.get("APIC_TEST_CA_PEM"),
            "allow_http": os.environ.get("APIC_TEST_ALLOW_HTTP") == "true",
        }
    if name == "brocade" and os.environ.get("BROCADE_TEST_URL"):
        return {
            "url": os.environ["BROCADE_TEST_URL"],
            "username": os.environ["BROCADE_USER"],
            "password": os.environ["BROCADE_PASSWORD"],
            "vf_ids": os.environ.get("BROCADE_TEST_VF_IDS", ""),
            "allow_http": os.environ.get("BROCADE_TEST_ALLOW_HTTP") == "true",
        }
    if name == "sharepoint_onprem" and os.environ.get("SHAREPOINT_TEST_SITE_URL"):
        return {
            "site_url": os.environ["SHAREPOINT_TEST_SITE_URL"],
            "api_mode": os.environ.get("SHAREPOINT_TEST_API_MODE", "modern"),
            "username": os.environ.get("SHAREPOINT_TEST_USERNAME"),
            "password": os.environ.get("SHAREPOINT_TEST_PASSWORD"),
            "allow_http": os.environ.get("SHAREPOINT_TEST_ALLOW_HTTP") == "true",
            "drive_name": os.environ.get("SHAREPOINT_TEST_LIBRARY", "Documents"),
            "folder_path": os.environ.get("SHAREPOINT_TEST_FOLDER", ""),
            "recursive": True,
        }
    if name == "sharepoint_onprem_lists" and os.environ.get("SHAREPOINT_LISTS_TEST_SITE_URL"):
        return {
            "site_url": os.environ["SHAREPOINT_LISTS_TEST_SITE_URL"],
            "username": os.environ.get("SHAREPOINT_LISTS_TEST_USERNAME"),
            "password": os.environ.get("SHAREPOINT_LISTS_TEST_PASSWORD"),
            "lists": os.environ.get("SHAREPOINT_LISTS_TEST_LISTS", "*"),
            "allow_http": os.environ.get("SHAREPOINT_LISTS_TEST_ALLOW_HTTP") == "true",
        }
    cfg = dict(DS_CREDENTIALS.get(name, {}))
    if not cfg:
        pytest.skip(f"{name} missing in integrations.json (data_sources)")
    
    enabled = cfg.pop("enabled", False)
    if not enabled:
        pytest.skip(f"{name} disabled in integrations.json")

    # Remove container flag (handled separately)
    cfg.pop("container", None)

    # Merge common block if provided
    common = cfg.pop("common", {}) or {}
    if isinstance(common, dict):
        cfg.update(common)

    # Prefer nested multi-auth structure: { auth: { type, by_auth: { <type>: {...} } } }
    auth = cfg.pop("auth", None)
    if isinstance(auth, dict):
        auth_type = auth.get("type")
        by_auth = auth.get("by_auth") or {}
        if auth_type and isinstance(by_auth, dict):
            selected = by_auth.get(auth_type, {})
            if isinstance(selected, dict):
                cfg.update(selected)

    # Also support a flat structure: { auth_type: "...", "...": { ... } }
    flat_auth_type = cfg.pop("auth_type", None)
    if flat_auth_type and isinstance(cfg.get(flat_auth_type), dict):
        flat_selected = cfg.pop(flat_auth_type)
        cfg.update(flat_selected)

    return cfg


def is_container_mode(name: str) -> bool:
    """Check if data source is configured for container mode."""
    cfg = DS_CREDENTIALS.get(name, {})
    return cfg.get("container", False) and cfg.get("enabled", False)


@contextmanager
def get_container_kwargs(name: str) -> Generator[Dict[str, Any], None, None]:
    """
    Spin up a container and yield connection kwargs.
    Seeds test data if configured.
    """
    if name not in CONTAINER_REGISTRY:
        pytest.skip(f"No container support for {name} (install testcontainers)")
    
    reg = CONTAINER_REGISTRY[name]
    container_cls = reg["container_cls"]
    image = reg.get("image", "latest")
    
    logger.info(f"{name}: Starting container ({image})...")
    
    with container_cls(image) as container:
        # Seed test data if provided
        seed_sql = reg.get("seed_sql", [])
        if seed_sql:
            import sqlalchemy
            url = container.get_connection_url()
            # Use pymysql driver for MySQL (mysqldb not installed)
            if url.startswith("mysql://"):
                url = url.replace("mysql://", "mysql+pymysql://", 1)
            engine = sqlalchemy.create_engine(url)
            with engine.connect() as conn:
                for sql in seed_sql:
                    conn.execute(sqlalchemy.text(sql))
                conn.commit()
            logger.info(f"{name}: Seeded {len(seed_sql)} tables")

        # Non-SQL sources seed through a callable instead (e.g. OpenSearch
        # bulk-indexes documents over REST).
        seed_fn = reg.get("seed_fn")
        if seed_fn:
            seed_fn(container)
            logger.info(f"{name}: Seeded via seed_fn")

        # Get kwargs for our client
        kwargs = reg["get_kwargs"](container)
        yield kwargs


# =============================================================================
# Dynamic Client Factory
# =============================================================================
def get_client(ds_name: str, **kwargs):
    """
    Dynamically import and instantiate a data source client.
    Mirrors the logic in DataSourceService._resolve_client_by_type().
    """
    if ds_name in {"netapp_ontap", "f5_bigip", "checkpoint", "dell_ome", "hpe_oneview", "cisco_apic"}:
        # Explicit registry client_path is the contract (CheckPointClient, HpeOneViewClient …
        # do not follow the TitleCase-from-snake_case convention below).
        from app.schemas.data_source_registry import resolve_client_class
        return resolve_client_class(ds_name)(**kwargs)
    module_name = f"app.data_sources.clients.{ds_name.lower()}_client"
    # Convert snake_case to TitleCase for class name (e.g., aws_redshift -> AwsRedshift)
    title = "".join(word[:1].upper() + word[1:] for word in ds_name.split("_"))
    class_name = f"{title}Client"
    
    try:
        module = importlib.import_module(module_name)
        ClientClass = getattr(module, class_name)
        return ClientClass(**kwargs)
    except (ImportError, AttributeError) as e:
        raise ValueError(f"Unable to load client for {ds_name}: {e}")


# =============================================================================
# Parametrized Integration Test
# =============================================================================
@pytest.mark.parametrize("ds_name", DATA_SOURCES)
def test_data_source_connection(ds_name: str) -> None:
    """
    Test connectivity and schema access for a data source.
    
    Supports two modes via integrations.json:
    - Remote: "container": false (or omitted) - uses credentials to connect
    - Container: "container": true - spins up Docker container
    
    This mirrors what DataSourceService.test_new_data_source_connection() does:
    1. Test basic connectivity via test_connection()
    2. Validate schema access via get_schemas()
    """
    # Determine mode and get credentials
    if is_container_mode(ds_name):
        # Container mode: spin up Docker and run test inside context
        with get_container_kwargs(ds_name) as cfg:
            _run_connection_test(ds_name, cfg)
    else:
        # Remote mode: use credentials from integrations.json
        cfg = ds_kwargs(ds_name)
        _run_connection_test(ds_name, cfg)


def _run_connection_test(ds_name: str, cfg: Dict[str, Any]) -> None:
    """Run the actual connection + schema test."""
    # Instantiate client
    client = get_client(ds_name, **cfg)
    
    # Step 1: Test connectivity
    logger.info(f"{ds_name}: Testing connection...")
    conn_result = client.test_connection()
    assert conn_result.get("success"), f"{ds_name} connection failed: {conn_result.get('message')}"
    logger.info(f"{ds_name}: Connection successful")
    
    # Step 2: Test schema access
    logger.info(f"{ds_name}: Fetching schemas...")
    schemas = client.get_schemas()
    table_count = len(schemas) if schemas else 0
    logger.info(f"{ds_name}: Found {table_count} tables")
    assert table_count > 0, f"{ds_name}: No tables found. Check schema/dataset name or permissions."
    
    # Log sample tables
    for schema in schemas[:5]:
        table_name = schema.name if hasattr(schema, "name") else schema.get("name", "unknown")
        logger.info(f"{ds_name}: Table: {table_name}")

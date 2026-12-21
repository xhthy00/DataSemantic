import json
import sqlite3
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from wren_semantic.app import create_app
from wren_semantic.config import Settings
from wren_semantic.errors import ServiceError
from wren_semantic.studio_store import StudioStore

TOKEN = "studio-binding-test-token-" + "b" * 40
PASSWORD = "studio-binding-admin-password"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SOURCE = {
    "name": "学情只读库",
    "dialect": "postgres",
    "host": "db.internal",
    "port": 5432,
    "database": "education",
    "user": "analytics_reader",
    "password": "source-secret-primary",
    "tls": "require",
}


@pytest.fixture
def settings(tmp_path):
    return Settings(
        service_token=TOKEN,
        studio_enabled=True,
        studio_password=PASSWORD,
        studio_data_dir=tmp_path / "studio",
        # Studio mode must ignore the legacy registration file completely.
        execution_sources_path=tmp_path / "legacy-file-does-not-exist.json",
    )


def login(client):
    response = client.post("/studio/api/login", json={"password": PASSWORD})
    assert response.status_code == 200
    client.headers["X-Studio-CSRF"] = response.json()["csrf"]


def mock_scanner(client):
    scanner = AsyncMock(return_value={"connected": True, "schemas": ["public"]})
    client.app.state.database_scanner.inspect = scanner
    return scanner


def add_source(client, **overrides):
    response = client.post("/studio/api/execution-sources", json={**SOURCE, **overrides})
    assert response.status_code == 201, response.text
    return response.json()["source"]


def connection_body(values):
    return {key: value for key, value in values.items() if key != "name"}


def test_studio_sources_are_visual_encrypted_and_never_return_password(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/studio/api/execution-sources").status_code == 401
        login(client)
        assert client.get("/studio/api/execution-sources").json() == {"sources": []}
        scanner = mock_scanner(client)

        created = add_source(client)
        source_id = created["source_id"]
        assert source_id.startswith("src-") and len(source_id) == 36
        assert created["name"] == SOURCE["name"]
        assert created["dialect"] == "postgres"
        assert created["host"] == SOURCE["host"]
        assert created["port"] == 5432
        assert created["database"] == SOURCE["database"]
        assert created["user"] == SOURCE["user"]
        assert created["binding_count"] == 0
        assert created["has_password"] is True
        assert "password" not in created and "password_ciphertext" not in created
        assert SOURCE["password"] not in client.get("/studio/api/execution-sources").text
        scanner.assert_awaited_once()
        assert scanner.await_args.args[0] == "test"

        # The SQLite value is ciphertext; only the in-process store can decrypt it.
        with sqlite3.connect(settings.studio_data_dir / "studio.db") as db:
            ciphertext = db.execute(
                "SELECT password_ciphertext FROM execution_sources WHERE source_id=?",
                (source_id,),
            ).fetchone()[0]
        assert SOURCE["password"] not in ciphertext
        assert ciphertext.startswith("gAAAA")
        assert (settings.studio_data_dir / "execution-sources.key").is_file()
        store = StudioStore(settings.studio_data_dir)
        assert (
            store.get_execution_source(source_id, include_password=True)["password"]
            == (SOURCE["password"])
        )

        # Creation requires a password and names are unique without case sensitivity.
        scanner.reset_mock()
        response = client.post(
            "/studio/api/execution-sources",
            json={**SOURCE, "name": "新源", "password": ""},
        )
        assert response.status_code == 422
        created_second = add_source(client, name="Analytics Reader")
        # Case-insensitive duplicate names are rejected before connecting.
        scanner.reset_mock()
        duplicate = client.post(
            "/studio/api/execution-sources",
            json={**SOURCE, "name": "analytics reader"},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "SOURCE_NAME_EXISTS"
        scanner.assert_not_awaited()
        assert (
            client.delete(
                f"/studio/api/execution-sources/{created_second['source_id']}"
            ).status_code
            == 200
        )

        # Stored-source tests and candidate tests both use the server-side credential.
        scanner.reset_mock()
        tested = client.post(f"/studio/api/execution-sources/{source_id}/test")
        assert tested.status_code == 200
        assert tested.json() == {
            "source_id": source_id,
            "connected": True,
            "schemas": ["public"],
        }
        assert scanner.await_args.args[1].password.get_secret_value() == SOURCE["password"]
        changed = {**SOURCE, "host": "ro.internal", "password": "source-secret-rotated"}
        candidate = {
            **connection_body(changed),
            "source_id": source_id,
            "password": "source-secret-rotated",
        }
        assert client.post("/studio/api/execution-sources/test", json=candidate).status_code == 200
        assert "source-secret-rotated" not in client.get("/studio/api/execution-sources").text

        # Update with a blank password keeps it, while a supplied one is rotated.
        updated_payload = {**changed, "password": ""}
        updated = client.put(f"/studio/api/execution-sources/{source_id}", json=updated_payload)
        assert updated.status_code == 200, updated.text
        assert updated.json()["source"]["host"] == "ro.internal"
        assert "password" not in updated.json()["source"]
        store = StudioStore(settings.studio_data_dir)
        assert (
            store.get_execution_source(source_id, include_password=True)["password"]
            == (SOURCE["password"])
        )
        rotated = client.put(
            f"/studio/api/execution-sources/{source_id}",
            json={**updated_payload, "name": "学情只读库（轮换密码）", "password": "new-secret"},
        )
        assert rotated.status_code == 200, rotated.text
        assert "new-secret" not in rotated.text
        store = StudioStore(settings.studio_data_dir)
        assert store.get_execution_source(source_id, include_password=True)["password"] == (
            "new-secret"
        )
        assert (
            client.post(
                "/studio/api/execution-sources/test",
                json={
                    **connection_body(changed),
                    "source_id": source_id,
                    "host": "overridden.internal",
                },
            ).status_code
            == 200
        )

        # Invalid hosts never echo the password and still use the same error shape.
        bad = {**SOURCE, "name": "坏主机", "host": "http://db/path", "password": "leak-me-not"}
        response = client.post("/studio/api/execution-sources", json=bad)
        assert response.status_code == 422
        assert "leak-me-not" not in response.text
        response = client.post(
            "/studio/api/execution-sources/test", json={**connection_body(SOURCE), "password": None}
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "SOURCE_PASSWORD_REQUIRED"

        assert client.delete(f"/studio/api/execution-sources/{source_id}").status_code == 200
        assert client.delete(f"/studio/api/execution-sources/{source_id}").status_code == 404
        assert client.post(f"/studio/api/execution-sources/{source_id}/test").status_code == 404
        assert client.get("/studio/api/execution-sources").json() == {"sources": []}


def test_persistent_binding_bound_query_and_source_lifecycle(settings):
    with TestClient(create_app(settings)) as client:
        login(client)
        scanner = mock_scanner(client)
        source = add_source(client)
        source_id = source["source_id"]
        mysql = add_source(
            client,
            name="MySQL 只读库",
            dialect="mysql",
            host="mysql.internal",
            port=3306,
            database="reports",
            user="mysql_reader",
        )
        row = next(
            item
            for item in client.get("/studio/api/bundles").json()["bundles"]
            if item["bundle_id"] == "education-demo-v1"
        )
        assert row["binding"] is None
        assert row["available_sources"] == [source_id]
        route = "/studio/api/bundles/education-demo-v1/execution"
        body = dict(source_id=source_id, manifest_hash=row["manifest_hash"], expected=None)
        # Published version/source dialect mismatch is rejected before binding.
        wrong = {**body, "source_id": mysql["source_id"]}
        assert client.put(route, json=wrong).status_code == 422
        missing = {**body, "source_id": "src-does-not-exist"}
        assert client.put(route, json=missing).status_code == 404
        # Stale manifest hashes cannot be bound.
        assert client.put(route, json={**body, "manifest_hash": "0" * 64}).status_code == 409
        bound = client.put(route, json=body)
        assert bound.status_code == 200, bound.text
        first = bound.json()["binding"]
        assert first["source_id"] == source_id and len(first["binding_id"]) == 32
        # Repeating the same optimistic concurrency token is stale now.
        assert client.put(route, json=body).status_code == 409

        # The service API exposes a capability id, never the source id/password.
        listed = client.get("/internal/v1/bundles", headers=AUTH).json()["bundles"]
        record = next(item for item in listed if item["bundle_id"] == "education-demo-v1")
        assert record["binding_id"] == first["binding_id"]
        assert "source_id" not in record
        assert "password" not in str(record)

        # Source mutation is constrained while a published version relies on it.
        edit = {**SOURCE, "name": source["name"]}
        assert (
            client.put(f"/studio/api/execution-sources/{source_id}", json=edit).status_code == 200
        )
        identity_change = {
            **{key: value for key, value in edit.items() if key != "password"},
            "host": "different.internal",
        }
        denied = client.put(f"/studio/api/execution-sources/{source_id}", json=identity_change)
        assert denied.status_code == 409
        assert denied.json()["error"]["code"] == "SOURCE_IN_USE"
        removed = client.delete(f"/studio/api/execution-sources/{source_id}")
        assert removed.status_code == 409
        assert removed.json()["error"]["code"] == "SOURCE_IN_USE"
        assert (
            source["name"] in removed.json()["error"]["message"]
            or "education-demo-v1" in removed.json()["error"]["message"]
        )

        # Rotate to a new binding before executing; the previous capability is stale.
        second_response = client.put(route, json={**body, "expected": first["binding_id"]})
        assert second_response.status_code == 200, second_response.text
        second = second_response.json()["binding"]
        assert second["binding_id"] != first["binding_id"]

        def query(
            capability, sql="SELECT AVG(valid_score) AS average_score FROM student_subject_score"
        ):
            return client.post(
                "/internal/v1/query",
                headers=AUTH,
                json={
                    "bundle_id": "education-demo-v1",
                    "manifest_hash": row["manifest_hash"],
                    "binding_id": capability,
                    "semantic_sql": sql,
                    "max_rows": 25,
                },
            )

        stale = query(first["binding_id"])
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "BINDING_CHANGED"

        executor = AsyncMock(
            return_value=(
                {
                    "columns": ["average_score"],
                    "rows": [[75.5]],
                    "row_count": 1,
                    "truncated": False,
                },
                7,
            )
        )
        client.app.state.executor.execute = executor
        result = query(second["binding_id"])
        assert result.status_code == 200, result.text
        payload = result.json()
        assert payload["bundle_id"] == "education-demo-v1"
        assert payload["binding_id"] == second["binding_id"]
        assert payload["rows"] == [[75.5]] and payload["duration_ms"] == 7
        call = executor.await_args
        connection, physical_sql, max_rows, _, _ = call.args
        assert connection.database == "education"
        assert connection.password.get_secret_value() == SOURCE["password"]
        assert max_rows == 25
        assert "edu_analysis" in physical_sql
        assert executor.await_count == 1

        # Bound queries accept published logical objects, not physical/schema names or writes.
        for invalid in [
            "SELECT * FROM pg_catalog.pg_tables",
            'SELECT * FROM "student_subject_score"; SELECT 1',
            "SELECT * FROM information_schema.tables",
            "SELECT * FROM missing_logical_object",
        ]:
            rejected = query(second["binding_id"], invalid)
            assert rejected.status_code == 422, (invalid, rejected.text)
            assert rejected.json()["error"]["stage"] == "planning"
        assert executor.await_count == 1
        for code, stage in [("INVALID_SQL", "validation"), ("QUERY_FAILED", "execution")]:
            executor.side_effect = ServiceError(code, "rejected", 422)
            rejected = query(second["binding_id"])
            assert rejected.json()["error"]["stage"] == stage
            assert rejected.json()["request_id"]
        executor.side_effect = None
        assert (
            client.post(
                "/internal/v1/execute",
                headers=AUTH,
                json={"source_id": source_id, "physical_sql": "SELECT 1"},
            ).status_code
            == 403
        )

        # Only the latest optimistic token can unbind; old requests are rejected.
        assert client.put(route, json={**body, "expected": first["binding_id"]}).status_code == 409
        unbound = client.put(
            route, json={**body, "source_id": None, "expected": second["binding_id"]}
        )
        assert unbound.status_code == 200
        assert unbound.json()["binding"] is None
        assert query(second["binding_id"]).status_code == 409
        record = next(
            item
            for item in client.get("/internal/v1/bundles", headers=AUTH).json()["bundles"]
            if item["bundle_id"] == "education-demo-v1"
        )
        assert "binding_id" not in record

        # With no bindings the connection target may change; blank password keeps existing.
        moved = client.put(
            f"/studio/api/execution-sources/{source_id}",
            json={**identity_change, "name": "迁移后的只读库"},
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["source"]["host"] == "different.internal"
        assert client.delete(f"/studio/api/execution-sources/{source_id}").status_code == 200
        assert (
            client.delete(f"/studio/api/execution-sources/{mysql['source_id']}").status_code == 200
        )
        kept = add_source(client, name="持久化执行源")

    # Sources, password ciphertext, and releases survive an application restart.
    with TestClient(create_app(settings)) as restarted:
        login(restarted)
        scanner = mock_scanner(restarted)
        found = restarted.get("/studio/api/execution-sources").json()["sources"]
        assert [item["source_id"] for item in found] == [kept["source_id"]]
        assert found[0]["name"] == "持久化执行源"
        assert "password" not in found[0]
        # The persisted encryption key can still decrypt a source after restart.
        db_record = StudioStore(settings.studio_data_dir).get_execution_source(
            kept["source_id"], include_password=True
        )
        assert db_record["password"] == SOURCE["password"]
        persisted = add_source(restarted, name="重启后新增")
        assert persisted["has_password"] is True
        assert scanner.await_count == 1


def test_execution_source_encryption_requires_matching_key(tmp_path, settings):
    store = StudioStore(settings.studio_data_dir)
    source = store.create_execution_source(
        {
            "name": "持久源",
            "dialect": "postgres",
            "host": "db",
            "port": 5432,
            "database": "edu",
            "user": "reader",
            "tls": "require",
        },
        "survives-restart",
    )
    reopened = StudioStore(settings.studio_data_dir)
    assert reopened.get_execution_source(source["source_id"], include_password=True)[
        "password"
    ] == ("survives-restart")
    # Opening the database without its original key must not expose existing rows.
    copied_dir = tmp_path / "db-without-key"
    copied_dir.mkdir()
    src = sqlite3.connect(settings.studio_data_dir / "studio.db")
    dst = sqlite3.connect(copied_dir / "studio.db")
    src.backup(dst)
    src.close()
    dst.close()
    from wren_semantic.errors import ServiceError

    with pytest.raises(ServiceError) as failure:
        bad_store = StudioStore(copied_dir)
        bad_store.get_execution_source(source["source_id"], include_password=True)
    assert failure.value.code == "SOURCE_CREDENTIALS_UNREADABLE"
    assert "survives-restart" not in str(failure.value)


def test_binding_capability_survives_restart(settings):
    with TestClient(create_app(settings)) as client:
        login(client)
        mock_scanner(client)
        source = add_source(client)
        row = next(
            item
            for item in client.get("/studio/api/bundles").json()["bundles"]
            if item["bundle_id"] == "education-demo-v1"
        )
        bound = client.put(
            "/studio/api/bundles/education-demo-v1/execution",
            json={
                "source_id": source["source_id"],
                "manifest_hash": row["manifest_hash"],
                "expected": None,
            },
        )
        assert bound.status_code == 200
        capability = bound.json()["binding"]["binding_id"]

    with TestClient(create_app(settings)) as restarted:
        login(restarted)
        row = next(
            item
            for item in restarted.get("/studio/api/bundles").json()["bundles"]
            if item["bundle_id"] == "education-demo-v1"
        )
        assert row["binding"] == {"source_id": source["source_id"], "binding_id": capability}
        record = next(
            item
            for item in restarted.get("/internal/v1/bundles", headers=AUTH).json()["bundles"]
            if item["bundle_id"] == "education-demo-v1"
        )
        assert record["binding_id"] == capability


def test_opt_in_legacy_execute_accepts_studio_and_file_sources(tmp_path, monkeypatch):
    password_env = "LEGACY_EXECUTE_TEST_PASSWORD"
    monkeypatch.setenv(password_env, "legacy-file-secret")
    legacy_path = tmp_path / "execution-sources.json"
    legacy_path.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "source_id": "legacy-pg",
                        "dialect": "postgres",
                        "host": "127.0.0.1",
                        "port": 5432,
                        "database": "legacy",
                        "user": "legacy_reader",
                        "password_env": password_env,
                        "tls": "disable",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        service_token=TOKEN,
        studio_enabled=True,
        studio_password=PASSWORD,
        studio_data_dir=tmp_path / "compat-studio",
        execution_sources_path=legacy_path,
        legacy_execute_enabled=True,
    )
    with TestClient(create_app(settings)) as client:
        login(client)
        mock_scanner(client)
        source = add_source(client)
        executor = AsyncMock(
            return_value=(
                {
                    "columns": ["value"],
                    "rows": [[1]],
                    "row_count": 1,
                    "truncated": False,
                },
                3,
            )
        )
        client.app.state.executor.execute = executor

        # Studio-managed sources remain callable through the old physical-SQL contract.
        response = client.post(
            "/internal/v1/execute",
            headers=AUTH,
            json={
                "source_id": source["source_id"],
                "physical_sql": "SELECT 1",
                "max_rows": 10,
            },
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["source_id"] == source["source_id"]
        assert payload["dialect"] == "postgres"
        assert payload["rows"] == [[1]] and payload["duration_ms"] == 3
        connection, sql, max_rows, _, _ = executor.await_args.args
        assert connection.database == "education"
        assert connection.password.get_secret_value() == SOURCE["password"]
        assert sql == "SELECT 1"
        assert max_rows == 10

        # A configured legacy file is used only as a fallback for /execute.
        legacy = client.post(
            "/internal/v1/execute",
            headers=AUTH,
            json={"source_id": "legacy-pg", "physical_sql": "SELECT 2"},
        )
        assert legacy.status_code == 200, legacy.text
        assert legacy.json()["source_id"] == "legacy-pg"
        connection = executor.await_args.args[0]
        assert connection.database == "legacy"
        assert connection.password.get_secret_value() == "legacy-file-secret"
        # Legacy entries do not appear in Studio's managed-source list or bindings.
        listed = client.get("/studio/api/execution-sources").json()["sources"]
        assert [item["source_id"] for item in listed] == [source["source_id"]]

        missing = client.post(
            "/internal/v1/execute",
            headers=AUTH,
            json={"source_id": "missing", "physical_sql": "SELECT 3"},
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "SOURCE_NOT_FOUND"
        assert executor.await_count == 2


def test_opt_in_legacy_execute_without_file_uses_studio_sources_only(tmp_path):
    settings = Settings(
        service_token=TOKEN,
        studio_enabled=True,
        studio_password=PASSWORD,
        studio_data_dir=tmp_path / "compat-studio",
        legacy_execute_enabled=True,
    )
    with TestClient(create_app(settings)) as client:
        login(client)
        mock_scanner(client)
        source = add_source(client)
        executor = AsyncMock(
            return_value=(
                {
                    "columns": ["value"],
                    "rows": [[1]],
                    "row_count": 1,
                    "truncated": False,
                },
                2,
            )
        )
        client.app.state.executor.execute = executor
        response = client.post(
            "/internal/v1/execute",
            headers=AUTH,
            json={"source_id": source["source_id"], "physical_sql": "SELECT 1"},
        )
        assert response.status_code == 200, response.text
        missing = client.post(
            "/internal/v1/execute",
            headers=AUTH,
            json={"source_id": "missing", "physical_sql": "SELECT 1"},
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "SOURCE_NOT_FOUND"
        assert executor.await_count == 1

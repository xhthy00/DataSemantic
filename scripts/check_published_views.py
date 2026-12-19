"""Check every published view through the local planner and SQL validator.

Use --execute-bound only for an approved read-only smoke test of bound sources.
No SQL, rows, connection strings or binding credentials are printed.
"""

import argparse
import os
from collections import Counter
from pathlib import Path
from urllib.parse import quote

import httpx
from dotenv import load_dotenv

from wren_semantic.errors import ServiceError
from wren_semantic.execution import validate_physical_sql


def check(client, bundle, execute):
    name = bundle["bundle_id"]
    context = client.get(f"bundles/{quote(name, safe='')}/context").raise_for_status().json()
    assert context["manifest_hash"] == bundle["manifest_hash"]
    objects = context["views"] or context["models"]
    counts = Counter()
    bound = bool(bundle.get("binding_id"))
    for obj in objects:
        identifier = obj["name"].replace('"', '""')
        body = {
            "bundle_id": name,
            "manifest_hash": bundle["manifest_hash"],
            "semantic_sql": f'SELECT * FROM "{identifier}" LIMIT 1',
        }
        stage = "query" if execute and bound else "plan"
        if stage == "query":
            body.update(binding_id=bundle["binding_id"], max_rows=1)
        try:
            response = client.post(stage, json=body)
            data = response.json()
            if not response.is_success:
                error = data.get("error", {})
                print(
                    name,
                    identifier,
                    error.get("stage", stage),
                    error.get("code"),
                    data.get("request_id"),
                    flush=True,
                )
                counts["failed"] += 1
                continue
            assert data["manifest_hash"] == bundle["manifest_hash"]
            if stage == "query":
                assert data["binding_id"] == bundle["binding_id"]
                assert len(data["rows"]) == data["row_count"] <= 1
            else:
                validate_physical_sql(data["physical_sql"], bundle["dialect"])
            counts[stage] += 1
        except (ServiceError, httpx.HTTPError, ValueError, KeyError, AssertionError) as exc:
            print(name, identifier, getattr(exc, "code", type(exc).__name__), flush=True)
            counts["failed"] += 1
    print(
        name,
        "views" if context["views"] else "models",
        len(objects),
        "bound" if bound else "unbound",
        dict(counts),
        flush=True,
    )
    return counts["failed"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-bound", action="store_true")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    headers = {"Authorization": "Bearer " + os.environ["WREN_SERVICE_TOKEN"]}
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}/internal/v1/",
        headers=headers,
        timeout=45,
        trust_env=False,
    ) as client:
        bundles = client.get("bundles").raise_for_status().json()["bundles"]
        failures = sum(check(client, b, args.execute_bound) for b in bundles)
        if failures or not bundles:
            raise SystemExit(1)


if __name__ == "__main__":
    main()

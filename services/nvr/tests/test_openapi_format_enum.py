"""The `format` parameter of /clip and /report/uptime documents its values.

Both passed `enum=[...]` straight to `Query()`. FastAPI accepted any unknown
keyword there and copied it into the OpenAPI schema; newer releases reject it,
so the module failed to import and every test file that imports the API
errored at collection (Dependabot #234, 2026-11-16: "Query() got an unexpected
keyword argument 'enum'"). The values now travel as `json_schema_extra`, which
both old and new FastAPI understand.

This pins the published schema, so the change is invisible to API consumers,
and it fails at import if the stray keyword ever comes back under a FastAPI
that refuses it.

Run (from services/nvr): python -m pytest tests -q
"""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import reports, server  # noqa: E402


def _format_schema(path, endpoint):
    app = FastAPI()
    app.add_api_route(path, endpoint, methods=["GET"])
    params = app.openapi()["paths"][path]["get"]["parameters"]
    return next(p for p in params if p["name"] == "format")["schema"]


@pytest.mark.parametrize("path, endpoint, values, default", [
    ("/clip", server.get_clip, ["mp4"], "mp4"),
    ("/report/uptime", reports.uptime_report, ["xlsx", "json"], "xlsx"),
])
def test_format_lists_its_values_in_the_schema(path, endpoint, values, default):
    schema = _format_schema(path, endpoint)
    assert schema["enum"] == values
    assert schema["default"] == default
    assert schema["type"] == "string"

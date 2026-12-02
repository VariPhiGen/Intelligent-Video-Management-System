"""Documentation-only additions to the generated OpenAPI contract.

Authentication reads Request headers directly, so FastAPI cannot infer its
security schemes. Describe the reviewed integration operations explicitly,
without adding dependencies or response models that could change wire behavior.
Unreviewed routes deliberately receive no guessed security requirements.
"""
from __future__ import annotations

from copy import deepcopy

from fastapi import FastAPI


def _error(description: str, *, conflict: bool = False) -> dict:
    detail = {"type": "string"}
    if conflict:
        detail = {"anyOf": [detail, {
            "type": "object", "required": ["error", "review"],
            "properties": {"error": {"type": "string"}, "review": {"type": "object"}},
        }]}
    return {"description": description, "content": {"application/json": {"schema": {
        "type": "object", "required": ["detail"], "properties": {"detail": detail},
    }}}}


OPERATION_DOCS = {
    ("/api/cameras", "get"): {
        "summary": "List cameras",
        "description": (
            "Requires a signed-in user; camera_view is a UI gate, not a server-side "
            "capability on this read. Returns a bare array, not a pagination envelope. "
            "Use skip (default 0) and limit (default 100, maximum 1000); enabled is optional. "
            "There is no total or snapshot-consistency guarantee across pages. Relay "
            "uptime enrichment is best-effort; an unavailable relay does not fail the list. "
            "Camera UUIDs and slugs are different identifiers. CameraResponse describes "
            "the returned fields; treat camera configuration as sensitive."
        ),
        "x-required-capabilities": [],
        "responses": {401: _error("Missing, invalid or expired authentication.")},
    },
    ("/api/analytics/events", "get"): {
        "summary": "Query retained AI events",
        "description": (
            "Requires ai_analytics. Returns events newest first, ordered by started_at "
            "and id. camera is a registered camera slug; omit it for all matching cameras. "
            "from and to filter event start time and require an explicit timezone offset. "
            "Use next_before unchanged as before to fetch the next page; null means no "
            "next page. limit defaults to 50 (1–200). Expired events are excluded. "
            "Retention and concurrent arrivals can change later pages. Event playback "
            "metadata is a suggested window, not a guarantee that footage is available."
        ),
        "x-required-capabilities": ["ai_analytics"],
        "responses": {
            200: {"description": (
                "events contains event objects (id, camera, activity, zone, preset, "
                "started_at, ended_at, duration_s, confidence, track_id, object_class, "
                "attributes, source, playback). Nested shapes are not fully typed in "
                "this first documentation slice. Times are ISO 8601; ended_at may be null."
            ), "content": {"application/json": {"schema": {
                "type": "object", "required": ["events", "next_before"],
                "properties": {
                    "events": {"type": "array", "items": {"type": "object"}},
                    "next_before": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
            }, "example": {"events": [], "next_before": None}}}},
            400: _error("Invalid cursor, timezone-less date or inverted time range."),
            401: _error("Missing, invalid or expired authentication."),
            403: _error("The principal lacks ai_analytics."),
            404: _error("No registered camera matches the requested slug."),
        },
    },
    ("/api/quality/reviews/{review_id}/decision", "post"): {
        "summary": "Approve or reject a Quality review",
        "description": (
            "Requires qa_review (admin by default; other roles can be granted it). "
            "Read the review first and submit its current revision with approve or reject. "
            "The decision updates review state, increments the revision and is audited. "
            "Configured outputs may be queued; success does not prove external delivery. "
            "The response is the refreshed review object, including state, revision, "
            "publish and outputs. It is not a {review, published} envelope. A repeated "
            "or stale decision can return 409: reload and reassess instead of blindly "
            "retrying. This is a state-changing operation, including in Swagger Try it out."
        ),
        "x-required-capabilities": ["qa_review"],
        "responses": {
            200: {"description": (
                "Refreshed review. Key fields are described below; additional fields "
                "include kind, camera_slug, label, occurred_at, decided_by, decided_at, "
                "reason, created_at, box, expires_at, drawn_by, event, frame_stored and "
                "output_note. Nested publish/output shapes remain partially documented."
            ), "content": {"application/json": {"schema": {
                "type": "object", "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "state": {"type": "string", "enum": ["pending", "approved", "rejected"]},
                    "revision": {"type": "integer", "minimum": 1},
                    "publish": {"type": "object"},
                    "outputs": {"type": "array", "items": {"type": "object"}},
                }, "required": ["id", "state", "revision", "publish", "outputs"],
            }}}},
            401: _error("Missing, invalid or expired authentication."),
            403: _error("The principal lacks qa_review."),
            404: _error("No such review."),
            409: _error("Stale/already-decided review, or approval evidence has expired. "
                        "detail is either a message or an error plus refreshed review.", conflict=True),
        },
    },
}


def install_api_docs(app: FastAPI) -> None:
    """Enrich lazily, after core and optional routes have been mounted."""
    generate = app.openapi

    def documented_openapi() -> dict:
        schema = generate()
        schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
        schemes["VMSBearer"] = {
            "type": "http", "scheme": "bearer", "bearerFormat": "JWT",
            "description": "Keycloak access token obtained through an approved OIDC client. "
                           "Permissions are enforced by the API, not by this schema.",
        }
        for (path, method), metadata in OPERATION_DOCS.items():
            operation = schema.get("paths", {}).get(path, {}).get(method)
            if operation is None:
                continue  # Never manufacture a route absent from this build.
            details = deepcopy(metadata)
            responses = details.pop("responses")
            operation.update(details)
            operation["security"] = [{"VMSBearer": []}]
            operation.setdefault("responses", {}).update({str(k): v for k, v in responses.items()})
        return schema

    app.openapi = documented_openapi

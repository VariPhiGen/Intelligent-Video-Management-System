"""Shared enums."""
from __future__ import annotations

from enum import Enum


# ─── Enums ────────────────────────────────────────────────────────────────────

class HealthStatus(str, Enum):
    UNKNOWN = "unknown"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    ERROR = "error"
    DISABLED = "disabled"


class CameraStage(str, Enum):
    """Camera lifecycle. Runtime health lives in health_status — orthogonal:
    'registered but disconnected' must be expressible."""

    DISCOVERED = "discovered"      # found on network, not yet probed with creds
    PROBING = "probing"            # ONVIF probe in progress
    NO_ONVIF = "no_onvif"          # reachable but no usable ONVIF service
    AUTH_FAILED = "auth_failed"    # ONVIF reachable but credentials rejected
    VERIFIED = "verified"          # ONVIF ok + RTSP stream confirmed playable
    REGISTERED = "registered"      # a real camera: relayed, monitored, recorded
    IGNORED = "ignored"            # dismissed by the admin
    UNREACHABLE = "unreachable"    # no open ports


class AlertState(str, Enum):
    """Operator workflow for an alert. Stored as a plain String(16) column (as
    stage/health_status are) rather than a PG enum, so adding a state is a code
    change and not a migration."""

    NEW = "new"                      # raised, nobody has looked
    ACKNOWLEDGED = "acknowledged"    # seen by a human
    ASSIGNED = "assigned"            # owned by someone (assigned_to)
    RESOLVED = "resolved"            # dealt with; resolution says how it landed
    DISMISSED = "dismissed"          # closed without action


class AlertSeverity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AlertResolution(str, Enum):
    """How a resolved alert actually landed. FALSE_POSITIVE is the whole point:
    per-rule false-positive rate is the feedback loop that makes rule tuning
    measurable instead of guesswork, and it cannot be derived after the fact."""

    TRUE_POSITIVE = "true_positive"
    FALSE_POSITIVE = "false_positive"
    DUPLICATE = "duplicate"
    NO_ACTION = "no_action"


class EventSource(str, Enum):
    """Where a detection came from. Kept open-ended on purpose — ONVIF Profile M
    metadata from cameras doing their own analytics would arrive as ONVIF with
    no schema change."""

    CPU = "cpu"                # the analytics service's CPU Activity Engine
    DEEPSTREAM = "deepstream"
    MOTION = "motion"
    ONVIF = "onvif"
    MANUAL = "manual"

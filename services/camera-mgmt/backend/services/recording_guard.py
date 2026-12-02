"""recording_guard.py — AI activities need the camera to be recording.

WHY. An AI event is only useful if someone can see what happened: Quality
keeps a frame taken from the recording, and the Events page plays the clip
back. With recording off there is neither, and every event says "no
recording". On 2026-11-14 seven of the ten cameras running activities on one
appliance had recording off, and all 23 AI events from one of them reached
Quality without a frame. See docs/features/ai-requires-recording.md.

THE RULE, both ways, so the bad state cannot be reached from either tab:
  * saving one or more activities needs recording on, for the camera and for
    each PTZ preset (a preset's activities run on the same recording);
  * turning recording off needs no stored activities.
Removing every activity is always allowed, so a camera already in the bad
state can always be brought out of it. Nothing here switches anything off.

ACTIVITIES ONLY. Smart Search indexing and motion detection stay independent
of recording on purpose (RecordingTab.tsx: "a site may index-and-alert while
recording only on events"). A camera recording on a weekly schedule counts as
recording: the rule looks at `recording` alone.

One module so the two endpoints, and the SPA's copy of the same rule
(frontend-react/src/pages/config/tabs/recordingGuard.ts), say the same thing.
"""
from __future__ import annotations

from typing import Any, Optional, Sequence


def activity_count(analytics_config: Optional[dict[str, Any]]) -> int:
    """How many activities a stored analytics config runs."""
    return len((analytics_config or {}).get("activities") or [])


def save_refusal(recording: bool, activities: Sequence[Any]) -> Optional[str]:
    """Why an activities save must be refused, or None if it may go ahead."""
    if activities and not recording:
        return ("Turn recording on for this camera first. AI events without a "
                "recording have no frame to review and no clip to play.")
    return None


def recording_off_refusal(activities: int) -> Optional[str]:
    """Why turning recording off must be refused, or None if it may go ahead.

    `activities` counts the camera's own and every PTZ preset's: a PTZ camera
    whose AI follows its presets runs the presets' activities, not its own.
    """
    if activities:
        return (f"This camera runs {activities} AI "
                f"{'activity' if activities == 1 else 'activities'}. "
                "Remove them on the AI tab first: AI events without a recording "
                "have no frame to review and no clip to play.")
    return None

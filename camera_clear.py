"""Keep the camera out of walls: pick an angle from which the character can be seen.

Plain maths with no Blender import, so it can be tested without rendering.
"""
from __future__ import annotations

import math

# Camera moves aimed at one character; every other move frames the whole group.
FOCUS_PRESETS = frozenset({
    "low_hero", "closeup_face", "over_shoulder", "dutch_twist", "montage_snap",
    "medium", "medium_dialogue", "dialogue", "tracking", "tracking_shot", "dolly",
    "reaction", "reaction_shot", "slow_zoom", "zoom", "push_in",
})
_TURNS = (15, 30, 45, 60, 75, 90)
_DISTANCES = (1.0, 0.8, 0.65)


def turn_about(point, anchor, yaw_deg: float, dist: float = 1.0):
    """Swing a point around the vertical line through anchor, and pull it closer."""
    a = math.radians(yaw_deg)
    dx, dy = (point[0] - anchor[0]) * dist, (point[1] - anchor[1]) * dist
    return (anchor[0] + dx * math.cos(a) - dy * math.sin(a),
            anchor[1] + dx * math.sin(a) + dy * math.cos(a), point[2])


def scale_about(point, anchor, size: float):
    """Move a point away from anchor in proportion to the character's size."""
    return tuple(a + (p - a) * size for p, a in zip(point, anchor))


def choose_angle(views, blocked, prefer: float = 0.0):
    """Return (yaw_deg, dist) for the smallest camera change that shows the character.

    views: [(camera, anchor, [points that should be visible])] sampled over the move.
    blocked(a, b): True when scenery stands between two points.
    The original angle is always kept when nothing is in the way.
    """
    def hidden(yaw, dist):
        return sum(blocked(p, turn_about(cam, anchor, yaw, dist))
                   for cam, anchor, points in views for p in points)

    best = (hidden(0.0, 1.0), 0.0, 0.0, 1.0)
    if best[0] == 0:
        return 0.0, 1.0
    for dist in _DISTANCES:
        for turn in _TURNS:
            for yaw in (turn, -turn):
                cost = abs(yaw - prefer) + (1.0 - dist) * 120.0
                best = min(best, (hidden(yaw, dist), cost, yaw, dist))
    return best[2], best[3]

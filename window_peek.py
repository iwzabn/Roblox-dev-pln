"""Show someone looking in through the cottage window.

The set's window is a painted pane on a solid wall. For a shot with a cast member in
the `window_outside` slot this opens the wall, puts the night sky behind it, brings the
face down into the opening and frames it past the people in the room.
"""
from __future__ import annotations

SLOTS = ("window_outside", "window_giant")
WINDOW = (2.95, 8.54, 2.3)  # middle of the right-hand window in build_cottage
OPENING = (1.5, 1.3)
HEAD = 2.2  # height of the eyes of an unscaled head, tipped forward
FILL = 2.35  # largest size at which both eyes still fit in the opening
CAMERA, TARGET, LENS = (2.15, 1.5, 2.3), (2.32, WINDOW[1], 2.05), 57.0
INSIDE = ((1.55, 6.5, 0.0), (0.45, 7.0, 0.0), (-1.0, 6.0, 0.0))


def wanted(room: str, cast) -> bool:
    return room == "cottage" and any(str(m.get("slot") or "").lower().strip() in SLOTS for m in cast)


def drop(u: float) -> float:
    """How far above the window the face still is: it leans down in the first 40% of the line."""
    k = min(1.0, max(0.0, (u - 0.05) / 0.35))
    return 1.0 - k * k * (3.0 - 2.0 * k)


def layout(cast, sizes, u: float):
    """[(position, size)] for each cast member at u (0..1)."""
    spots, room = [], iter(INSIDE)
    for m, size in zip(cast, sizes):
        if str(m.get("slot") or "").lower().strip() in SLOTS:
            size = min(size, FILL)
            spots.append(((WINDOW[0], WINDOW[1] + 0.35 + 0.75 * size, WINDOW[2] - HEAD * size + 1.9 * size * drop(u)), size))
        else:
            spots.append((next(room, INSIDE[-1]), size))
    return spots


class Opening:
    """The hole in the wall, for one shot."""

    def __init__(self, bs, room_col):
        import bpy
        self.bpy, self.hidden = bpy, []
        self.col = bpy.data.collections.new("window_peek")
        bpy.context.scene.collection.children.link(self.col)
        x, y, z = WINDOW
        cutter = bs.create_box("wp_cut", (OPENING[0], 1.6, OPENING[1]), (x, y + 0.3, z), bs.make_mat("ct_wall", "#E8D8B6"), self.col, bevel=0.0)
        cutter.hide_render = cutter.hide_viewport = True
        bs.create_box("wp_sky", (30.0, 0.1, 30.0), (x, y + 9.0, z), bs.make_mat("wp_sky", "#16244A", roughness=0.9), self.col, bevel=0.0)
        self.wall = room_col.objects["ct_bw"]
        self.cut = self.wall.modifiers.new("window_peek", "BOOLEAN")
        self.cut.operation, self.cut.object, self.cut.solver = "DIFFERENCE", cutter, "EXACT"
        for o in room_col.objects:  # the pane, and the plant standing in front of the face
            if o.name in (f"ct_window_{x}", f"ct_pot_{x}", f"ct_plant_{x}", f"ct_wf_{x}_v", f"ct_wf_{x}_h"):
                self.hidden.append((o, o.hide_render, o.hide_viewport))
                o.hide_render = o.hide_viewport = True

    def close(self):
        self.wall.modifiers.remove(self.cut)
        for o, render, viewport in self.hidden:
            o.hide_render, o.hide_viewport = render, viewport
        for o in list(self.col.objects):
            self.bpy.data.objects.remove(o, do_unlink=True)
        self.bpy.data.collections.remove(self.col)

"""Global virtual cursor mode for gamepad-driven touch navigation."""

from __future__ import annotations

import math
import time
from typing import Callable

from gi.repository import GLib

from waydroid_helper.controller.android.input import AMotionEventAction as Motion
from waydroid_helper.controller.core.control_msg import InjectTouchEventMsg
from waydroid_helper.controller.core.event_bus import Event, EventBus, EventType


class CursorModeSession:
    """A temporary pointer controlled by a gamepad stick.

    While active, gamepad input should be routed here instead of gameplay
    widgets. The cursor moves over the full device screen and can emit a
    single touch contact for tap/drag/scroll interactions.
    """

    SPEED_PX_PER_SEC = 900.0
    TICK_MS = 16

    def __init__(self, event_bus: EventBus, pointer_id_manager, screen_geometry, on_changed: Callable[[], None] | None = None):
        self.event_bus = event_bus
        self.pointer_id_manager = pointer_id_manager
        self.screen_geometry = screen_geometry
        self.on_changed = on_changed
        self.active = False
        self.x = 0.0
        self.y = 0.0
        self._vector = (0.0, 0.0)
        self._timer = 0
        self._last_tick = 0.0
        self._pointer_down = False

    @property
    def position(self) -> tuple[float, float]:
        return (self.x, self.y)

    def toggle(self) -> bool:
        if self.active:
            self.deactivate()
        else:
            self.activate()
        return self.active

    def activate(self) -> None:
        if self.active:
            return
        w, h = self.screen_geometry.get_host_resolution()
        if w <= 0 or h <= 0:
            return
        self.x = w / 2
        self.y = h / 2
        self._vector = (0.0, 0.0)
        self._pointer_down = False
        self._last_tick = time.monotonic()
        self.active = True
        if not self._timer:
            self._timer = GLib.timeout_add(self.TICK_MS, self._tick)
        self._notify()

    def deactivate(self) -> None:
        if not self.active and not self._pointer_down:
            return
        self._release_pointer()
        self.active = False
        self._vector = (0.0, 0.0)
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self._notify()

    def set_vector(self, x: float, y: float) -> None:
        if not self.active:
            return
        # small deadzone
        if math.hypot(x, y) < 0.12:
            self._vector = (0.0, 0.0)
            return
        self._vector = (x, y)

    def press(self) -> bool:
        if not self.active or self._pointer_down:
            return False
        if not self._emit(Motion.DOWN):
            return False
        self._pointer_down = True
        self._notify()
        return True

    def release(self) -> bool:
        if not self._pointer_down:
            return False
        self._emit(Motion.UP)
        self._pointer_down = False
        self.pointer_id_manager.release(self)
        self._notify()
        return True

    def _release_pointer(self) -> None:
        if self._pointer_down:
            try:
                self._emit(Motion.UP)
            finally:
                self._pointer_down = False
                self.pointer_id_manager.release(self)

    def _tick(self):
        if not self.active:
            self._timer = 0
            return GLib.SOURCE_REMOVE
        now = time.monotonic()
        dt = min(0.05, max(0.0, now - self._last_tick))
        self._last_tick = now
        dx, dy = self._vector
        if dx or dy:
            w, h = self.screen_geometry.get_host_resolution()
            self.x = min(max(0.0, self.x + dx * self.SPEED_PX_PER_SEC * dt), max(0.0, w - 1))
            self.y = min(max(0.0, self.y + dy * self.SPEED_PX_PER_SEC * dt), max(0.0, h - 1))
            if self._pointer_down:
                self._emit(Motion.MOVE)
            self._notify()
        return GLib.SOURCE_CONTINUE

    def _emit(self, action) -> bool:
        w, h = self.screen_geometry.get_host_resolution()
        client_w, client_h = self.screen_geometry.get_device_resolution_for_client(int(w), int(h))
        if client_w <= 0 or client_h <= 0 or w <= 0 or h <= 0:
            return False
        if action == Motion.DOWN:
            pointer = self.pointer_id_manager.allocate(self)
            if pointer is None:
                return False
        else:
            pointer = self.pointer_id_manager.get_allocated_id(self)
            if pointer is None:
                return False
        dev_x = max(0, min(int(client_w - 1), int(self.x * client_w / w)))
        dev_y = max(0, min(int(client_h - 1), int(self.y * client_h / h)))
        msg = InjectTouchEventMsg(action, pointer, (dev_x, dev_y, client_w, client_h), (client_w, client_h), 1.0, 0, 1)
        self.event_bus.emit(Event(EventType.CONTROL_MSG, self, msg))
        return True

    def _notify(self) -> None:
        if self.on_changed:
            self.on_changed()

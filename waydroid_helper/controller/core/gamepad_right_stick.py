"""Exclusive routing of one controller's right stick during a held skill."""

import time
from math import hypot
from typing import Protocol

from waydroid_helper.controller.core.event_bus import Event, EventBus, EventType
from waydroid_helper.controller.core.key_system import KeyCombination


# Once a skill has been aimed, returning the stick toward neutral must not
# overwrite the last touch position: the cast fires where the player aimed.
AIM_ENGAGE_THRESHOLD = 0.10
# Brief cooldown after a skill aim so the right stick doesn't immediately
# become a camera/minimap cursor and disrupt gameplay.
RESUME_DELAY_S = 0.20


class SkillAim(Protocol):
    def aim_at(self, x: float, y: float) -> None: ...
    def cancel_at(self, x: float, y: float) -> None: ...
    def stop_gesture(self) -> None: ...


class GamepadRightStick:
    def __init__(self, device: object, event_bus: EventBus):
        self.device = device
        self.event_bus = event_bus
        self.position = (0.0, 0.0)
        self.owner: SkillAim | None = None
        self.binding: KeyCombination | None = None
        self.wait_for_center = False
        self._aim_engaged = False
        self._resume_after = 0.0

    def claim(self, skill: SkillAim, binding: KeyCombination) -> bool:
        if self.owner is not None:
            return False
        self.owner = skill
        self.binding = binding
        self._aim_engaged = False
        # End the existing Android camera/movement contact before the skill
        # puts down its finger. Keep the real vector for a pre-aimed cast.
        self.event_bus.emit(Event(EventType.GAMEPAD_STICK, self, (self.device, "right", 0.0, 0.0)))
        return True

    def update(self, x: float, y: float) -> bool:
        self.position = (x, y)
        if self.owner is not None:
            if hypot(x, y) >= AIM_ENGAGE_THRESHOLD:
                self._aim_engaged = True
                self.owner.aim_at(x, y)
            elif self._aim_engaged:
                # Stick returned to neutral after aiming. Let the owner decide:
                # cast-on-stick-release will cast; otherwise keep last aim latched.
                aim_neutral = getattr(self.owner, "aim_neutral", None)
                if aim_neutral is not None:
                    aim_neutral()
            return True
        if self.wait_for_center:
            self.wait_for_center = hypot(x, y) > .12
        if self.wait_for_center or time.monotonic() < self._resume_after:
            return True
        return False

    def release(self, skill: SkillAim) -> None:
        if self.owner is skill:
            self.owner = self.binding = None
            self._aim_engaged = False
            # Do not turn the tail of this aiming motion into a camera pan.
            # Another skill can still claim the current position immediately.
            self.wait_for_center = hypot(*self.position) > .12
            self._resume_after = time.monotonic() + RESUME_DELAY_S

    def cancel_at(self, x: float, y: float) -> bool:
        if self.owner is None:
            return False
        self.owner.cancel_at(x, y)
        return True

    def reset(self) -> None:
        if self.owner is not None:
            self.owner.stop_gesture()
        self.position = (0.0, 0.0)
        self.wait_for_center = False
        self._aim_engaged = False
        self._resume_after = 0.0

"""Match a new press once, then keep its action until the trigger goes up."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gi.repository import GLib

from waydroid_helper.controller.core.key_system import Key, KeyCombination
from waydroid_helper.util.log import logger

# Wait briefly so a longer gamepad chord can claim a shared button.
GAMEPAD_CHORD_WINDOW_MS = 60

if TYPE_CHECKING:
    from waydroid_helper.controller.core.gamepad_right_stick import GamepadRightStick
    from waydroid_helper.controller.widgets.base.base_widget import BaseWidget


@dataclass(frozen=True, slots=True)
class Activation:
    """The selected row and the input that started its gesture."""

    row: str
    combo: KeyCombination
    key: Key
    position: tuple[int, int]
    right_stick: GamepadRightStick | None


@dataclass(frozen=True, slots=True)
class _Binding:
    target: BaseWidget
    row: str
    combo: KeyCombination


@dataclass(slots=True)
class _Press:
    sources: int = 1
    consumed: bool = False
    bindings: list[_Binding] = field(default_factory=list)


@dataclass(slots=True)
class _Action:
    activation: Activation
    holds: int = 1


class KeyMappingManager:
    def __init__(self) -> None:
        self.cursor_position = (0, 0)
        self.has_bindings = False
        self._motion: list[Callable[[tuple[int, int]], None]] = []
        self._by_trigger: dict[Key, dict[Key | None, _Binding]] = {}
        self._prefixes: set[Key] = set()
        self._legacy: dict[Key, list[_Binding]] = {}
        self._sources: dict[object, Key] = {}
        self._held: dict[Key, _Press] = {}
        self._active: dict[tuple[BaseWidget, str], _Action] = {}
        self._pending_single: dict[object, tuple[_Binding, Key, GamepadRightStick | None, float]] = {}
        self._pending_timer: int | None = None

    def compile(self, controls: Iterable[BaseWidget]) -> None:
        """Build once when a layout becomes active, never during a key swap."""
        self.cancel()
        self._motion.clear()
        self._by_trigger.clear()
        self._prefixes.clear()
        self._legacy.clear()
        self.has_bindings = False
        for target in controls:
            if not target.SPEC.digital or any(target.binding_rows.values()):
                self.has_bindings = True
            if target.SPEC.follows_pointer:
                self._motion.append(target.on_pointer_motion)
            if not target.SPEC.digital:
                continue
            for row, combos in target.binding_rows.items():
                for combo in combos:
                    binding = _Binding(target, row, combo)
                    if combo.legacy:
                        for key in combo:
                            self._legacy.setdefault(key, []).append(binding)
                    else:
                        self._by_trigger.setdefault(combo.trigger, {})[combo.held] = binding
                        if combo.held:
                            self._prefixes.add(combo.held)
        for bindings in self._legacy.values():
            bindings.sort(key=lambda b: len(b.combo), reverse=True)

    def motion(self, position: tuple[int, int]) -> None:
        self.cursor_position = position
        for move in self._motion:
            move(position)

    def _candidates(self, key: Key) -> Iterator[_Binding]:
        ordered = self._by_trigger.get(key.logical)
        if ordered:
            # Only a key that hasn't started an action can act as a prefix.
            # Dict insertion order gives the most recent eligible one.
            for held, press in reversed(self._held.items()):
                if not press.bindings and held.logical in ordered:
                    yield ordered[held.logical]
        for binding in self._legacy.get(key, ()):
            if all(member in self._held for member in binding.combo):
                yield binding
        if ordered and None in ordered:
            yield ordered[None]

    def _has_pending_right_stick_chord(self, held_key: Key) -> bool:
        for _trigger, ordered in self._by_trigger.items():
            binding = ordered.get(held_key.logical)
            if binding is not None and getattr(binding.target, "uses_right_stick", False):
                return True
        return False

    def _schedule_pending(self) -> None:
        if self._pending_timer is not None:
            GLib.source_remove(self._pending_timer)
            self._pending_timer = None
        if not self._pending_single:
            return
        earliest = min(deadline for *_rest, deadline in self._pending_single.values())
        delay_ms = max(1, int((earliest - time.monotonic()) * 1000 + 0.999))
        self._pending_timer = GLib.timeout_add(delay_ms, self._flush_pending)

    def _flush_pending(self) -> bool:
        self._pending_timer = None
        now = time.monotonic()
        due = [(source, payload) for source, payload in self._pending_single.items() if payload[3] <= now]
        for source, (binding, key, right_stick, _deadline) in due:
            self._pending_single.pop(source, None)
            press = self._held.get(key)
            if press is None:
                continue
            if press.bindings:
                continue
            started = self._start(binding, key, right_stick)
            if started is None:
                press.consumed = True
                continue
            if not started:
                continue
            press.consumed = True
            press.bindings.append(binding)
        self._schedule_pending()
        return GLib.SOURCE_REMOVE

    def _cancel_pending_for_source(self, source: object) -> None:
        if self._pending_single.pop(source, None) is not None:
            self._schedule_pending()

    def press(
        self,
        key: Key,
        source: object,
        *,
        position: tuple[int, int] | None = None,
        right_stick: GamepadRightStick | None = None,
    ) -> bool:
        if source in self._sources:
            return self._held[self._sources[source]].consumed
        if position is not None:
            self.cursor_position = position
        # An old layout can explicitly name a side. Otherwise both Ctrl keys
        # (and a macro holding Ctrl) are sources of one logical press.
        if key not in self._legacy:
            key = key.logical
        if key not in self._by_trigger and key not in self._prefixes and key not in self._legacy:
            return False
        self._sources[source] = key
        if key in self._held:
            press = self._held[key]
            press.sources += 1
            return press.consumed

        press = self._held[key] = _Press(consumed=key.logical in self._prefixes)
        for binding in self._candidates(key):
            if press.bindings and not binding.combo.legacy:
                break
            if (binding.combo.held is None and not binding.combo.legacy
                    and key.logical in self._prefixes
                    and getattr(binding.target, "uses_right_stick", False)
                    and self._has_pending_right_stick_chord(key)):
                self._pending_single[source] = (binding, key, right_stick, time.monotonic() + GAMEPAD_CHORD_WINDOW_MS / 1000)
                self._schedule_pending()
                press.consumed = True
                continue
            started = self._start(binding, key, right_stick)
            if started is None:
                # An action that failed mid-gesture must not also send the
                # original key or mouse button to Android.
                press.consumed = True
                break
            if not started:
                continue
            press.consumed = True
            if binding.combo.unordered:
                # Legacy chords complete in either order and end on any UP.
                for member in binding.combo:
                    self._held[member].bindings.append(binding)
            else:
                press.bindings.append(binding)
            if binding.combo.held is not None and not binding.combo.legacy:
                for src, held_key in list(self._sources.items()):
                    if held_key == binding.combo.held:
                        self._cancel_pending_for_source(src)
            if not binding.combo.legacy or key.is_wheel:
                break
            # Old layouts can intentionally send a key to several targets.
        return press.consumed

    def _start(self, binding: _Binding, key: Key, right_stick: GamepadRightStick | None) -> bool | None:
        slot = (binding.target, binding.row)
        if action := self._active.get(slot):
            # Multiple alternative keys can hold a single touch together.
            action.holds += 1
            return True
        activation = Activation(binding.row, binding.combo, key, self.cursor_position, right_stick)
        self._active[slot] = _Action(activation)
        try:
            if binding.target.on_key_triggered(activation):
                return True
        except Exception:
            logger.exception("Failed to start mapping %s", binding.combo)
            self._active.pop(slot, None)
            binding.target.stop_gesture()
            return None
        self._active.pop(slot, None)
        return False

    def release(self, source: object) -> None:
        pending = self._pending_single.pop(source, None)
        if pending is not None:
            self._schedule_pending()
            binding, pkey, right_stick, _deadline = pending
            press = self._held.get(pkey)
            if press is not None and not press.bindings:
                started = self._start(binding, pkey, right_stick)
                if started is True:
                    press.consumed = True
                    press.bindings.append(binding)
                elif started is None:
                    press.consumed = True
        key = self._sources.pop(source, None)
        if key is None:
            return
        press = self._held[key]
        press.sources -= 1
        if press.sources:
            return
        del self._held[key]
        for binding in press.bindings:
            if binding.combo.unordered:
                for member in binding.combo:
                    if member in self._held:
                        self._held[member].bindings.remove(binding)
            slot = (binding.target, binding.row)
            action = self._active[slot]
            action.holds -= 1
            if not action.holds:
                del self._active[slot]
                binding.target.on_key_released(action.activation)

    def pulse(self, key: Key, *, position: tuple[int, int] | None = None) -> bool:
        try:
            return self.press(key, key, position=position)
        finally:
            self.release(key)

    def cancel(self) -> None:
        # The window stops all gestures, including toggles and timed gestures
        # that outlive their keys. Cancellation must not run release macros.
        if self._pending_timer is not None:
            GLib.source_remove(self._pending_timer)
            self._pending_timer = None
        self._pending_single.clear()
        self._sources.clear()
        self._held.clear()
        self._active.clear()

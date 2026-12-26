#!/usr/bin/env python3
"""
按键映射管理器
负责管理和处理所有的按键映射订阅和触发
"""
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Protocol

from gi.repository import GLib

from waydroid_helper.controller.core.event_bus import (Event, EventType,
                                                       EventBus)
from waydroid_helper.controller.core.handler.event_handlers import (
    InputEvent,
    InputEventSource,
    InputEventType,
)
from waydroid_helper.controller.core.key_system import Key, KeyCombination
from waydroid_helper.util.log import logger


# A controller chord is only distinguishable from its first button after the
# second button arrives. Wait briefly so the chord can claim the gesture before
# any overlapping single-button binding starts one.
GAMEPAD_CHORD_WINDOW_MS = 60


class KeyMappingTarget(Protocol):
    """Object that can receive key mapping callbacks."""

    @property
    def is_reentrant(self) -> bool: ...

    @property
    def uses_right_stick(self) -> bool: ...

    def on_key_triggered(
        self,
        key_combination: KeyCombination | None = None,
        event: InputEvent | None = None,
    ) -> bool:
        ...

    def on_key_released(
        self,
        key_combination: KeyCombination | None = None,
        event: InputEvent | None = None,
    ) -> bool:
        ...


@dataclass(slots=True)
class KeySubscription:
    """按键订阅信息"""

    target: KeyMappingTarget
    condition: Callable[[], bool] | None = None
    required_states: list[str] | None = None
    reentrant: bool | None = None


class KeyMappingManager:
    """按键映射管理器 - 单例"""

    def __init__(self, event_bus: EventBus):
        self._key_subscriptions: dict[KeyCombination, list[KeySubscription]] = {}
        self._chords_by_key: dict[Key, tuple[KeyCombination, ...]] = {}
        self._pressed_keys: set[Key] = set()
        self._triggered_mappings: set[KeyCombination] = set()
        # Single-button gamepad bindings held back while a longer chord that
        # shares the same key could still complete.
        self._deferred_presses: dict[KeyCombination, tuple[InputEvent, float]] = {}
        self._deferred_timeout_id: int | None = None

        # 为了检查依赖状态，需要一个对widget状态的引用，暂时留空
        self._widget_states: dict[int, dict[str, Any]] = {}
        self.event_bus = event_bus

        self.event_bus.subscribe(
            EventType.MACRO_KEY_PRESSED, self._on_macro_key_pressed
        )
        self.event_bus.subscribe(
            EventType.MACRO_KEY_RELEASED, self._on_macro_key_released
        )

    def _on_macro_key_pressed(self, event: Event[Key]):
        self.handle_key_press(
            InputEvent(
                event_type=InputEventType.KEY_PRESS,
                key=event.data,
                source=InputEventSource.MACRO,
            )
        )

    def _on_macro_key_released(self, event: Event[Key]):
        self.handle_key_release(
            InputEvent(
                event_type=InputEventType.KEY_RELEASE,
                key=event.data,
                source=InputEventSource.MACRO,
            )
        )

    def subscribe(
        self,
        target: KeyMappingTarget,
        key_combination: KeyCombination,
        condition: Callable[[], bool] | None = None,
        required_states: list[str] | None = None,
        reentrant: bool | None = None,
    ) -> bool:
        """订阅按键事件"""
        if not key_combination:
            return False

        subscription = KeySubscription(
            target=target,
            condition=condition,
            required_states=required_states,
            reentrant=reentrant,
        )

        if key_combination not in self._key_subscriptions:
            self._key_subscriptions[key_combination] = []
            # Bindings change in the editor. Keep dispatch ordered and safe
            # to iterate even if a callback changes the subscriptions.
            for key in key_combination.get_frozen_keys():
                chords = self._chords_by_key.get(key, ())
                self._chords_by_key[key] = tuple(
                    sorted((*chords, key_combination), key=len, reverse=True)
                )
        self._key_subscriptions[key_combination].append(subscription)

        return True

    def sync_bindings(self, target: KeyMappingTarget, bindings: set[KeyCombination]) -> None:
        """Reconcile the complete binding set without disturbing shared chords.

        Two editor regions can temporarily bind the same chord during a swap.
        The dispatch table owns one subscription per target and chord, so only
        the final union can tell us whether the last reference was removed.
        Keep unchanged subscriptions in place to preserve dispatch order.
        """
        current = set(self.get_subscriptions(target))
        for combo in current - bindings:
            self.unsubscribe_key(target, combo)
        for combo in bindings - current:
            self.subscribe(target, combo)

    def unsubscribe(self, widget: KeyMappingTarget) -> bool:
        """取消widget的所有按键订阅"""
        for combo in self.get_subscriptions(widget):
            self.unsubscribe_key(widget, combo)
        return True

    def unsubscribe_key(
        self, widget: KeyMappingTarget, key_combination: KeyCombination
    ) -> bool:
        """取消widget的特定按键订阅"""
        subscriptions = self._key_subscriptions.get(key_combination)
        if subscriptions is None:
            return True
        remaining = [sub for sub in subscriptions if sub.target is not widget]
        if remaining:
            self._key_subscriptions[key_combination] = remaining
            return True
        del self._key_subscriptions[key_combination]
        self._triggered_mappings.discard(key_combination)
        if self._deferred_presses.pop(key_combination, None) is not None:
            self._schedule_deferred_flush()
        for key in key_combination.get_frozen_keys():
            chords = tuple(c for c in self._chords_by_key[key] if c != key_combination)
            if chords:
                self._chords_by_key[key] = chords
            else:
                del self._chords_by_key[key]
        return True

    def get_subscriptions(self, widget: KeyMappingTarget) -> list[KeyCombination]:
        """获取widget的所有按键订阅"""
        result: list[KeyCombination] = []

        for key_combination, subscriptions in self._key_subscriptions.items():
            if any(sub.target is widget for sub in subscriptions):
                result.append(key_combination)

        return result

    def _is_reentrant(self, sub: KeySubscription) -> bool:
        # The editor can change cast timing without rebinding the key.
        if sub.reentrant is not None:
            return sub.reentrant
        return sub.target.is_reentrant

    def _check_subscription_conditions(self, subscription: KeySubscription) -> bool:
        """检查订阅的触发条件"""
        if subscription.condition and not subscription.condition():
            return False

        if subscription.required_states:
            widget_states = self._widget_states.get(id(subscription.target), {})
            for state_name in subscription.required_states:
                if not widget_states.get(state_name):
                    return False

        return True

    def _dispatch_combo(self, combo: KeyCombination, event: InputEvent) -> bool:
        active = combo in self._triggered_mappings
        if not active:
            # Reserve the chord during callbacks so a nested key press
            # cannot start the same non-reentrant gesture a second time.
            self._triggered_mappings.add(combo)
        handled = False
        try:
            for sub in self._key_subscriptions.get(combo, ()):
                if active and not self._is_reentrant(sub):
                    # Consume auto-repeat without starting a second gesture.
                    handled = True
                    continue
                if self._check_subscription_conditions(sub) and sub.target.on_key_triggered(combo, event):
                    handled = True
        finally:
            if not active and not handled:
                self._triggered_mappings.discard(combo)
        return handled

    def _uses_right_stick(self, combo: KeyCombination) -> bool:
        # Only skill-style chords need exclusive aim arbitration. A plain
        # modifier tap (e.g. L1+X on a single-click widget) has no conflict
        # with the single-button skill sharing L1.
        return any(
            getattr(sub.target, "uses_right_stick", False)
            for sub in self._key_subscriptions.get(combo, ())
        )

    def _defer_combo(self, combo: KeyCombination, event: InputEvent) -> None:
        if combo in self._triggered_mappings:
            return
        deadline = time.monotonic() + GAMEPAD_CHORD_WINDOW_MS / 1000
        existing = self._deferred_presses.get(combo)
        if existing is not None:
            if existing[1] >= deadline:
                return
            self._deferred_presses[combo] = (existing[0], deadline)
        else:
            self._deferred_presses[combo] = (event, deadline)
        self._extend_deferred_subsets(combo, deadline)
        self._schedule_deferred_flush()

    def _extend_deferred_subsets(
        self, longer: KeyCombination, deadline: float
    ) -> None:
        for combo, (event, pending_deadline) in tuple(self._deferred_presses.items()):
            if (
                len(combo) < len(longer)
                and combo.is_subset_of(longer)
                and pending_deadline < deadline
            ):
                self._deferred_presses[combo] = (event, deadline)

    def _extend_deferred_for_incomplete(
        self, incomplete: list[KeyCombination]
    ) -> None:
        if not self._deferred_presses or not incomplete:
            return
        deadline = time.monotonic() + GAMEPAD_CHORD_WINDOW_MS / 1000
        updated = False
        for longer in incomplete:
            for combo, (event, pending_deadline) in tuple(
                self._deferred_presses.items()
            ):
                if (
                    len(combo) < len(longer)
                    and combo.is_subset_of(longer)
                    and pending_deadline < deadline
                ):
                    self._deferred_presses[combo] = (event, deadline)
                    updated = True
        if updated:
            self._schedule_deferred_flush()

    def _schedule_deferred_flush(self) -> None:
        if self._deferred_timeout_id is not None:
            GLib.source_remove(self._deferred_timeout_id)
            self._deferred_timeout_id = None
        if not self._deferred_presses:
            return
        earliest = min(deadline for _, deadline in self._deferred_presses.values())
        delay_ms = max(1, int((earliest - time.monotonic()) * 1000 + 0.999))
        self._deferred_timeout_id = GLib.timeout_add(delay_ms, self._on_deferred_timeout)

    def _on_deferred_timeout(self) -> bool:
        self._deferred_timeout_id = None
        now = time.monotonic()
        due = [
            (combo, payload)
            for combo, payload in self._deferred_presses.items()
            if payload[1] <= now
        ]
        if due:
            self._flush_deferred(due)
        self._schedule_deferred_flush()
        return GLib.SOURCE_REMOVE

    def _flush_deferred(
        self, items: list[tuple[KeyCombination, tuple[InputEvent, float]]]
    ) -> list[KeyCombination]:
        for combo, _ in items:
            self._deferred_presses.pop(combo, None)
        handled_combos: list[KeyCombination] = []
        for combo, (event, _) in sorted(
            items, key=lambda item: len(item[0]), reverse=True
        ):
            if combo not in self._key_subscriptions:
                continue
            if not combo.get_frozen_keys() <= self._pressed_keys:
                continue
            if any(
                len(combo) < len(handled)
                and combo.is_subset_of(handled)
                and self._uses_right_stick(handled)
                for handled in handled_combos
            ):
                continue
            if self._dispatch_combo(combo, event):
                handled_combos.append(combo)
        self._cancel_deferred_subsets(handled_combos)
        return handled_combos

    def _cancel_deferred_subsets(self, handled: list[KeyCombination]) -> None:
        if not handled or not self._deferred_presses:
            return
        removed = False
        for combo in tuple(self._deferred_presses):
            if any(
                combo.is_subset_of(active) and self._uses_right_stick(active)
                for active in handled
            ):
                del self._deferred_presses[combo]
                removed = True
        if removed:
            self._schedule_deferred_flush()

    def _clear_deferred(self) -> None:
        if self._deferred_timeout_id is not None:
            GLib.source_remove(self._deferred_timeout_id)
            self._deferred_timeout_id = None
        self._deferred_presses.clear()

    def handle_key_press(self, event: InputEvent) -> bool:
        """仅检查包含当前按键的组合，按组合长度从长到短触发。"""
        if event.key is None:
            return False
        self._pressed_keys.add(event.key)
        chords = self._chords_by_key.get(event.key, ())

        if event.source != "gamepad":
            triggered_any = False
            for combo in chords:
                if combo.get_frozen_keys() <= self._pressed_keys:
                    triggered_any |= self._dispatch_combo(combo, event)
            return triggered_any

        complete = [
            combo for combo in chords
            if combo.get_frozen_keys() <= self._pressed_keys
        ]
        incomplete_longer = [
            combo for combo in chords
            if len(combo) > 1
            and not combo.get_frozen_keys() <= self._pressed_keys
            and self._uses_right_stick(combo)
        ]
        # Pressing another button in a longer chord restarts the arbitration
        # window for its pending subsets, so a three-button chord does not
        # lose to a single button whose timer started at the first press.
        self._extend_deferred_for_incomplete(incomplete_longer)
        handled_combos: list[KeyCombination] = []
        for combo in complete:
            # A completed chord owns the gesture: do not also start its
            # single-button or shorter-chord subsets from the same press.
            if any(
                len(combo) < len(handled)
                and combo.is_subset_of(handled)
                and self._uses_right_stick(handled)
                for handled in handled_combos
            ):
                continue
            if combo in self._triggered_mappings:
                if self._dispatch_combo(combo, event):
                    handled_combos.append(combo)
                continue
            if any(
                len(longer) > len(combo) and combo.is_subset_of(longer)
                for longer in incomplete_longer
            ):
                self._defer_combo(combo, event)
                continue
            if self._dispatch_combo(combo, event):
                handled_combos.append(combo)
        self._cancel_deferred_subsets(handled_combos)
        return bool(handled_combos)

    def handle_key_release(self, event: InputEvent) -> bool:
        """处理按键释放事件，返回事件是否被消费"""
        if event.key is None or event.key not in self._pressed_keys:
            return False
        deferred = [
            (combo, payload)
            for combo, payload in self._deferred_presses.items()
            if event.key in combo
        ]
        flushed = bool(self._flush_deferred(deferred)) if deferred else False
        if deferred:
            self._schedule_deferred_flush()
        self._pressed_keys.remove(event.key)
        return self._check_mapping_release(event.key, event) or flushed

    def _check_mapping_release(
        self, released_key: Key, event: InputEvent | None = None
    ) -> bool:
        """处理映射释放，返回是否有映射被释放"""
        released_any = False
        for combo in self._chords_by_key.get(released_key, ()):
            if combo in self._triggered_mappings:
                self._triggered_mappings.remove(combo)
                for sub in self._key_subscriptions.get(combo, ()):
                    if sub.target.on_key_released(combo, event):
                        released_any = True
        return released_any

    def print_mappings(self):
        """Print current key mappings (for debugging)"""

        if not self._key_subscriptions:
            pass
        else:
            for key_combo, subscriptions in self._key_subscriptions.items():
                for sub in subscriptions:
                    conditions = []
                    if sub.condition:
                        conditions.append("custom condition")
                    if sub.required_states:
                        conditions.append(f"required states: {sub.required_states}")
                    if self._is_reentrant(sub):
                        conditions.append("reentrant")
                    conditions_str = f" ({', '.join(conditions)})" if conditions else ""
                    logger.debug(
                        f"Mapping: {key_combo} -> "
                        f"{type(sub.target).__name__}#{id(sub.target)}{conditions_str}"
                    )

    def pulse_key(self, event):
        """Dispatch one wheel notch without retriggering unrelated held keys."""
        if event.key is None:
            return False
        pressed = self._pressed_keys | {event.key}
        # A modifier plus a notch takes precedence over the bare wheel. Keep
        # both contacts of a zoom together in a single press/release pulse.
        press = replace(event, event_type=InputEventType.KEY_PRESS)
        release = replace(event, event_type=InputEventType.KEY_RELEASE)
        handled = False
        for combo in self._chords_by_key.get(event.key, ()):
            if not combo.get_frozen_keys() <= pressed:
                continue
            for sub in tuple(self._key_subscriptions.get(combo, ())):
                if self._check_subscription_conditions(sub) and sub.target.on_key_triggered(
                    combo, press
                ):
                    sub.target.on_key_released(combo, release)
                    handled = True
            if handled:
                break
        return handled

    def release_pressed(self):
        # A focus or task change may swallow the physical release. Release
        # each active mapping once, without triggering shorter combinations.
        self._clear_deferred()
        for key in tuple(self._pressed_keys):
            self._check_mapping_release(key)
        self._pressed_keys.clear()

    def clear(self) -> None:
        """清空所有订阅和状态"""
        self._clear_deferred()
        self._key_subscriptions.clear()
        self._chords_by_key.clear()
        self._pressed_keys.clear()
        self._triggered_mappings.clear()


# # 全局实例
# key_mapping_manager = KeyMappingManager()

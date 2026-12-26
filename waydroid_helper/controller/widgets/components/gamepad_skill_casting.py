"""Hold a gamepad button and aim a virtual skill stick with the right stick."""

from gettext import gettext as _, pgettext
from math import hypot

from waydroid_helper.controller.widgets.spec import SPECS
from waydroid_helper.controller.android.input import AMotionEventAction as Motion
from waydroid_helper.controller.core.handler.event_handlers import InputEventType
from waydroid_helper.controller.widgets.base import control_art as art
from waydroid_helper.controller.widgets.base.touch_control import TouchControl
from waydroid_helper.controller.widgets.config import create_slider_config, create_switch_config
from waydroid_helper.controller.widgets.decorators import Editable, Resizable
from waydroid_helper.controller.widgets.decorators.resize_geometry import ResizeStrategy
from waydroid_helper.util.numeric import clamp


@Editable
@Resizable(resize_strategy=ResizeStrategy.CENTER)
class GamepadSkillCasting(TouchControl):
    MIN_WIDTH = MIN_HEIGHT = 25
    uses_right_stick = True
    SPEC = SPECS["gamepadskillcasting"]
    WIDGET_NAME = pgettext("Controller Widgets", "Skill Casting")
    WIDGET_DESCRIPTION = _("Hold the bound button, aim with the right stick, and release the button to cast")

    def __init__(self, x=0, y=0, width=150, height=150, **kwargs):
        diameter = min(width, height)
        super().__init__(x, y, diameter, diameter, **kwargs)
        self.stick = None
        self.add_config_item(
            create_slider_config("sensitivity", _("Aim sensitivity (%)"), 100, 25, 200)
        )
        self.add_config_item(
            create_slider_config(
                "aim_curve",
                _("Aim curve"),
                100,
                30,
                300,
                5,
                description=_("100 = linear. Higher = more precision near center, faster at edge."),
            )
        )
        self.add_config_item(
            create_switch_config(
                "cast_on_stick_release",
                _("Cast when stick returns to center"),
                False,
            )
        )

    @property
    def radius(self):
        """Maximum touch travel from the center of the placed gamepad control."""
        return self.width / 2

    def get_edit_chrome_radius(self):
        return clamp(self.radius - 4, 5, 24)

    def draw_widget_content(self, cr, width, height):
        cx, cy = width / 2, height / 2
        cap = self.get_edit_chrome_radius()
        art.disc(cr, cx, cy, cap, art.BODY, art.OUTLINE)
        art.disc(cr, cx, cy, cap * .74, (.16, .26, .32, .78))
        art.disc(cr, cx, cy, cap * .48, (.2, .34, .40, .66))
        if self.is_selected or self.is_hovered:
            art.ring(cr, cx, cy, max(1, self.radius - 1.5), self.is_selected)

    def draw_selection_border(self, cr, width, height):
        art.ring(cr, width / 2, height / 2, self.get_edit_chrome_radius(), self.is_selected)

    def on_key_triggered(self, key_combination=None, event=None):
        if (not self.mapping_mode or not event or event.event_type != InputEventType.KEY_PRESS
                or not event.right_stick or not key_combination or event.key not in key_combination):
            return False
        if self.stick or not event.right_stick.claim(self, key_combination):
            return True  # A held skill has exclusive aim until its button goes up.
        self.stick = event.right_stick
        if not self.touch(0, Motion.DOWN, *self.center):
            self.stop_gesture()
            return False
        self.aim_at(*self.stick.position)
        return True

    def aim_at(self, x, y):
        # Manette reports square axis bounds. Preserve partial deflection and
        # project only the corners onto the skill circle. Center is a valid
        # aiming position and must keep the Android finger down.
        length = hypot(x, y)
        if length <= 0:
            return
        norm = min(1.0, length)
        curve = max(0.1, float(self.get_config_value("aim_curve") or 100) / 100.0)
        sensitivity = float(self.get_config_value("sensitivity") or 100) / 100.0
        curved = clamp((norm ** curve) * sensitivity, 0.0, 1.0)
        base = self.radius / max(1.0, length)
        scale = base * (curved / norm)
        cx, cy = self.center
        self.touch(0, Motion.MOVE, cx + x * scale, cy + y * scale, replaceable=True)

    def aim_neutral(self):
        if self.get_config_value("cast_on_stick_release") and self.stick is not None:
            self.stop_gesture()

    def cancel_at(self, x, y):
        # Games decide whether to cast or cancel from the final position of
        # the original skill finger. A second tap on the cancel area would
        # leave that finger aiming and release the skill on the next button up.
        self.touch(0, Motion.MOVE, x, y)
        self.stop_gesture()

    def on_key_released(self, key_combination=None, event=None):
        if self.stick and self.stick.binding == key_combination:
            self.stop_gesture()
            return True
        return False

    def stop_gesture(self):
        super().stop_gesture()
        if self.stick is not None:
            self.stick.release(self)
            self.stick = None

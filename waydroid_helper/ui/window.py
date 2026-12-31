# pyright: reportOptionalCall=false
# pyright: reportUnknownParameterType=false
# pyright: reportMissingParameterType=false
# pyright: reportUnknownArgumentType=false

from gettext import gettext as _

from gi.repository import Adw, Gio, Gtk

from waydroid_helper.compat_widget import (
    Dialog, NavigationPage, NavigationView, StackToolbar, ToolbarView,
)
from waydroid_helper.util.host import APP_ID
from waydroid_helper.util import template

from .general_page import GeneralPage


@template(resource_path="/com/jaoushingan/WaydroidHelper/ui/window.ui")
class WaydroidHelperWindow(Adw.ApplicationWindow):
    __gtype_name__: str = "WaydroidHelperWindow"
    navigation_view: NavigationView = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.settings = Gio.Settings(schema_id=APP_ID)
        for key, prop in (
            ("width", "default-width"),
            ("height", "default-height"),
            ("is-maximized", "maximized"),
            ("is-fullscreen", "fullscreened"),
        ):
            self.settings.bind(key, self, prop, Gio.SettingsBindFlags.DEFAULT)

        toolbar = StackToolbar("Waydroid Helper")
        menu_button_model = Gio.Menu()
        menu_button_model.append(
            label=_("_Preferences"),
            detailed_action="app.preferences",
        )
        menu_button_model.append(
            label=_("_About waydroid-helper"),
            detailed_action="app.about",
        )
        menu_button = Gtk.MenuButton.new()
        menu_button.set_icon_name(icon_name="open-menu-symbolic")
        menu_button.set_menu_model(menu_model=menu_button_model)
        toolbar.header.pack_end(menu_button)
        self.navigation_view.push(NavigationPage.new(toolbar, "Waydroid Helper"))

        self.general_page = GeneralPage()
        self.general_page.set_navigation_view(self.navigation_view)
        toolbar.add_page(self.general_page, "page01", _("Home"), "home-symbolic")

    def show_preferences(self) -> None:
        toolbar = ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        toolbar.set_content(page)
        group = Adw.PreferencesGroup(title=_("Key Mapper"))
        page.add(group)

        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.settings.bind(
            "show-legacy-key-mapping-window", switch, "active", Gio.SettingsBindFlags.DEFAULT
        )
        row = Adw.ActionRow(
            title=_("Show legacy key mapping window in instance details"),
            activatable_widget=switch,
        )
        row.add_suffix(switch)
        group.add(row)

        aim_group = Adw.PreferencesGroup(title=_("Gamepad skill aiming"))
        page.add(aim_group)

        def add_aim_setting(title, subtitle, key, minimum, maximum, step, digits):
            setting_row = Adw.ActionRow(title=title, subtitle=subtitle)
            scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL, minimum, maximum, step
            )
            scale.set_digits(digits)
            scale.set_draw_value(True)
            scale.set_size_request(190, -1)
            scale.set_hexpand(True)
            self.settings.bind(
                key, scale, "value", Gio.SettingsBindFlags.DEFAULT
            )
            setting_row.add_suffix(scale)
            aim_group.add(setting_row)

        add_aim_setting(
            _("Stick dead zone"),
            _("Ignore stick drift near the centre; the last aim point stays fixed inside this zone."),
            "gamepad-skill-aim-deadzone", 0, 30, 1, 0,
        )
        add_aim_setting(
            _("Response curve"),
            _("Higher values give finer control near the centre. 1.0 is linear."),
            "gamepad-skill-aim-exponent", 1, 2, 0.1, 1,
        )

        mouse_group = Adw.PreferencesGroup(title=_("Mouse input"))
        page.add(mouse_group)
        scroll_row = Adw.ActionRow(
            title=_("Scroll sensitivity"),
            subtitle=_("1× keeps the current strength; higher values amplify mouse wheel and touchpad scroll sent to Android."),
        )
        scroll_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 1, 16, 1
        )
        scroll_scale.set_digits(0)
        scroll_scale.set_draw_value(True)
        scroll_scale.set_size_request(190, -1)
        scroll_scale.set_hexpand(True)
        self.settings.bind(
            "mouse-scroll-sensitivity", scroll_scale, "value", Gio.SettingsBindFlags.DEFAULT
        )
        scroll_row.add_suffix(scroll_scale)
        mouse_group.add(scroll_row)

        Dialog(
            title=_("Preferences"), parent=self, content_widget=toolbar,
            content_width=520, content_height=390,
        ).present()

    def open_extension(self, extension_id):
        stack = self.navigation_view.get_navigation_stack()
        if stack[-1].get_tag() == f"ext-detail-{extension_id}":
            return
        detail = self.general_page.open_instance_details()
        while self.navigation_view.get_navigation_stack()[-1] != detail:
            self.navigation_view.pop()
        detail.open_extension(extension_id)

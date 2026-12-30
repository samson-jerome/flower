import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QDialog, QPushButton
from pygments.styles import get_style_by_name
from pygments.token import Token
from flower.app.prefs import theme as theme_mod
from flower.app.prefs import interpreters as interpreters_mod
from flower.app.prefs import highlight_styles as highlight_styles_mod
from flower.app.prefs import indent as indent_mod
from flower.app.prefs import terminal as terminal_mod
from flower.app.prefs import editor as editor_mod
from flower.app.prefs import remote as remote_mod
from flower.i18n import t
from flower.app.prefs.theme import Theme, load_theme, save_theme
from flower.app.prefs.interpreters import load_interpreters, save_interpreter
from flower.app.prefs.highlight_styles import DARK_STYLES, LIGHT_STYLES, load_style, save_style
from flower.app.prefs.indent import (
    MAX_INDENT_WIDTH, MIN_INDENT_WIDTH, load_indent_width, save_indent_width,
)
from flower.app.prefs import language as language_mod
from flower.app.prefs.language import load_language, save_language
from flower.engine.execution.bash_generator import DEFAULT_INTERPRETERS
from flower.app.preferences_dialog import PreferencesDialog


@pytest.fixture(scope="module")
def pristine_style_and_palette(qapp):
    return qapp.style().objectName(), QPalette(qapp.palette())


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    ini_path = str(tmp_path / "settings.ini")
    settings_factory = lambda: QSettings(ini_path, QSettings.Format.IniFormat)
    monkeypatch.setattr(theme_mod, "QSettings", settings_factory)
    monkeypatch.setattr(interpreters_mod, "QSettings", settings_factory)
    monkeypatch.setattr(highlight_styles_mod, "QSettings", settings_factory)
    monkeypatch.setattr(indent_mod, "QSettings", settings_factory)
    monkeypatch.setattr(terminal_mod, "QSettings", settings_factory)
    monkeypatch.setattr(editor_mod, "QSettings", settings_factory)
    monkeypatch.setattr(language_mod, "QSettings", settings_factory)
    monkeypatch.setattr(remote_mod, "QSettings", settings_factory)


@pytest.fixture(autouse=True)
def reset_theme_state(qapp, pristine_style_and_palette, monkeypatch):
    style_name, palette = pristine_style_and_palette
    monkeypatch.setattr(theme_mod, "_default_style_name", None)
    monkeypatch.setattr(theme_mod, "_default_palette", None)
    qapp.setStyle(style_name)
    qapp.setPalette(QPalette(palette))


def test_dialog_preselects_current_theme(qapp):
    save_theme(Theme.DARK)
    dialog = PreferencesDialog()
    assert dialog._radios[Theme.DARK].isChecked()
    assert not dialog._radios[Theme.LIGHT].isChecked()
    assert not dialog._radios[Theme.SYSTEM].isChecked()


def test_selecting_a_radio_saves_and_applies_theme(qapp):
    dialog = PreferencesDialog()
    dialog._radios[Theme.DARK].setChecked(True)
    assert load_theme() is Theme.DARK
    assert qapp.style().objectName().lower() == "fusion"
    assert qapp.palette().color(QPalette.ColorRole.Window).lightness() < 128


def test_close_button_accepts_dialog(qapp):
    dialog = PreferencesDialog()
    finished = []
    dialog.finished.connect(finished.append)
    close_btn = dialog.findChild(QPushButton)
    close_btn.click()
    assert finished == [QDialog.DialogCode.Accepted]


def test_dialog_preselects_current_interpreters(qapp):
    save_interpreter("python", "/usr/bin/python3.11")
    dialog = PreferencesDialog()
    assert dialog._interp_edits["python"].text() == "/usr/bin/python3.11"
    assert dialog._interp_edits["sh"].text() == DEFAULT_INTERPRETERS["sh"]


def test_editing_interpreter_field_saves_on_editing_finished(qapp):
    dialog = PreferencesDialog()
    dialog._interp_edits["javascript"].setText("nodejs")
    dialog._interp_edits["javascript"].editingFinished.emit()
    assert load_interpreters()["javascript"] == "nodejs"


def test_terminal_field_saves_on_editing_finished(qapp, monkeypatch):
    saved = []
    monkeypatch.setattr(
        "flower.app.preferences_dialog.save_terminal", lambda cmd: saved.append(cmd)
    )
    dialog = PreferencesDialog()

    dialog._terminal_edit.setText("kitty")
    dialog._terminal_edit.editingFinished.emit()

    assert saved == ["kitty"]


def test_editor_field_saves_on_editing_finished(qapp, monkeypatch):
    saved = []
    monkeypatch.setattr(
        "flower.app.preferences_dialog.save_editor", lambda cmd: saved.append(cmd)
    )
    dialog = PreferencesDialog()

    dialog._editor_edit.setText("subl")
    dialog._editor_edit.editingFinished.emit()

    assert saved == ["subl"]


def _keyword_color(preview):
    fmt = preview._highlighter._format_for(Token.Keyword)
    return fmt.foreground().color().name()


def _style_keyword_color(name):
    return "#" + get_style_by_name(name).style_for_token(Token.Keyword)["color"]


def test_each_combo_offers_the_styles_of_its_background(qapp):
    dialog = PreferencesDialog()
    light = [dialog._light_combo.itemText(i) for i in range(dialog._light_combo.count())]
    dark  = [dialog._dark_combo.itemText(i)  for i in range(dialog._dark_combo.count())]
    assert light == LIGHT_STYLES
    assert dark  == DARK_STYLES


def test_combos_preselect_the_saved_styles(qapp):
    save_style(dark=False, name="tango")
    save_style(dark=True,  name="dracula")
    dialog = PreferencesDialog()
    assert dialog._light_combo.currentText() == "tango"
    assert dialog._dark_combo.currentText()  == "dracula"


def test_choosing_a_style_saves_it(qapp):
    dialog = PreferencesDialog()
    dialog._dark_combo.setCurrentText("monokai")
    assert load_style(dark=True) == "monokai"
    assert load_style(dark=False) == "default"


def test_preview_renders_the_style_selected_in_its_own_combo(qapp):
    dialog = PreferencesDialog()
    dialog._dark_combo.setCurrentText("monokai")
    assert _keyword_color(dialog._dark_preview) == _style_keyword_color("monokai")
    # The light preview keeps showing its own selection, not the dark one.
    assert _keyword_color(dialog._light_preview) == _style_keyword_color("default")


def test_preview_paints_the_background_of_the_style(qapp):
    # Unlike the editing fields, the preview must show the style's own
    # background -- a dark style previewed on a light dialog would otherwise
    # render dark text on a light field, which is not what the user gets.
    dialog = PreferencesDialog()
    dialog._dark_combo.setCurrentText("monokai")
    base = dialog._dark_preview.palette().color(QPalette.ColorRole.Base)
    assert base.name() == get_style_by_name("monokai").background_color


def test_preview_text_stays_readable_when_the_style_declares_no_base_color(qapp):
    # `dracula` has a dark background but leaves the root token undecorated;
    # taken literally, undecorated text would come out black on near-black.
    dialog = PreferencesDialog()
    dialog._dark_combo.setCurrentText("dracula")
    preview = dialog._dark_preview
    assert preview.palette().color(QPalette.ColorRole.Text).lightness() > 128


def test_preview_is_read_only(qapp):
    dialog = PreferencesDialog()
    assert dialog._light_preview.isReadOnly()
    assert dialog._dark_preview.isReadOnly()


def test_dialog_preselects_the_saved_indent_width(qapp):
    save_indent_width(2)
    dialog = PreferencesDialog()
    assert dialog._indent_spin.value() == 2


def test_changing_the_indent_width_saves_it(qapp):
    dialog = PreferencesDialog()
    dialog._indent_spin.setValue(8)
    assert load_indent_width() == 8


def test_the_indent_spinbox_cannot_leave_the_supported_range(qapp):
    dialog = PreferencesDialog()
    assert dialog._indent_spin.minimum() == MIN_INDENT_WIDTH
    assert dialog._indent_spin.maximum() == MAX_INDENT_WIDTH


def test_language_combo_offers_every_shipped_language(qapp):
    dialog = PreferencesDialog()
    codes = [dialog._language_combo.itemData(i)
             for i in range(dialog._language_combo.count())]
    assert codes == ["fr", "en"]


def test_language_combo_labels_each_language_in_its_own_tongue(qapp):
    dialog = PreferencesDialog()
    labels = [dialog._language_combo.itemText(i)
              for i in range(dialog._language_combo.count())]
    assert labels == ["Français", "English"]


def test_language_combo_preselects_the_saved_language(qapp):
    save_language("en")
    dialog = PreferencesDialog()
    assert dialog._language_combo.currentData() == "en"


def test_choosing_a_language_saves_it(qapp):
    save_language("fr")
    dialog = PreferencesDialog()
    dialog._language_combo.setCurrentIndex(dialog._language_combo.findData("en"))
    assert load_language() == "en"


def test_the_restart_notice_appears_only_once_a_language_is_chosen(qapp):
    save_language("fr")
    dialog = PreferencesDialog()
    assert not dialog._language_notice.isVisibleTo(dialog)
    dialog._language_combo.setCurrentIndex(dialog._language_combo.findData("en"))
    assert dialog._language_notice.isVisibleTo(dialog)


def test_dialog_preselects_the_remote_preferences(qapp):
    remote_mod.save_ssh_options("-o Port=2222")
    remote_mod.save_remote_cleanup(True)
    dialog = PreferencesDialog()
    assert dialog._ssh_options_edit.text() == "-o Port=2222"
    assert dialog._cleanup_check.isChecked() is True


def test_ssh_options_field_saves_on_editing_finished(qapp, monkeypatch):
    saved = []
    monkeypatch.setattr(
        "flower.app.preferences_dialog.save_ssh_options", lambda text: saved.append(text)
    )
    dialog = PreferencesDialog()
    dialog._ssh_options_edit.setText("-o BatchMode=yes")
    dialog._ssh_options_edit.editingFinished.emit()
    assert saved == ["-o BatchMode=yes"]


def test_cleanup_checkbox_saves_when_toggled(qapp, monkeypatch):
    saved = []
    monkeypatch.setattr(
        "flower.app.preferences_dialog.save_remote_cleanup", lambda value: saved.append(value)
    )
    dialog = PreferencesDialog()
    dialog._cleanup_check.setChecked(True)
    assert saved == [True]


def test_remote_group_is_translated(qapp):
    dialog = PreferencesDialog()
    assert dialog._ssh_options_edit.toolTip() == t("dialog.prefs.ssh_options.tooltip")
    assert dialog._cleanup_check.text() == t("dialog.prefs.remote_cleanup")

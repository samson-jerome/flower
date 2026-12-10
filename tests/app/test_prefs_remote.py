import pytest
from PySide6.QtCore import QSettings
from flower.engine.execution.bash_generator import RemoteSettings
from flower.app.prefs import remote


@pytest.fixture(autouse=True)
def clean_settings(qapp, tmp_path):
    QSettings.setPath(
        QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path)
    )
    QSettings().clear()
    yield
    QSettings().clear()


def test_defaults_keep_the_script_and_add_no_option():
    assert remote.load_remote_settings() == RemoteSettings()


def test_save_then_load_ssh_options():
    remote.save_ssh_options("-o BatchMode=yes")
    assert remote.load_remote_settings().ssh_options == "-o BatchMode=yes"


def test_save_then_load_cleanup():
    remote.save_remote_cleanup(True)
    assert remote.load_remote_settings().cleanup is True
    remote.save_remote_cleanup(False)
    assert remote.load_remote_settings().cleanup is False

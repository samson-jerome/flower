from __future__ import annotations
from PySide6.QtCore import QSettings
from flower.engine.execution.bash_generator import RemoteSettings

_SSH_OPTIONS_KEY = "remote/ssh_options"
_CLEANUP_KEY     = "remote/cleanup"


def load_remote_settings() -> RemoteSettings:
    """The remote preferences, baked into every generated script. The
    cleanup flag is read with type=bool: the ini backend stores it as the
    string "true"/"false"."""
    settings = QSettings()
    return RemoteSettings(
        ssh_options=str(settings.value(_SSH_OPTIONS_KEY, "") or ""),
        cleanup=settings.value(_CLEANUP_KEY, False, type=bool),
    )


def save_ssh_options(options: str) -> None:
    QSettings().setValue(_SSH_OPTIONS_KEY, options)


def save_remote_cleanup(value: bool) -> None:
    QSettings().setValue(_CLEANUP_KEY, value)

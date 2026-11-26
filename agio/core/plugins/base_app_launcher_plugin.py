from __future__ import annotations

from functools import cached_property
from pathlib import Path

from agio.apps.exceptions import ApplicationError
from agio.core.plugins.base_plugin import APlugin
from agio.tools.launching import LaunchContext
from agio.tools.local_dirs import IS_WINDOWS
from agio.tools.text_helpers import unslugify


class ApplicationPlugin(APlugin):
    __is_base_plugin__ = True

    plugin_type = 'application'
    required_attrs = {'app_name', 'app_mode', 'app_groups'}

    app_name: str = None
    app_label: str = None
    app_mode: str = None
    app_groups: set[str] = None
    _plugin_type_groups: set[str] = None
    app_icon: str = None
    app_executable_file: str = None
    version_required: bool = False
    local_settings_required = False
    python_env_required = False
    task_id_required = False
    hidden = False
    console_required = False

    def __str__(self):
        return f"{self.app_name}/{self.app_mode}"

    def __repr__(self):
        return f"<{self.__class__.__name__} {self}>"

    @property
    def name(self):
        return self.app_name

    @cached_property
    def label(self):
        return self.app_label or unslugify(self.app_name)

    @cached_property
    def groups(self):
        groups = set()
        if self._plugin_type_groups:
            groups.update(set(self._plugin_type_groups))
        if self.app_groups:
            groups.update(set(self.app_groups))
        return groups

    @property
    def icon(self):
        return self.app_icon

    def get_launch_args(self, settings_args: list = None) -> tuple|list|None:
        """
        Extend or modify args
        """
        return settings_args

    def get_launch_envs(self, envs: dict = None):
        """Create custom envs"""
        return {}

    def get_user_prefs_dir(self):
        pass

    def get_work_dir(self):
        pass

    def get_executable_path(self, install_dir: str|Path, version: str, **kwargs) -> str:
        """Will override get_executable_name() if not empty"""

    def get_executable_name(self, **kwargs) -> str:
        if not self.app_executable_file:
            raise ApplicationError('Executable file not provided')
        return self._add_executable_extension(self.app_executable_file)

    def _add_executable_extension(self, path: str) -> str:
        if IS_WINDOWS:
            return str(Path(path).with_suffix('.exe'))
        return Path(path).with_suffix('').as_posix()

    def get_executable_name_context(self, **kwargs) -> dict:
        return {}

    def on_before_startup(self, context: LaunchContext) -> None:
        pass

    def on_after_startup(self) -> None:
        # TODO call from app hub
        pass

    def on_after_shutdown(self) -> None:
        # TODO call from app hub
        pass


class DccApplicationPlugin(ApplicationPlugin):
    local_settings_required = True
    version_required = True
    task_id_required = True
    _plugin_type_groups = {'dcc'}
    required_attrs = {'app_name', 'app_groups', 'app_mode', 'app_executable_file'}


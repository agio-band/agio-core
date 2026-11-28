from __future__ import annotations

import os
from pathlib import Path

import click

from agio.apps.exceptions import ApplicationError, ApplicationNotFoundError
from agio.core.events import emit
from agio.core.plugins import base_app_launcher_plugin as bp
from agio.core.settings import get_local_settings
from agio.package_settings.local_settings import ApplicationSettings
from agio.tools import launching, env_names
from agio.tools.process_utils import start_process, split_command_line


class AApplicationLauncher:
    """Wrapper class for any app plugin"""
    default_python_version = None

    def __init__(
            self,
            app_plugin: bp.ApplicationPlugin,
            version: str|None = None,
            **kwargs
        ) -> None:
        if not version and app_plugin.version_required:
            raise ValueError(f'Version is required for application {app_plugin.app_name}')
        self._app_plugin = app_plugin
        self._version = version
        self._settings = self.get_settings()
        self.ctx = self.create_launch_context(**kwargs)

    @property
    def version_str(self):
        if self._version:
            return f'{self._version}'
        else:
            return ''

    @property
    def app_variant(self):
        parts = [self.name, self.version_str]
        if self.mode and self.mode != 'default':
            parts.append(self.mode)
        variant = '/'.join(parts).strip('/')
        return variant

    @property
    def console_required(self):
        return self.plugin.console_required

    @property
    def hidden(self):
        return self.plugin.hidden

    def __str__(self):
        return f'{self.label} {self.version_str} [{self._app_plugin.app_mode}]'

    def __repr__(self):
        return f"<ApplicationLauncher({self.name!r} {self.version_str!r}, [{self._app_plugin.app_mode!r}])"

    @property
    def plugin(self):
        return self._app_plugin

    def switch_mode(self, mode: str) -> 'AApplicationLauncher':
        """Get launcher with same app but other mode"""
        from agio.apps import app_hub

        return app_hub.get_app(self._app_plugin.app_name, self.version, mode=mode)

    def get_settings(self) -> ApplicationSettings|None:
        local_settings = get_local_settings()
        apps_config: list[ApplicationSettings] = local_settings.get('agio_core.applications', [])
        for app_config in apps_config:
            if app_config.name == self.name:
                if app_config.version == self.version:
                    return app_config
        if self._app_plugin.local_settings_required:
            raise ApplicationError(f'Application settings not found: {self}')
        return ApplicationSettings(name=self.name)

    def create_launch_context(self, **kwargs) -> launching.LaunchContext:
        executable = self.get_executable()
        if not executable:
            raise ApplicationError(f'{self.name} must define a executable')
        if not Path(executable).is_file():
            raise ApplicationError(f'Executable "{executable}" for app "{self.name}" is not a file or not exists')
        ctx = launching.LaunchContext(
            executable,
            args=self.get_default_launch_args(),
            env=self.get_default_launch_envs(),
        )
        return ctx

    def get_install_dir(self, **kwargs):
        path = Path(self._settings.install_dir)
        if not path.is_dir():
            raise ApplicationError(f'{self.name} v{self.version} install dir not exists: {path}')
        return path

    def executable_name_context(self, **kwargs):
        context = {
            'version': self.version,
            # add custom variables,
            **kwargs
        }
        context.update(**self._app_plugin.get_executable_name_context(**context))
        return context

    def get_executable(self, **kwargs) -> str:
        install_dir = self.get_install_dir(**kwargs)
        forced_path = self._app_plugin.get_executable_path(install_dir=install_dir, version=self.version, **kwargs)
        if forced_path:
            return forced_path
        # join path and name
        context = self.executable_name_context(**kwargs)
        exec_name = self._app_plugin.get_executable_name(**kwargs)
        path = Path(
            install_dir,
            exec_name
            ).as_posix()
        return path.format(**context)

    def get_venv_py_executable(self, **kwargs):
        kwargs['_for_venv'] = True  # if dcc have different py interpreter for external commands
        return self.get_executable(**kwargs)

    def get_default_workdir(self, **kwargs) -> str:
        """
        Modify workdir for current mode
        """
        path = (self._settings.workdir
                or self._app_plugin.get_work_dir()
                or self.get_install_dir(**kwargs)
                )
        # render variables
        return path

    @property
    def label(self):
        return self._app_plugin.get_label()

    @property
    def name(self):
        return self._app_plugin.app_name

    @property
    def version(self):
        return self._version

    @property
    def groups(self):
        return self._app_plugin.app_groups

    @property
    def mode(self):
        return self._app_plugin.app_mode

    @property
    def icon(self):
        return self._app_plugin.icon

    @property
    def python_env_required(self):
        return self._app_plugin.python_env_required

    def get_python_version(self) -> str|None:
        from agio.apps import app_hub

        # from config
        version = self._settings.python_version
        if version:
            return version
        try:
            py_app = app_hub.get_app(self.name, self.version, mode='python')
            cmd = [py_app.get_executable(), '-V']
            version_str = start_process(cmd, get_output=True, new_console=False)
            if not version_str:
                raise ValueError(f'Can not get python version: {cmd}')
            version = version_str.split()[-1]
            return version
        except ApplicationNotFoundError:
            return self.default_python_version

    def get_default_launch_envs(self):
        config_envs = self._settings.extra_envs or {}
        plugin_envs = self._app_plugin.get_launch_envs()
        if not isinstance(self.groups, (list, tuple, set)):
            groups = {self.groups}
        else:
            groups = self.groups
        app_envs = dict(
            **config_envs,
            **plugin_envs,
            **{
                env_names.APP_NAME: self.name,
                env_names.APP_GROUPS: ','.join(groups),
                env_names.APP_VERSION: self.version or '',
                env_names.APP_MODE: self.mode,
                env_names.APP_EXECUTABLE:self.get_executable(),
            }
        )
        return app_envs

    def get_default_launch_args(self):
        default_args = self._settings.extra_args
        if isinstance(default_args, str):
            default_args = split_command_line(default_args)
        return self._app_plugin.get_launch_args(default_args)

    def verbose_launching(self):
        return bool(os.getenv(env_names.VERBOSE_APP_STARTUP))

    def start(self, cmd_args: list[str] = None, cmd_envs: dict = None, echo_paths: bool = True, **kwargs):
        """
        PID equal None is app is started as detached
        """
        if cmd_args:
            self.ctx.add_args(*cmd_args)
        if cmd_envs:
            self.ctx.append_envs(**cmd_envs)

        ### DEBUG INFO ###########################################################
        if self.verbose_launching():
            click.secho(f'\n=== Start App: {self.name} {self.version_str} [{self.mode}] ===', fg='yellow')
            print('Name:', end=' ')
            click.secho(str(self), fg='green')
            print('CMD:', end=' ')
            click.secho(' '.join(self.ctx.command), fg='green')
            envs = self.get_default_launch_envs()
            if cmd_envs:
                envs.update(**cmd_envs)
            if envs:
                click.secho('=== Envs: ===')
                for k, v in sorted(envs.items()):
                    print(f"{k}={v}")
            if echo_paths:
                paths = self.ctx.envs.get('PATH')
                if paths:
                    click.secho('=== PATH: ===', fg='yellow')
                    for p in paths.split(os.pathsep):
                        print(p)
                pypaths = self.ctx.envs.get('PYTHONPATH')
                if pypaths:
                    click.secho('=== PYTHONPATH: ===', fg='yellow')
                    for p in pypaths.split(os.pathsep):
                        print(p)
            click.secho('=========================================\n', fg='yellow')
        ##########################################################################

        emit('agio_core.application.before_start', payload={'app': self})
        self._app_plugin.on_before_startup(self.ctx)
        kwargs.setdefault('new_console', False)
        kwargs.setdefault('detached', False)
        # replace the caller process only when no other start mode is explicitly set
        kwargs.setdefault('replace', not kwargs['detached'] and not kwargs['new_console'])
        start_process(self.ctx.command, env=self.ctx.envs, **kwargs)


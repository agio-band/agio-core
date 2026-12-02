from __future__ import annotations
import copy
import json
import logging
import os
import shutil
import sys
from typing import TYPE_CHECKING

from diskcache import Cache, Lock
from datetime import datetime
from functools import cached_property, cache
from pathlib import Path

from agio.core import api
from agio.core.entities import AWorkspaceRevision, AWorkspace, APackageRelease, APackage
from agio.core.events import emit
from agio.core.exceptions import (
    WorkspaceNotInstalled,
    WorkspaceNotExists,
    NotExistsError,
    WorkspaceInstallationLocked,
    PackageInstallationError, AException,
)
from agio.core.settings import collector
from agio.core.config import config
from agio.tools import pkg_manager, local_dirs, env_names
from agio.tools.packaging_tools import collect_packages_to_install
from agio.tools.venv_helpers import check_current_python_version
if TYPE_CHECKING:
    from agio.apps.launcher import AApplicationLauncher

logger = logging.getLogger(__name__)


class DefaultWorkspaceError(AException):
    pass


class WorkspaceManagerError(AException):
    detail = 'Workspace manager error'


class AWorkspaceManager:
    """Manage workspaces on local host"""
    _meta_file_name = '__agio_ws__.json'
    _local_layout_file_name = '__settings_layout__.json'
    workspaces_root = Path(config.WS.INSTALL_DIR).expanduser()
    default_python_version = '>=3.11,<3.12'
    __cache_locker = Cache(local_dirs.temp_dir('ws-locker').as_posix())

    def __init__(self,
                 revision: AWorkspaceRevision|str|dict = None,
                 app: AApplicationLauncher|None = None,
                 root: str|Path = None,
                 **kwargs):
        self._install_root = root
        self._revision = None
        if revision is not None:
            if isinstance(revision, (str, dict)):
                self._revision = AWorkspaceRevision(revision)
            elif isinstance(revision, AWorkspaceRevision):
                self._revision = revision
            else:
                raise TypeError('Invalid revision type')
        if not root and not revision:
            raise TypeError('Root directory or revision must be specified')
        self._kwargs = kwargs
        self._extra_launch_envs = {}
        self.app: AApplicationLauncher|None = None
        if self._revision:
            self.install_lock = Lock(self.__cache_locker, f'ws-locker-{self.revision_id}-{self.root_suffix}')
        else:
            self.install_lock = Lock(self.__cache_locker, f'ws-locker-default')
        if app:
            self.set_app(app)
        else:
            self.load_app()

    def __repr__(self):
        if self._revision:
            return f'<{self.__class__.__name__} revision={self._revision.id}>'
        else:
            return f'<{self.__class__.__name__} NO-REVISION>'

    @property
    def extra_launch_envs(self) -> dict:
        return self._kwargs.get('launch_envs', {})

    @property
    def root_suffix(self) -> str:
        return str(self._kwargs.get('root_suffix', '')) or os.getenv(env_names.WORKSPACE_SUFFIX) or ''

    def set_suffix(self, suffix: str|None):
        """Customize pyproject location folder name"""
        if suffix:
            self._kwargs['root_suffix'] = suffix
            self._extra_launch_envs[env_names.WORKSPACE_SUFFIX] = suffix
        else:
            self._kwargs.pop('root_suffix', None)
            self._extra_launch_envs.pop(env_names.WORKSPACE_SUFFIX, None)

    def set_app(self, app: str|AApplicationLauncher|None, version: str|None = None) -> None:
        from agio.apps import app_hub

        if isinstance(app, str):
            app_name, app_version, app_mode  = app_hub.parse_key(app, version, mode='python')
            app = app_hub.get_app(app_name, app_version, app_mode)
        if app:
            # if app.mode != 'python':
            #     raise WorkspaceManagerError(detail='Only "python" mode of application is supported')
            required_version = app.get_python_version()
            self._kwargs['python_version'] = required_version
            suffix = f"{app.name}-{app.version}-py{required_version}"
            self.set_suffix(suffix)
            self.app = app
        else:
            self._kwargs.pop('python_version', None)
            self.set_suffix(None)
            self.app = None

    def load_app(self):
        ...

    @property
    def key(self):
        """Full key: workspace id + revision id + app suffix"""
        if self._revision:
            return '/'.join([self.workspace_id, self.revision.id, self._kwargs.get('root_suffix', '')]).strip('/')
        else:
            return 'root'

    @property
    def short_key(self):
        """Short key: only workspace id + revision id"""
        if self._revision:
            return '/'.join([self.workspace_id, self.revision.id]).strip('/')
        else:
            return 'root'

    # creation

    @classmethod
    def from_workspace(cls, workspace: AWorkspace|dict|str, **kwargs) -> 'AWorkspaceManager|None':
        if isinstance(workspace, str):
            data = api.workspace.get_revision_by_workspace_id(workspace, client=kwargs.get('client'))
            revision = AWorkspaceRevision(data, **kwargs)
            return cls(revision, **kwargs)
        elif isinstance(workspace, dict):
            workspace = AWorkspace(workspace, **kwargs)
            current_revision = workspace.get_current_revision()
            return cls(current_revision, **kwargs)
        elif isinstance(workspace, AWorkspace):
            current_revision = workspace.get_current_revision()
            return cls(current_revision, **kwargs)
        return None

    @property
    def settings_id(self):
        return self._kwargs.get('settings_revision_id')

    @ property
    def local_layout_file(self) -> Path:
        return self.install_root / self._local_layout_file_name

    def dump_local_settings(self) -> Path|None:
        try:
            local_layout = collector.collect_local_settings_layout()
        except Exception:
            logger.exception(f'Failed to collect local settings')
            return None
        if local_layout:
            self.local_layout_file.parent.mkdir(parents=True, exist_ok=True)
            with self.local_layout_file.open('w') as f:
                json.dump(local_layout, f, indent=2)
            logger.info(f'Layout file dumped to {self.local_layout_file}')
            return self.local_layout_file
        return None

    # meta file

    @property
    def local_meta_file(self):
        return self.install_root / self._meta_file_name

    def _load_local_data(self):
        meta_file = self.local_meta_file
        if not meta_file.exists():
            raise WorkspaceNotInstalled('Workspace not installed locally')
        with meta_file.open() as f:
            return json.load(f)

    # define
    @classmethod
    def current(cls) -> 'AWorkspaceManager|None':
        from agio.apps import app
        current_app = None
        if app.name != app.default_name:
            current_app = app.get_current_app()
        if rev_id := os.getenv(env_names.REVISION_ID):
            return cls(rev_id, app=current_app)
        elif ws_id := os.getenv(env_names.WORKSPACE_ID):
            return cls.from_workspace(ws_id, app=current_app)
        return None

    @classmethod # TODO cache it
    def create_from_id(cls, entity_id: str) -> 'AWorkspaceManager':
        """
        Get WorkspaceManager from various of IDs
        - workspace id (+current revision id +current settings id)
        - revision id -> workspace id (+current settings id)
        - settings id -> revision id -> workspace id
        - project id -> revision id -> workspace id (+current settings id)
        """
        data = api.workspace.find_environment_by_id(entity_id)
        if not data:
            raise WorkspaceNotExists(detail='Workspace or revision not found')
        logger.debug('Workspace environment found from %s', data['entity'])
        manager = cls(
            revision=data['revision_id'],
            workspace_id=data['workspace_id'],
            settings_revision_id=data['settings_id']
        )
        if data['entity'] == 'project':
            manager.add_launch_envs({env_names.PROJECT_ID: entity_id})
        return manager

    @classmethod
    def is_current(cls, workspace_id: str) -> bool:
        return workspace_id.strip() in (
            os.getenv(env_names.REVISION_ID),
            os.getenv(env_names.WORKSPACE_ID),
            os.getenv(env_names.SETTINGS_REVISION_ID),
        )

    @classmethod
    def default(cls):
        return cls(root=local_dirs.default_env_install_dir())

    @classmethod
    def is_defined(cls):
        return bool(os.getenv(env_names.WORKSPACE_ID))# or bool(os.getenv(env_names.REVISION_ID))

    @classmethod
    def is_current_workspace(cls):
        return bool(os.getenv(env_names.WORKSPACE_ID))

    # props

    def get_workspace(self) -> AWorkspace:
        if not self._revision:
            raise DefaultWorkspaceError('No revision for default workspace')
        return AWorkspace(self.workspace_id)

    @property
    def workspace_id(self):
        if not self._revision:
            raise DefaultWorkspaceError('No ID for default workspace')
        return self.revision.workspace_id

    @property
    def revision(self):
        return self._revision

    @property
    def revision_id(self):
        if not self._revision:
            raise DefaultWorkspaceError('No ID for default workspace')
        return self._revision.id

    @property
    def launching_id(self):
        if self._revision:
            return self.revision_id
        return self.workspace_id

    @property
    def root(self):
        if self._install_root:
            return self._install_root
        return Path(config.WS.INSTALL_DIR, self.workspace_id).expanduser().resolve()

    @property
    def install_root(self):
        if self._install_root:
            return Path(self._install_root)
        return self.root.joinpath('-'.join([self.revision.id, self.root_suffix]).strip('-'))

    @property
    def bin_path(self):
        return self.install_root / '.venv/bin'

    def get_package_list(self):
        if not self._revision:
            # TODO get package list for default workspace
            raise DefaultWorkspaceError('No package list for default workspace')
        return self.revision.get_package_list()

    def get_py_version(self):
        custom = self._kwargs.get('python_version')
        if custom:
            logger.info('Py version from custom argument: %s', custom)
            return custom
        if self.revision:
            rev_version = self.revision.metadata.get('python_version', {}).get(sys.platform.lower())
            if rev_version:
                logger.info('Py version from revision metadata: %s', rev_version)
                return rev_version
        logger.info('Py version from default: %s', self.default_python_version)
        return self.default_python_version

    # install and manage

    @cached_property
    def venv_manager(self):
        return pkg_manager.get_package_manager(self.install_root, self.custom_py_executable)

    def install(self, clean: bool = False, no_cache: bool = False):
        from agio.tools.launching import exec_agio_command

        if self.install_lock.locked():
            raise WorkspaceInstallationLocked
        logger.debug(f'Installing workspace {self.install_root}')
        emit('core.workspace.before_install', {'workspace': self})
        # check package list
        if self.revision:
            package_list = list(self.get_package_list())
        else:
            package_list = []
        # create or recreate venv
        reinstall = clean or self.need_to_reinstall()
        if reinstall:
            logger.info('Reinstalling workspace...')
            if self.is_installed():
                self.remove()
            py_version_required = self.get_py_version()
            self.venv_manager.create_venv(py_version_required)
        # install packages
        if package_list:
            self.install_packages(*package_list, no_cache=no_cache)
        # save meta file
        if self.revision:
            with open(self.local_meta_file, 'w') as f:
                data = copy.deepcopy(self.revision.to_dict())
                data['workspace_suffix'] = self.root_suffix
                json.dump(data, f, indent=4)
            logger.debug(f'Meta file saved: {self.local_meta_file}')
            emit('core.workspace.installed',
                    {'revision': self.revision.id,
                     'packages': package_list,
                     'meta_filename': self.local_meta_file,
                     'workspace_manager': self
                     }
                 )
        else:
            emit('core.workspace.installed',
                 {'revision': None,
                  'packages': [],
                  'meta_filename': None,
                  'workspace_manager': self
                  }
                 )
        if self._revision:
            exec_agio_command(['revision', 'synclocal'], workspace=self.revision_id)
            emit(
                'core.workspace.synced',
                {'revision': self.revision.id if self.revision else None, 'workspace_manager': self}
            )
        logger.info(f'Workspace installation complete: {self.install_root}')

    def install_packages(self, *package_list: APackageRelease|str, **kwargs):
        package_list = collect_packages_to_install(package_list)
        install_args = [pkg.get_installation_command() for pkg in package_list]
        event = emit('core.workspace.packages_to_install', {'packages': install_args})
        install_args = event.payload['packages']
        print('='*100)
        print('Venv python version:', self.venv_manager.get_python_version())
        print('Install path:', self.install_root)
        print('--- Packages', '-'*87)
        for pkg in install_args:
            print(pkg)
        print('=' * 100)
        logger.info(f'Packages to install: {len(package_list)}')
        for p in package_list:
            logger.info(f'{p.get_package_name()} v{p.get_version()}')
        status_code = self.venv_manager.install_packages(*install_args, **kwargs)
        if status_code:
            raise PackageInstallationError(f'Failed to install packages. Status code:{status_code}')

        # on pacakge installed callbacks
        for pkg in self.iter_installed_packages():
            pkg.execute_package_callback('on_installed', self)
        emit('core.workspace.packages_installed', {
            'venv_path': self.venv_manager.path,
            'workspace_manager': self,
        })

    def uninstall_packages(self, *packages: APackage|APackageRelease|str):
        existing_packages = []
        for p in packages:
            if isinstance(p, APackage):
                existing_packages.append(p)
            elif isinstance(p, APackageRelease):
                existing_packages.append(p.get_package())
            elif isinstance(p, str):
                existing_packages.append(APackage.find(name=p))
            else:
                raise TypeError(f'Unsupported package type: {type(p)}')
        packages = existing_packages
        all_installed = {x.package_name: x for x in list(self.iter_installed_packages())}
        to_uninstall = [man for _, man in all_installed.items() if man.package in packages]
        logger.info(f'Before uninstall callbacks')
        for pkg in to_uninstall:
            pkg.execute_package_callback('before_uninstalling', self)
        install_args = [pkg.name for pkg in packages]
        status_code = self.venv_manager.uninstall_packages(*install_args)
        if status_code:
            raise PackageInstallationError(f'Failed to install packages. Status code:{status_code}')

    def is_installed(self):
        return self.local_meta_file.exists()

    def need_to_reinstall(self):
        if self.is_installed():
            required_py_version = self.get_py_version()
            if required_py_version:
                current_version = self.venv_manager.get_python_version(full=True)
                if not check_current_python_version(
                        required_py_version,
                        current_version):
                    return True
        # TODO: check module list hash
        else:
            return True

    @cache
    def get_site_packages_path(self):
        if not self.is_installed():
            raise WorkspaceNotInstalled('Workspace revision not installed locally')
        return self.venv_manager.site_packages

    def remove(self, fast=False) -> bool:
        emit('core.workspace.before_remove', {'revision': self, 'fast': fast})
        if self.is_installed():
            if not fast:
                self.uninstall_packages(*self.iter_installed_packages())
            self.venv_manager.delete_venv()
            shutil.rmtree(self.install_root)
            emit('core.workspace.removed', {'revision': self, 'fast': fast})
            return True
        return False

    def touch(self):
        """Update latest time usage"""
        if not self.is_installed():
            raise WorkspaceNotInstalled('Workspace revision not installed locally')
        timestamp_file = self.install_root / 'timestamp'
        if not timestamp_file.exists():
            self.install_root.mkdir(parents=True, exist_ok=True)
            timestamp_file.write_text(
                '--- Uses the access time of this file as the last access time of the workspace ---'
            )
        timestamp_file.touch(exist_ok=True)

    def get_latest_used_datetime(self):
        if not self.is_installed():
            raise WorkspaceNotInstalled('Workspace revision not installed locally')
        timestamp_file = self.install_root / 'timestamp'
        return datetime.fromtimestamp(timestamp_file.stat().st_atime)

    # packages

    def iter_installed_packages(self, *names):
        yield from self.venv_manager.iter_packages(*names)

    # modify and launch

    def set_py_executable(self, py_executable: str):
        if 'venv_manager' in self.__dict__:
            self.__dict__.pop('venv_manager')
        self._kwargs['py_executable'] = py_executable

    @property
    def custom_py_executable(self) -> str:
        if self.app:
            return self.app.get_venv_py_executable()
        return str(self._kwargs.get('py_executable', ''))

    def get_pyexecutable(self) -> str:
        # self.custom_py_executable
        self.install_or_update_if_needed()
        return self.venv_manager.python_executable

    def add_launch_envs(self, launch_envs: dict):
        self._extra_launch_envs.update(launch_envs)

    def get_env_hash(self):
        return hash(f'{self.workspace_id}:{self.revision_id}:{self.settings_id}')

    def get_launch_envs(self):
        env = {
            **self._extra_launch_envs,
            env_names.COMPANY_ID: self.get_workspace().company_id,
            env_names.WORKSPACE_ID: str(self.revision.workspace_id),
            env_names.REVISION_ID: str(self.revision.id),
            'VIRTUAL_ENV': self.install_root.as_posix(),
            'PATH': self.bin_path.as_posix()
        }
        if self.settings_id:
            env[env_names.SETTINGS_REVISION_ID] = str(self.settings_id)
        if self.app:
            env.update(self.app.get_default_launch_envs())
        emit('core.workspace.get_launch_envs', {'envs': env, 'revision': self._revision})
        return env

    def get_launch_executable(self):
        if self.app and self.app.mode == 'python':
            return self.app.get_executable()
        else:
            return self.get_pyexecutable()

    def get_launch_context(self):
        from agio.tools import launching

        ctx = launching.LaunchContext(
            self.get_launch_executable(),
            env=self.get_launch_envs()
        )
        ctx.prepend_env_path('PYTHONPATH', self.get_site_packages_path())
        # TODO check it
        if self.app and self.root_suffix:
            # the launch command is re-executed inside the app venv, which
            # contains only the workspace packages and none of the app
            # package plugins (agio_<app_name>): expose the base workspace
            # site-packages as well, so the app plugins stay discoverable
            # in the app interpreter
            base_manager = pkg_manager.get_package_manager(
                self.root.joinpath(self.revision.id)
            )
            base_site_packages = base_manager.site_packages
            if base_site_packages:
                ctx.prepend_env_path('PYTHONPATH', str(base_site_packages))

        return ctx

    def install_or_update_if_needed(self):
        # TODO
        if not self.is_installed():
            self.install()

import inspect
import os
import logging
import subprocess
from importlib.metadata import PackageNotFoundError
from pathlib import Path
import shlex

import yaml

from agio.core.entities import APackage, APackageRelease
from agio.core.workspaces import APackageManager
from agio.tools.process_utils import start_process
from agio.tools import packaging_tools as pt
from agio.tools import venv_helpers

try:
    import tomllib as toml
except ModuleNotFoundError:
    import tomli as toml

logger = logging.getLogger(__name__)


class PackageManagerBase:

    def __init__(self, package_root: str|Path, custom_python_executable: str|Path = None,
                 custom_py_version: str|Path = None) -> None:
        self.path = Path(package_root)
        self.path.mkdir(exist_ok=True, parents=True)
        self._custom_python_executable = None
        self._custom_py_version = custom_py_version
        if custom_python_executable:
            if pt.is_version_string(custom_python_executable):
                custom_python_executable = pt.version_to_interpreter_path(self.get_executable(), custom_python_executable)
            if not Path(custom_python_executable).exists():
                raise FileNotFoundError(f"File {custom_python_executable} does not exist")
            self._custom_python_executable = custom_python_executable

    @property
    def python_executable(self):
        return Path(
            self.bin_dir_path,
            'python' +
            ('.exe' if os.name == 'nt' else '')
        ).as_posix()

    @property
    def bin_dir_path(self):
        if not self.venv_exists():
            raise FileNotFoundError(f'venv is not installed yet: {self.path}')
        bit_dir = 'Scripts' if os.name == 'nt' else 'bin'
        return Path(
            self.path,
            f'.venv/{bit_dir}'
        ).as_posix()

    @property
    def site_packages(self):
        if not self.venv_exists():
            raise FileNotFoundError(f'venv is not installed yet: {self.path}')
        resp = self.run(['run', 'python', '-c', "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                        start_process_kwargs=dict(get_output=True))
        if not resp:
            raise ValueError('Get site packages failed, empty response')
        return resp.strip()

    @property
    def pyproject_file_path(self):
        return Path(self.path, 'pyproject.toml')

    def get_pyproject_file_data(self):
        if not self.pyproject_file_path.exists():
            return {}
        with open(self.pyproject_file_path, 'r') as f:
            return toml.load(f)

    def get_python_version(self, full=False):
        if not self.venv_exists():
            return None
        cmd = [self.python_executable, '--version']
        result = subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True)
        version = result.split(' ')[-1]
        if full:
            return version
        return '.'.join(version.split('.')[:2])

    def install_package_by_name(self, package_name: str, version: str = None, **kwargs):
        package = APackage.find(package_name)
        if not package:
            raise NameError(f"Package '{package_name}' not found")
        release: APackageRelease = package.get_release(version=version) if version else package.latest_release()
        if not release:
            raise PackageNotFoundError(f'Package "{package_name}" has not releases')
        cmd = release.get_installation_command()
        return self.install_packages(cmd, **kwargs)

    def install_packages(self, *packages, **kwargs):
        raise NotImplementedError

    def uninstall_packages(self, *package_names):
        raise NotImplementedError

    def list_installed_packages(self):
        raise NotImplementedError

    def update_package(self, package_name):
        raise NotImplementedError

    def get_package_info(self, package_name):
        raise NotImplementedError

    def get_package_version(self, package_name):
        raise NotImplementedError

    def iter_packages(self, *names):
        site_packages_path = venv_helpers.get_site_packages_path(self.python_executable)
        if not site_packages_path:
            return
        site_packages_path = Path(site_packages_path)
        for meta_file in site_packages_path.glob(f'*/{APackageManager.metadata_filename}'):
            if names:
                with open(meta_file) as f:
                    data = yaml.safe_load(f)
                    if data['name'] not in names:
                        continue
            yield APackageManager(meta_file.parent.as_posix())

    def create_venv(self, **kwargs):
        raise NotImplementedError

    def venv_exists(self):
        raise NotImplementedError

    def delete_venv(self):
        raise NotImplementedError

    def get_executable(self):
        raise NotImplementedError

    def get_installed_python_versions(self):
        raise NotImplementedError

    def run_envs(self) -> dict|None:
        return

    def run(self, cmd, workdir=None, start_process_kwargs: dict = None, **kwargs):
        if not self.venv_exists():
            caller_name = inspect.stack()[1].function
            if caller_name != 'create_venv':
                self.create_venv(**kwargs)
        if isinstance(cmd, str):
            cmd = shlex.split(cmd)
        cmd = list(map(str, [self.get_executable(), *cmd]))
        workdir = workdir or str(self.path)
        logger.debug(f'Running command: {" ".join(cmd)}')
        kwargs.setdefault('get_output', True)
        envs = self.run_envs() or {}
        envs.update(kwargs.pop('envs', {}))
        start_process_kwargs = start_process_kwargs or {}
        return start_process(cmd, workdir=workdir, clear_env=['VIRTUAL_ENV'], env=envs, **start_process_kwargs)

    @classmethod
    def get_package_manager_installation_path(cls):
        return Path('~/.agio/pkg-mng').expanduser().as_posix()  # TODO from config

    @classmethod
    def install_executable(cls):
        pass

    def build_package(self):
        """Use package repository root instead venv root"""
        raise NotImplementedError
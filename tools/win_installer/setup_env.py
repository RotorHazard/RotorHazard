'''Prepares an installed RotorHazard server to run; started by the Windows or Linux installer with the
bundled Python.

Creates or updates the '.venv' virtual environment with the libraries in 'runtime/packages', without using the
internet, and saves the data-directory location for the server. Libraries added by plugins are kept; if '.venv'
has to be made again for a new Python version they are downloaded again.

If '--min-python' is given then the Python (or virtual environment) that an existing setup runs with is looked
for, and if it works and is new enough then the libraries are updated there and the server keeps using it. Its
location is saved in 'existing_python.txt'. If its libraries cannot be updated then '.venv' is used instead.

Usage: python setup_env.py --program-dir DIR --data-dir DIR [--keep-venv] [--min-python X.Y] [--manual-setup]
                           [--service-python EXE]
       python setup_env.py --program-dir DIR --data-dir DIR --replace-python

Exit codes: 0 if successful, 1 if failed, 3 if the kept bundled Python needs to be replaced with the newer one,
4 if the server is running with the existing Python
'''

import argparse
import datetime
import glob
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys

LOG_FILE_NAME = 'setup_env.log'
SAVED_LIST_NAME = 'plugin_packages.txt'     # libraries to be put back into a new '.venv'
EXISTING_PYTHON_NAME = 'existing_python.txt'  # path, base path and version of a Python from an earlier setup
CREATE_NO_WINDOW = 0x08000000 if os.name == 'nt' else 0
EXIT_REPLACE_PYTHON, EXIT_SERVER_RUNNING = 3, 4
EXISTING_PYTHON_ENCODING = 'utf-8-sig' if os.name == 'nt' else 'utf-8'  # as needed by what reads it
LOG_LINES_CHECKED = 100                     # the server logs its Python path near the start
SERVER_LIBRARIES = ('flask', 'flask_socketio', 'gevent', 'sqlalchemy')

# shows details of the Python that runs it
PROBE_CODE = '''import importlib.util as u, json, sys
print(json.dumps({'version': sys.version_info[:3], 'exe': sys.executable, 'base': getattr(sys, '_base_executable', None) or sys.executable,
'pip': bool(u.find_spec('pip')), 'libs': all(u.find_spec(name) for name in sys.argv[1:])}))'''


class SetupError(Exception):
    pass


class ServerRunningError(Exception):
    pass


class ReplacePythonError(Exception):
    pass


class EnvSetup:
    def __init__(self, program_dir, data_dir, keep_venv=False, min_python=None, has_manual_setup=False, service_python=None):
        self.program_dir = os.path.abspath(program_dir)
        self.data_dir = os.path.abspath(data_dir)
        self.keep_venv = keep_venv
        self.min_python = min_python
        self.has_manual_setup = has_manual_setup
        self.service_python = service_python
        self.runtime_dir = os.path.join(self.program_dir, 'runtime')
        self.packages_dir = os.path.join(self.runtime_dir, 'packages')
        self.venv_dir = os.path.join(self.program_dir, '.venv')
        self.venv_python = self.venv_exe(self.venv_dir)
        self.saved_list_path = os.path.join(self.program_dir, SAVED_LIST_NAME)
        self.log_path = os.path.join(self.program_dir, LOG_FILE_NAME)
        self.existing_path = os.path.join(self.program_dir, EXISTING_PYTHON_NAME)

    def log(self, text):
        with open(self.log_path, 'a', encoding='utf-8') as f:
            f.write('{:%Y-%m-%d %H:%M:%S}  {}\n'.format(datetime.datetime.now(), text))
        if sys.stdout:
            print(text.encode('ascii', 'replace').decode(), flush=True)

    @staticmethod
    def command_env():
        env = {key: val for key, val in os.environ.items() if not key.upper().startswith(('PYTHON', 'PIP_'))}
        env.update(PIP_DISABLE_PIP_VERSION_CHECK='1', PYTHONIOENCODING='utf-8', PIP_NO_INPUT='1')
        return env

    def run(self, cmd):
        '''Runs a command with its output logged; returns whether it succeeded.'''
        self.log('Running: ' + ' '.join(cmd))
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=self.command_env(), check=False, creationflags=CREATE_NO_WINDOW)
        output = result.stdout.decode('utf-8', 'replace').strip()
        if output:
            self.log(output.replace('\r\n', '\n'))
        return result.returncode == 0

    def venv_settings(self):
        '''Settings in the configuration file of '.venv'; empty if there is none.'''
        settings = {}
        try:
            with open(os.path.join(self.venv_dir, 'pyvenv.cfg'), encoding='utf-8') as f:
                for line in f:
                    key, _sep, val = line.partition('=')
                    settings[key.strip().lower()] = val.strip()
        except (OSError, UnicodeDecodeError):
            return {}
        return settings

    def venv_usable(self):
        '''Whether '.venv' exists and was made with this Python version at this location.'''
        settings = self.venv_settings()
        version = settings.get('version', '').split('.')[:2]
        base_dir = os.path.dirname(os.path.abspath(sys.executable))
        return version == [str(sys.version_info[0]), str(sys.version_info[1])] \
            and os.path.normcase(settings.get('home', '')) == os.path.normcase(base_dir) \
            and self.run([self.venv_python, '-c', 'import pip'])

    @staticmethod
    def normalize(name):
        return re.sub(r'[-_.]+', '-', name).lower()

    def save_plugin_packages(self):
        '''Lists the libraries in '.venv' that are not bundled, adding to any list still waiting to be put back.'''
        bundled = {self.normalize(name.split('-')[0]) for name in os.listdir(self.packages_dir) if name.endswith('.whl')}
        found = {}
        if os.path.exists(self.saved_list_path):
            with open(self.saved_list_path, encoding='utf-8') as f:
                found = {self.normalize(line.split('==')[0]): line.strip() for line in f if line.strip()}
        lib_dirs = glob.glob(os.path.join(glob.escape(self.venv_dir), 'Lib' if os.name == 'nt' else 'lib/python*', 'site-packages'))
        for dist in importlib.metadata.distributions(path=lib_dirs):
            name = dist.metadata['Name']
            if name and self.normalize(name) not in bundled | {'pip', 'setuptools'}:
                found[self.normalize(name)] = '{}=={}'.format(name, dist.version)
        if found:
            with open(self.saved_list_path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(sorted(found.values())) + '\n')
            self.log('Libraries added by plugins: ' + ', '.join(sorted(found.values())))

    def rename_venv(self):
        '''Renames a '.venv' that was there before RotorHazard was installed.'''
        num = 1
        while os.path.exists('{}_old{}'.format(self.venv_dir, num)):
            num += 1
        new_name = '{}_old{}'.format(self.venv_dir, num)
        try:
            os.rename(self.venv_dir, new_name)
        except OSError as ex:
            raise SetupError('Unable to rename the existing virtual environment; is it in use? ({})'.format(ex)) from ex
        self.log('Existing virtual environment renamed to ' + new_name)

    def prepare_venv(self):
        if self.venv_usable():
            self.log('Using existing virtual environment')
            return
        if os.path.exists(self.venv_dir) and self.keep_venv:
            self.rename_venv()
        elif os.path.exists(self.venv_dir):
            self.log('Existing virtual environment is not usable with this version; making a new one')
            self.save_plugin_packages()
            try:
                shutil.rmtree(self.venv_dir)
            except OSError as ex:
                raise SetupError('Unable to remove the old virtual environment; is the server running? ({})'.format(ex)) from ex
        if not self.run([sys.executable, '-m', 'venv', self.venv_dir]):
            raise SetupError('Unable to create the virtual environment')

    def update_packages(self, python_exe):
        '''Installs or updates the libraries, downloading them if the bundled ones do not fit; returns whether it worked.'''
        cmd = [python_exe, '-m', 'pip', 'install', '--upgrade', '--find-links', self.packages_dir,
               '-r', os.path.join(self.packages_dir, 'requirements.txt')]
        if self.run(cmd + ['--no-index']):
            return True
        if not self.min_python:
            return False
        self.log('The bundled libraries cannot be used for all of the update; downloading what is needed')
        return self.run(cmd + ['--prefer-binary', '--retries', '1'])

    def install_packages(self):
        if not self.update_packages(self.venv_python):
            if self.min_python and self.bundled_version()[:2] != sys.version_info[:2]:
                raise ReplacePythonError('The kept Python {} cannot be used'.format(sys.version.split()[0]))
            raise SetupError('Unable to install the Python libraries')

    def bundled_version(self):
        '''Version of the Python that came with this installer.'''
        with open(os.path.join(self.runtime_dir, 'build_info.json'), encoding='utf-8') as f:
            return tuple(int(num) for num in json.load(f)['python'].split('.'))

    #
    # Python of an existing setup
    #

    def probe_python(self, python_exe):
        '''Details of a Python (see PROBE_CODE), or None if it does not run.'''
        if not os.path.isfile(python_exe):
            return None
        try:
            result = subprocess.run([python_exe, '-c', PROBE_CODE, *SERVER_LIBRARIES], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=self.command_env(),
                                    cwd=self.runtime_dir, check=False, timeout=60, creationflags=CREATE_NO_WINDOW)
            return json.loads(result.stdout.decode('utf-8'))
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def verify_python(self, python_exe, need_libs):
        '''Details of a Python if the server can keep using it, or None.'''
        store_dir = '\\windowsapps\\'
        info = self.probe_python(python_exe) if store_dir not in python_exe.lower() else None
        if store_dir in (info['base'] if info else python_exe).lower():
            problem = 'Python from the Microsoft Store does not work with the background task'
        elif not info:
            problem = 'not found or does not run'
        elif tuple(info['version'][:2]) < self.min_python:
            problem = 'version {}.{}.{} is too old'.format(*info['version'])
        elif not info['pip']:
            problem = "it does not have 'pip'"
        elif need_libs and not info['libs']:
            problem = 'it does not have the RotorHazard libraries'
        else:
            return info
        self.log('Not using Python at {}: {}'.format(python_exe, problem))
        return None

    def logged_setup(self):
        '''(server directory, Python path) from the latest server log; each is None if not found.

        If there is an existing setup in the program directory then only its logs are used.
        '''
        server_dir = os.path.join(self.program_dir, 'src', 'server')
        log_paths = glob.glob(os.path.join(glob.escape(self.data_dir), 'logs', 'rh_*.log')) + \
            glob.glob(os.path.join(glob.escape(server_dir), 'logs', 'rh_*.log')) + \
            glob.glob(os.path.join(glob.escape(self.data_dir), 'from_program_folder_*', 'logs', 'rh_*.log'))  # saved by Linux installer
        for path in sorted(log_paths, key=os.path.getmtime, reverse=True):
            found = {}
            with open(path, encoding='utf-8', errors='replace') as f:
                for _num, line in zip(range(LOG_LINES_CHECKED), f):
                    match = re.search(r'\[INFO\] \S+ (Python venv|Python path|Virtual Environment|Program path): (.+)', line)
                    if match and match.group(2).strip() != 'None':
                        found.setdefault(match.group(1), match.group(2).strip())
            log_dir = found.get('Program path')
            if not log_dir or (self.has_manual_setup and os.path.normcase(os.path.abspath(log_dir)) != os.path.normcase(server_dir)):
                continue
            self.log('Existing setup found in log file {}: {}'.format(path, log_dir))
            venv_dir = found.get('Python venv') or (None if 'Python path' in found else found.get('Virtual Environment'))
            return log_dir, self.venv_exe(venv_dir) if venv_dir else found.get('Python path')
        return None, None

    @staticmethod
    def venv_exe(venv_dir):
        return os.path.join(venv_dir, *(('Scripts', 'python.exe') if os.name == 'nt' else ('bin', 'python')))

    def read_existing_path(self):
        with open(self.existing_path, encoding=EXISTING_PYTHON_ENCODING) as f:
            return f.readline().strip()

    def find_existing_python(self):
        '''Details of the Python that an existing setup runs with, or None if there is none that can be used.'''
        if os.path.exists(self.existing_path):  # kept by an earlier run of the installer
            info = self.verify_python(self.read_existing_path(), False)
            if info:
                return info
        if not self.keep_venv:  # set up by the installer; its '.venv' may have been made again with another Python
            home_dir = self.venv_settings().get('home')
            if not home_dir or os.path.normcase(os.path.realpath(home_dir)).startswith(
                    os.path.normcase(os.path.realpath(self.runtime_dir)) + os.sep):
                return None
            return self.verify_python(self.venv_python, False)
        server_dir, python_exe = self.logged_setup()
        if server_dir and not self.has_manual_setup and \
                os.path.exists(os.path.join(server_dir, os.pardir, os.pardir, 'runtime', 'build_info.json')):
            return None  # belongs to an install in another directory
        for path in (python_exe, self.service_python):
            info = self.verify_python(path, False) if path else None
            if info:
                return info
        if not server_dir:
            if not self.has_manual_setup:
                return None
            server_dir = os.path.join(self.program_dir, 'src', 'server')
        # look in the usual places, which are the same as in 'rh_win_run.bat'
        places = [self.venv_exe(path) for path in (
            os.path.join(os.path.dirname(os.path.dirname(server_dir)), '.venv'), os.path.join(os.path.expanduser('~'), '.venv'),
            os.path.join(server_dir, 'venv'), os.path.join(server_dir, '.venv'))]
        for path in [path for path in places if os.path.isfile(path)] + [shutil.which('python' if os.name == 'nt' else 'python3') or '']:
            info = self.verify_python(path, True) if path else None
            if info:
                return info
        return None

    def check_server_stopped(self, info):
        '''Raises ServerRunningError if the server is running with the given Python, as files in use cannot be updated.

        Only needed on Windows; the Linux installer stops the server first.
        '''
        if os.name != 'nt':
            return
        import server_task  # pylint: disable=import-outside-toplevel
        pid = server_task.port_owners().get(server_task.read_port())
        path = server_task.process_info(pid)[0] if pid else None
        if server_task.is_same_file(path, info['base']) or server_task.is_same_file(path, info['exe']):
            raise ServerRunningError('The server is running (process ID {})'.format(pid))

    def use_existing_python(self):
        '''Updates the libraries of the existing setup's Python and has the server use it; returns whether it can be used.'''
        info = self.find_existing_python()
        if info:
            version = '.'.join(str(num) for num in info['version'])
            self.log('Using existing Python {} at {}'.format(version, info['exe']))
            with open(self.existing_path, 'w', encoding=EXISTING_PYTHON_ENCODING) as f:
                f.write('\n'.join((info['exe'], info['base'], version)) + '\n')
            self.check_server_stopped(info)
            if self.update_packages(info['exe']):
                return True
            self.log('The libraries of the existing Python could not be updated; using the bundled Python instead')
        if os.path.exists(self.existing_path):
            if os.path.normcase(self.read_existing_path()) == os.path.normcase(self.venv_python):
                self.keep_venv = True  # '.venv' was not made by the installer
            os.remove(self.existing_path)
        return False

    def replace_python(self):
        '''Copies the Python running this over the one kept from an earlier install.'''
        dest_dir = os.path.join(self.runtime_dir, 'python')
        self.log('Replacing the Python in ' + dest_dir)
        shutil.rmtree(dest_dir)
        shutil.copytree(sys.base_prefix, dest_dir, symlinks=True)

    def restore_plugin_packages(self):
        '''Downloads libraries that plugins had added; the list is kept for next time if this fails.'''
        if not os.path.exists(self.saved_list_path):
            return
        if self.run([self.venv_python, '-m', 'pip', 'install', '--find-links', self.packages_dir, '-r', self.saved_list_path]):
            os.remove(self.saved_list_path)
        else:
            self.log('Unable to put back libraries added by plugins; some plugins may not load. '
                     'They are listed in ' + self.saved_list_path)

    def save_data_dir(self):
        '''Creates the data directory and writes its location where the server looks for it.'''
        try:
            os.makedirs(self.data_dir, exist_ok=True)
        except OSError as ex:
            raise SetupError('Unable to create the data directory: {}'.format(ex)) from ex
        ini_path = os.path.join(self.program_dir, 'src', 'server', 'datapath.ini')
        try:
            with open(ini_path, 'w') as f:  # default encoding, as used by the server to read it
                f.write(self.data_dir + '\n')
        except UnicodeEncodeError as ex:
            raise SetupError('The data directory name has characters that cannot be used: ' + self.data_dir) from ex
        self.log('Data directory: ' + self.data_dir)

    def run_setup(self):
        self.log('Setting up in {} with Python {}'.format(self.program_dir, sys.version.split()[0]))
        try:
            self.save_data_dir()
            if not (self.min_python and self.use_existing_python()):
                self.prepare_venv()
                self.install_packages()
                self.restore_plugin_packages()
        except ReplacePythonError as ex:
            self.log(str(ex))
            return EXIT_REPLACE_PYTHON
        except ServerRunningError as ex:
            self.log(str(ex))
            return EXIT_SERVER_RUNNING
        except (SetupError, OSError) as ex:
            self.log('ERROR: {}'.format(ex))
            return 1
        self.log('Setup complete')
        return 0


def main():
    parser = argparse.ArgumentParser(description='Prepare an installed RotorHazard server to run.')
    parser.add_argument('--program-dir', required=True)
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--keep-venv', action='store_true', help='rename an unusable existing ".venv" instead of deleting it')
    parser.add_argument('--min-python', metavar='X.Y', help='keep using the Python of an existing setup if it has at least this version')
    parser.add_argument('--manual-setup', action='store_true', help='the program directory had a setup not made by the installer')
    parser.add_argument('--service-python', metavar='EXE', help='Python in the service file of an existing setup')
    parser.add_argument('--replace-python', action='store_true', help='only replace the installed bundled Python with the one running this')
    args = parser.parse_args()
    min_python = tuple(int(num) for num in args.min_python.split('.')) if args.min_python else None
    env_setup = EnvSetup(args.program_dir, args.data_dir, args.keep_venv, min_python, args.manual_setup, args.service_python)
    if args.replace_python:
        env_setup.replace_python()
        return 0
    return env_setup.run_setup()


if __name__ == '__main__':
    sys.exit(main())

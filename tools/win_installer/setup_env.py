'''Prepares an installed RotorHazard server to run; started by the Windows or Linux installer with the
bundled Python.

Creates or updates the '.venv' virtual environment with the libraries in 'runtime/packages', without using the
internet, and saves the data-directory location for the server. Libraries added by plugins are kept; if '.venv'
has to be made again for a new Python version they are downloaded again.

Usage: python setup_env.py --program-dir DIR --data-dir DIR
'''

import argparse
import datetime
import glob
import importlib.metadata
import os
import re
import shutil
import subprocess
import sys

LOG_FILE_NAME = 'setup_env.log'
SAVED_LIST_NAME = 'plugin_packages.txt'     # libraries to be put back into a new '.venv'
CREATE_NO_WINDOW = 0x08000000 if os.name == 'nt' else 0


class SetupError(Exception):
    pass


class EnvSetup:
    def __init__(self, program_dir, data_dir, keep_venv=False):
        self.program_dir = os.path.abspath(program_dir)
        self.data_dir = os.path.abspath(data_dir)
        self.keep_venv = keep_venv
        self.runtime_dir = os.path.join(self.program_dir, 'runtime')
        self.packages_dir = os.path.join(self.runtime_dir, 'packages')
        self.venv_dir = os.path.join(self.program_dir, '.venv')
        self.venv_python = os.path.join(self.venv_dir, *(('Scripts', 'python.exe') if os.name == 'nt' else ('bin', 'python')))
        self.saved_list_path = os.path.join(self.program_dir, SAVED_LIST_NAME)
        self.log_path = os.path.join(self.program_dir, LOG_FILE_NAME)

    def log(self, text):
        with open(self.log_path, 'a', encoding='utf-8') as f:
            f.write('{:%Y-%m-%d %H:%M:%S}  {}\n'.format(datetime.datetime.now(), text))
        if sys.stdout:
            print(text.encode('ascii', 'replace').decode(), flush=True)

    def run(self, cmd):
        '''Runs a command with its output logged; returns whether it succeeded.'''
        self.log('Running: ' + ' '.join(cmd))
        env = {key: val for key, val in os.environ.items() if not key.upper().startswith(('PYTHON', 'PIP_'))}
        env.update(PIP_DISABLE_PIP_VERSION_CHECK='1', PYTHONIOENCODING='utf-8', PIP_NO_INPUT='1')
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=env, check=False, creationflags=CREATE_NO_WINDOW)
        output = result.stdout.decode('utf-8', 'replace').strip()
        if output:
            self.log(output.replace('\r\n', '\n'))
        return result.returncode == 0

    def venv_usable(self):
        '''Whether '.venv' exists and was made with this Python version at this location.'''
        settings = {}
        try:
            with open(os.path.join(self.venv_dir, 'pyvenv.cfg'), encoding='utf-8') as f:
                for line in f:
                    key, _sep, val = line.partition('=')
                    settings[key.strip().lower()] = val.strip()
        except (OSError, UnicodeDecodeError):
            return False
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

    def install_packages(self):
        if not self.run([self.venv_python, '-m', 'pip', 'install', '--upgrade', '--no-index', '--find-links',
                         self.packages_dir, '-r', os.path.join(self.packages_dir, 'requirements.txt')]):
            raise SetupError('Unable to install the Python libraries')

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
            self.prepare_venv()
            self.install_packages()
            self.restore_plugin_packages()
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
    args = parser.parse_args()
    return EnvSetup(args.program_dir, args.data_dir, args.keep_venv).run_setup()


if __name__ == '__main__':
    sys.exit(main())

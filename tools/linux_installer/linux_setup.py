'''Installs, updates, manages and uninstalls the RotorHazard server on Linux; run with the included Python.

Started by the self-extracting installer ('install' command), and by 'server-manager.sh' in the installed program for the
RotorHazard Server Manager menu and the other commands. Changes to the system are optional, and are made by the
'admin' command, which is run as root.
'''

import argparse
import glob
import grp
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

PROGRAM_ITEMS = ('src', 'doc', 'firmware', 'tools', 'runtime', 'LICENSE', 'README.md', 'start-server.sh', 'server-manager.sh')
CREATED_ITEMS = ('.venv', '.previous', 'setup_env.log', 'plugin_packages.txt', 'existing_python.txt',
                 'system_items.json', '.admin_result')
PYTHON_DIR = os.path.join('runtime', 'python')
VENV_DIRS = (os.path.join('src', 'server', 'venv'), os.path.join('src', 'server', '.venv'))  # may be in an install done by hand
EXISTING_PYTHON_FILE = 'existing_python.txt'  # Python of an earlier setup; written by 'setup_env.py'
EXIT_REPLACE_PYTHON = 3                  # exit code of 'setup_env.py'
PREVIOUS_DIR = '.previous'               # holds the old files during an update
SYSTEM_ITEMS_FILE = 'system_items.json'  # what was changed on the system
ADMIN_RESULT_FILE = '.admin_result'

SERVICE_NAME = 'rotorhazard.service'
SERVICE_FILE = '/etc/systemd/system/' + SERVICE_NAME
SERVICE_DIRS = ('/etc/systemd/system', '/lib/systemd/system', '/usr/lib/systemd/system')
SERVICE_MARKER = '# Created by the RotorHazard Linux installer'
SUDOERS_FILE = '/etc/sudoers.d/rotorhazard-server'
SERIAL_GROUPS = ('dialout', 'uucp')      # group with access to serial ports; depends on the distribution
SYSTEM_PATH = '/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin'
DEFAULT_PORT = 5000

MANAGER_NAME = 'RotorHazard Server Manager'
MENU_NAME = 'rotorhazard-manager'
OLD_MENU_NAMES = ('rotorhazard-run', 'rotorhazard-browser', 'rotorhazard-status', 'rotorhazard-options', 'rotorhazard-uninstall')

OPTIONS = {  # name: (question, title)
    'service': ('Run the server service whenever this PC is powered on?', 'Run the server service at power-on'),
    'serial': ('Allow access to USB serial ports, for timer nodes connected via USB?', 'Access to USB serial ports'),
    'power': ('Configure permissions for the Shutdown/Reboot buttons?',
              'Permissions for Shutdown/Reboot buttons'),
    'firewall': ('Open the firewall so other devices, such as phones and other timers, can connect to the server?',
                 'Open firewall for access to server'),
}

# data that may be in the 'src/server' directory of an install done by hand (same as in the server's 'migrate_data_dir()')
OLD_DATA_ITEMS = ('config.json', 'database.db', 'database.db-wal', 'database.db-shm', 'logs', 'cfg_bkp', 'db_bkp')
OLD_BUILTIN_PLUGINS = (
    'rh_actions_builtin', 'rh_class_rank_best_x_rounds', 'rh_class_rank_cumulative_points', 'rh_class_rank_heat_pos',
    'rh_data_export_csv', 'rh_data_export_json', 'rh_data_import_json', 'rh_heatgenerator_ladder', 'rh_heatgenerator_standard',
    'rh_led_handler_bitmap', 'rh_led_handler_character', 'rh_led_handler_graph', 'rh_led_handler_strip', 'rh_points_by_position')


class SetupError(Exception):
    pass


#
# General functions
#

def find_program(name):
    return shutil.which(name, path=SYSTEM_PATH)


def run_quiet(*cmd):
    '''Runs a command; returns (whether it succeeded, output).'''
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=dict(os.environ, LC_ALL='C'), timeout=60, check=False)
        return result.returncode == 0, result.stdout.decode('utf-8', 'replace').strip()
    except (OSError, subprocess.SubprocessError) as ex:
        return False, str(ex)


def read_text(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ''


def read_json(path):
    try:
        data = json.loads(read_text(path))
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def write_json(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)


def user_name():
    return pwd.getpwuid(os.getuid()).pw_name


def clean_path(path):
    return os.path.abspath(os.path.expanduser(path.strip()))


def display_command(path):
    '''Path of a program as it can be typed on the command line.'''
    home = os.path.expanduser('~') + os.sep
    if path.startswith(home) and shlex.quote(path) == path:
        return '~/' + path[len(home):]
    return shlex.quote(path)


def is_inside(path, parent):
    path, parent = os.path.realpath(path), os.path.realpath(parent)
    return os.path.commonpath((path, parent)) == parent


def is_writable(path):
    '''Whether the user can create files in a directory or, if it does not exist, in its nearest existing parent.'''
    while not os.path.lexists(path):
        path = os.path.dirname(path)
    return os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)


def ask_yes_no(text, default):
    while True:
        reply = input('{} [{}] '.format(text, 'Y/n' if default else 'y/N')).strip().lower()
        if not reply:
            return default
        if reply in ('y', 'yes', 'n', 'no'):
            return reply[0] == 'y'


def data_home():
    return os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share')


def location_file():
    '''File with the location of the installed program, for updating it later.'''
    return os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), 'rotorhazard', 'install.json')


#
# Installed program
#

class Program:
    def __init__(self, program_dir):
        self.dir = program_dir
        self.python = self.path('runtime', 'python', 'bin', 'python3')

    def path(self, *names):
        return os.path.join(self.dir, *names)

    def build_info(self):
        return read_json(self.path('runtime', 'build_info.json'))

    def is_python_usable(self, min_version):
        '''Whether the included Python of an earlier install works and has at least the given version, such as '3.10'.'''
        return run_quiet(self.python, '-I', '-c', 'import sys, ctypes, sqlite3, ssl, venv; '
                         'sys.exit(sys.version_info < ({}))'.format(min_version.replace('.', ', ')))[0]

    def existing_python(self):
        '''(path, version) of the Python kept from an earlier setup, or None if the server uses the included one.'''
        lines = read_text(self.path(EXISTING_PYTHON_FILE)).splitlines()
        return (lines[0], lines[2]) if len(lines) > 2 else None

    def is_installed(self):
        return os.path.exists(self.path('runtime', 'build_info.json')) and os.path.exists(self.path('server-manager.sh'))

    def is_manual_install(self):
        '''Whether RotorHazard was put here by hand, instead of by this installer.'''
        return os.path.exists(self.path('src', 'server', 'server.py')) and not self.is_installed()

    def version(self):
        match = re.search(r'^RELEASE_VERSION\s*=\s*["\']([^"\']+)', read_text(self.path('src', 'server', 'server.py')), re.MULTILINE)
        return self.build_info().get('version') or (match.group(1) if match else 'unknown')

    def data_dir(self):
        return os.path.expanduser(read_text(self.path('src', 'server', 'datapath.ini')).strip() or '~/rh-data')

    def port(self):
        try:
            return int(read_json(os.path.join(self.data_dir(), 'config.json'))['GENERAL']['HTTP_PORT'])
        except (KeyError, TypeError, ValueError):
            return DEFAULT_PORT

    def system_items(self):
        return read_json(self.path(SYSTEM_ITEMS_FILE))

    def server_pids(self):
        '''Process IDs of running servers that were started from this program.'''
        pids = []
        python_dir = os.path.realpath(self.path('runtime', 'python')) + os.sep
        server_dirs = {self.path('src', 'server'), os.path.realpath(self.path('src', 'server'))}
        for proc_dir in glob.glob('/proc/[0-9]*'):
            try:
                with open(proc_dir + '/cmdline', 'rb') as f:
                    scripts = [arg for arg in f.read().decode('utf-8', 'replace').split('\0') if os.path.basename(arg) == 'server.py']
                if not scripts:
                    continue
                with open(proc_dir + '/environ', 'rb') as f:
                    start_dirs = [val[4:] for val in f.read().decode('utf-8', 'replace').split('\0') if val.startswith('PWD=')]
                if os.readlink(proc_dir + '/exe').startswith(python_dir) or \
                        server_dirs.intersection(start_dirs + [os.path.dirname(path) for path in scripts]):
                    pids.append(int(proc_dir.rsplit('/', 1)[-1]))
            except OSError:
                pass
        return pids

    def service_text(self, user):
        script_path = self.path('start-server.sh').replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$')
        return '\n'.join((  # started via 'sh' because SELinux may not allow a service to directly run a file in a home directory
            SERVICE_MARKER, '[Unit]', 'Description=RotorHazard Server', 'After=network.target', '',
            '[Service]', 'User=' + user, 'ExecStart=/bin/sh "{}" --service'.format(script_path), 'TimeoutStopSec=20', '',
            '[Install]', 'WantedBy=multi-user.target', ''))


def has_systemd():
    return os.path.isdir('/run/systemd/system')


def is_service_added():
    '''Whether the service file made by this installer is there.'''
    return SERVICE_MARKER in read_text(SERVICE_FILE)


def is_service_active():
    return run_quiet('systemctl', 'is-active', '--quiet', SERVICE_NAME)[0]


def other_service_file():
    '''Path of a RotorHazard service that was not made by this installer, or None.'''
    for service_dir in SERVICE_DIRS:
        path = os.path.join(service_dir, SERVICE_NAME)
        if os.path.exists(path) and SERVICE_MARKER not in read_text(path):
            return path
    return None


def service_python(server_dir=None):
    '''Python run by a RotorHazard service that was not made by this installer, or None.

    If a server directory is given then the service needs to be for that one.
    '''
    text = read_text(other_service_file() or '')
    start = re.search(r'^ExecStart\s*=\s*[-@:+!]*(.+)', text, re.MULTILINE)
    work_dir = re.search(r'^WorkingDirectory\s*=\s*-?(.+)', text, re.MULTILINE)
    try:
        args = shlex.split(start.group(1)) if start else []
    except ValueError:
        return None
    scripts = [arg for arg in args if os.path.basename(arg) == 'server.py']
    if not scripts or not re.match(r'python[\d.]*$', os.path.basename(args[0])) or not os.path.isabs(args[0]):
        return None
    script_dir = os.path.dirname(os.path.join(work_dir.group(1).strip() if work_dir else '', scripts[0]))
    if server_dir and os.path.realpath(script_dir) != os.path.realpath(server_dir):
        return None
    return args[0]


def serial_group():
    for name in SERIAL_GROUPS:
        try:
            return grp.getgrnam(name)
        except KeyError:
            pass
    return None


def has_serial_access(user):
    group = serial_group()
    return bool(group) and group.gr_gid in os.getgrouplist(user, pwd.getpwnam(user).pw_gid)


def is_firewall_active():
    '''Whether a supported firewall is turned on; does not need root permission.'''
    return run_quiet('systemctl', 'is-active', '--quiet', 'firewalld.service')[0] or \
        bool(find_program('ufw') and re.search(r'^ENABLED=yes', read_text('/etc/ufw/ufw.conf'), re.MULTILINE | re.IGNORECASE))


def unavailable_options():
    '''Options that cannot be used on this system, with the reasons.'''
    reasons = {}
    if not has_systemd():
        reasons['service'] = 'this system does not use systemd'
    if not serial_group():
        reasons['serial'] = 'no user group for serial ports was found'
    if not find_program('sudo'):
        reasons['power'] = "it needs the 'sudo' program"
    elif not find_program('shutdown'):
        reasons['power'] = "the 'shutdown' program was not found"
    if not (find_program('ufw') or find_program('firewall-cmd')):
        reasons['firewall'] = 'no supported firewall (ufw or firewalld) was found'
    return reasons


#
# Changes to the system, done as root
#

class AdminActions:
    def __init__(self, program, user, port):
        self.program = program
        self.user = user
        self.port = port
        self.items = program.system_items()

    @staticmethod
    def check(*cmd):
        ok, output = run_quiet(*cmd)
        if not ok:
            raise SetupError('{} failed: {}'.format(os.path.basename(cmd[0]), output))
        return output

    def service_add(self):
        with open(SERVICE_FILE, 'w', encoding='utf-8') as f:
            f.write(self.program.service_text(self.user))
        os.chmod(SERVICE_FILE, 0o644)
        self.items['service'] = True
        self.check('systemctl', 'daemon-reload')

    def service_replace(self):
        '''Turns off a service that was set up another way, and renames its file.'''
        run_quiet('systemctl', 'disable', '--now', SERVICE_NAME)
        path = other_service_file()
        while path:
            new_path = path + '.old'
            while os.path.lexists(new_path):
                new_path += '.old'
            os.rename(path, new_path)
            print('The earlier service file was renamed to ' + new_path)
            path = other_service_file()

    def service_enable(self):
        self.check('systemctl', 'enable', SERVICE_NAME)

    def service_disable(self):
        self.check('systemctl', 'disable', SERVICE_NAME)

    def service_remove(self):
        if is_service_added():
            self.check('systemctl', 'disable', '--now', SERVICE_NAME)
            os.remove(SERVICE_FILE)
            self.check('systemctl', 'daemon-reload')
        self.items.pop('service', None)

    def service_start(self):
        self.check('systemctl', 'start', SERVICE_NAME)

    def service_stop(self):
        self.check('systemctl', 'stop', SERVICE_NAME)

    def serial_add(self):
        self.check(find_program('usermod') or 'usermod', '-aG', serial_group().gr_name, self.user)

    def power_add(self):
        '''Allows only the 'shutdown' program, which also does reboots; the rule is checked before it is used.'''
        user = self.user if re.fullmatch(r'[a-z_][a-z0-9_-]*', self.user) else '#{}'.format(pwd.getpwnam(self.user).pw_uid)
        temp_path = os.path.join(os.path.dirname(SUDOERS_FILE), '.rotorhazard-server.tmp')  # names with '.' are ignored by sudo
        try:
            with open(os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o440), 'w', encoding='utf-8') as f:
                f.write('# Created by the RotorHazard Linux installer\n{} ALL=(root) NOPASSWD: {}\n'.format(user, find_program('shutdown')))
            self.check(find_program('visudo') or 'visudo', '-cf', temp_path)
            os.replace(temp_path, SUDOERS_FILE)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        self.items['power'] = True

    def power_remove(self):
        if os.path.exists(SUDOERS_FILE):
            os.remove(SUDOERS_FILE)
        self.items.pop('power', None)

    def firewall_add(self):
        port_text = '{}/tcp'.format(self.port)
        firewall_cmd, ufw = find_program('firewall-cmd'), find_program('ufw')
        if firewall_cmd and run_quiet(firewall_cmd, '--state')[0]:
            is_open = run_quiet(firewall_cmd, '--permanent', '--query-port=' + port_text)[0]
            if not is_open:
                self.check(firewall_cmd, '--permanent', '--add-port=' + port_text)
            self.items['firewall'] = {'program': None if is_open else 'firewall-cmd', 'port': self.port}  # None if already open
            self.check(firewall_cmd, '--add-port=' + port_text)
        elif ufw and 'Status: active' in run_quiet(ufw, 'status')[1]:
            is_open = 'Skipping' in self.check(ufw, 'allow', port_text)
            self.items['firewall'] = {'program': None if is_open else 'ufw', 'port': self.port}
        else:
            print('The firewall is not turned on, so it does not need to be changed.')

    def firewall_remove(self):
        rule = self.items.get('firewall')
        if rule and rule['program']:
            port_text = '{}/tcp'.format(rule['port'])
            program = find_program(rule['program'])
            if program and rule['program'] == 'ufw':
                self.check(program, 'delete', 'allow', port_text)
            elif program:
                self.check(program, '--permanent', '--remove-port=' + port_text)
                run_quiet(program, '--remove-port=' + port_text)
        self.items.pop('firewall', None)

    def run(self, actions):
        '''Does the given actions, continuing after a failure; returns a list of error messages.'''
        errors = []
        for action in actions:
            try:
                getattr(self, action.replace('-', '_'))()
            except (SetupError, OSError, KeyError) as ex:
                errors.append('{}: {}'.format(action, ex))
        return errors


ADMIN_ACTIONS = ('service-add', 'service-replace', 'service-enable', 'service-disable', 'service-remove', 'service-start',
                 'service-stop', 'serial-add', 'power-add', 'power-remove', 'firewall-add', 'firewall-remove')


def admin_command(args):
    if os.geteuid() != 0:
        raise SetupError('This command needs to be run as root')
    admin = AdminActions(Program(args.program_dir), args.user, args.port)
    errors = admin.run(args.actions)
    with open(admin.program.path(ADMIN_RESULT_FILE), 'r+', encoding='utf-8') as f:  # made by the user, who stays its owner
        json.dump({'items': admin.items, 'errors': errors}, f)
    return 1 if errors else 0


def run_admin(program, actions):
    '''Does actions as root, asking for a password if needed; returns whether all were done.'''
    if not actions:
        return True
    result_path = program.path(ADMIN_RESULT_FILE)
    with open(result_path, 'w', encoding='utf-8'):
        pass
    cmd = [program.python, '-I', '-B', program.path('runtime', 'linux_setup.py'), 'admin', '--program-dir', program.dir,
           '--user', user_name(), '--port', str(program.port()), *actions]
    if find_program('sudo'):
        cmd = ['sudo', *([] if sys.stdin.isatty() else ['-n']), '--', *cmd]
    else:
        print('Please enter the password of the "root" user.')
        cmd = ['su', '-c', shlex.join(cmd)]
    sys.stdout.flush()
    try:
        subprocess.run(cmd, check=False)
        result = read_json(result_path)
    finally:
        os.remove(result_path)
    if 'errors' not in result:
        print('The system was not changed, as administrator permission was not given.')
        return False
    if result['items'] != program.system_items():
        write_json(program.path(SYSTEM_ITEMS_FILE), result['items'])
    for text in result['errors']:
        print('ERROR: ' + text)
    return not result['errors']


#
# Entry in the applications menu
#

def desktop_quote(text):
    '''Quotes a command argument for the 'Exec' line of the menu entry.'''
    text = '"' + re.sub(r'(["`$\\])', r'\\\1', text) + '"'
    return text.replace('\\', '\\\\').replace('%', '%%')


def menu_path(name):
    return os.path.join(data_home(), 'applications', name + '.desktop')


def add_menu_entry(program):
    remove_menu_entry()
    os.makedirs(os.path.dirname(menu_path(MENU_NAME)), exist_ok=True)
    icon_path = program.path('src', 'server', 'static', 'image', 'RotorHazard Icon.svg').replace('\\', '\\\\')
    with open(menu_path(MENU_NAME), 'w', encoding='utf-8') as f:
        f.write('[Desktop Entry]\nType=Application\nName={}\nExec=sh {}\nIcon={}\nTerminal=true\nCategories=Utility;\n'.format(
            MANAGER_NAME, desktop_quote(program.path('server-manager.sh')), icon_path))


def remove_menu_entry():
    for name in (MENU_NAME, *OLD_MENU_NAMES):
        if os.path.exists(menu_path(name)):
            os.remove(menu_path(name))


#
# Options
#

def current_options(program):
    items = program.system_items()
    return {'service': is_service_added() and run_quiet('systemctl', 'is-enabled', '--quiet', SERVICE_NAME)[0],
            'serial': has_serial_access(user_name()), 'power': bool(items.get('power')), 'firewall': bool(items.get('firewall'))}


def option_values(program):
    '''Text to show for the current value of each option.'''
    current, unavailable = current_options(program), unavailable_options()
    values = {}
    for name in OPTIONS:
        if name == 'service' and other_service_file():
            values[name] = 'set up another way ({})'.format(other_service_file())
        elif name == 'firewall' and not is_firewall_active():
            values[name] = '(firewall is off)'
        elif name in unavailable and not current[name]:
            values[name] = 'not available ({})'.format(unavailable[name])
        else:
            values[name] = 'yes' if current[name] else 'no'
    return values


def option_line(name, value):
    return '{} {}'.format((OPTIONS[name][1] + ' ').ljust(44, '.'), value)


def ask_replace_service():
    print('A RotorHazard service was already set up another way ({}).'.format(other_service_file()))
    return ask_yes_no('Replace it with the service for this install, and run it at power-on?', True)


def choose_options(args, current):
    '''Options from the command line, or else asked for; those not available are left out.'''
    chosen = {}
    unavailable = unavailable_options()
    for name, (question, title) in OPTIONS.items():
        wanted = getattr(args, name)
        if name == 'firewall' and wanted is None and not is_firewall_active():
            chosen[name] = current[name]  # nothing to ask
        elif name in unavailable and not current[name]:
            if wanted or not args.yes:
                print('Not available: {} ({})'.format(title, unavailable[name]))
            chosen[name] = False
        elif wanted is not None or args.yes:
            chosen[name] = current[name] if wanted is None else wanted
        elif name == 'serial' and current[name]:
            chosen[name] = True  # nothing to change
        elif name == 'service' and other_service_file():
            chosen[name] = ask_replace_service()
        else:
            chosen[name] = ask_yes_no(question, current[name])
    return chosen


def option_actions(program, chosen, current):
    '''Actions needed to change the system to the chosen options.'''
    actions = []
    for name, wanted in chosen.items():
        if name == 'service':
            if wanted and other_service_file():
                actions.append('service-replace')
            if (wanted or is_service_added()) and read_text(SERVICE_FILE) != program.service_text(user_name()):
                actions.append('service-add')
            if wanted != current[name]:
                actions.append('service-enable' if wanted else 'service-disable')
        elif wanted and not current[name]:
            actions.append(name + '-add')
        elif current[name] and not wanted and name != 'serial':
            actions.append(name + '-remove')
    return actions


def apply_options(program, chosen, start_service=False):
    current = current_options(program)
    actions = option_actions(program, chosen, current)
    if start_service:
        actions.append('service-start')
    if actions:
        print('\nChanging the system; this needs administrator permission.')
    ok = run_admin(program, actions)
    if ok and chosen['serial'] and not current['serial']:
        if has_systemd():  # service gets the access when it is started
            print('The server service {}.\n'
                  'For "Run the server here", first restart this PC, or sign out and back in.'.format(
                      'now has access to USB serial ports' if start_service else
                      'will have access to USB serial ports the next time it is started'))
        else:
            print('Access to USB serial ports: please restart this PC, or sign out and back in, for this to take effect.')
    if ok and chosen['power'] != current['power'] and not start_service and server_state(program):
        print('The server is running; restart it to update its Shutdown/Reboot buttons.')
    return ok


#
# Commands
#

def stop_server(program):
    '''Stops the server service if it is running from this program; returns whether it was.

    Raises SetupError if a server keeps running.
    '''
    other_file = other_service_file()
    was_active = is_service_active() and (program.dir in read_text(other_file) if other_file else bool(program.system_items().get('service')))
    if was_active:
        print('\nStopping the server service; this needs administrator permission.')
        if not run_admin(program, ['service-stop']):
            raise SetupError('The RotorHazard server needs to be stopped first. Nothing was changed.')
    end_time = time.monotonic() + 5
    while program.server_pids() and time.monotonic() < end_time:
        time.sleep(0.25)
    if program.server_pids():
        raise SetupError('The RotorHazard server is running. Please stop it, then try again.')
    return was_active


def choose_dirs(args):
    '''Returns the program and the data directory.'''
    prev_dir = read_json(location_file()).get('program_dir')
    default_dir = prev_dir if prev_dir and Program(prev_dir).is_installed() else os.path.expanduser('~/RotorHazard')
    if args.dir or args.yes or Program(default_dir).is_installed():
        program_dir = clean_path(args.dir or default_dir)
    else:
        program_dir = clean_path(input('Program folder [{}]: '.format(default_dir)) or default_dir)
    program = Program(program_dir)
    if '\n' in program_dir or not is_writable(program_dir):
        raise SetupError('Unable to write to the program folder: ' + program_dir)
    if program.is_installed():
        print('An existing install of RotorHazard (version {}) was found in {}\nIt will be overwritten; the data folder is kept.'.format(
            program.version(), program_dir))
    elif program.is_manual_install():
        print('An existing install of RotorHazard (version {}), which was done by hand, was found in {}\n'
              'It will be overwritten; any data in it is copied to the data folder first.'.format(program.version(), program_dir))
    elif os.path.lexists(program_dir) and (not os.path.isdir(program_dir) or os.listdir(program_dir)):
        raise SetupError('The program folder already has other files in it: ' + program_dir)
    default_data_dir = program.data_dir()
    if is_inside(default_data_dir, program_dir):  # possible with an install done by hand
        default_data_dir = os.path.expanduser('~/rh-data')
    if args.data_dir or args.yes or program.is_installed():
        data_dir = clean_path(args.data_dir or default_data_dir)
    else:
        data_dir = clean_path(input('Data folder [{}]: '.format(default_data_dir)) or default_data_dir)
    if is_inside(data_dir, program_dir):
        raise SetupError('The data folder cannot be inside the program folder.')
    if not is_writable(data_dir):
        raise SetupError('Unable to write to the data folder: ' + data_dir)
    return program, data_dir


def remove_item(path, keep_path=None):
    '''Deletes a file or directory, except for any 'keep_path' in it.'''
    if keep_path and (path == keep_path or keep_path.startswith(path + os.sep)):
        for name in os.listdir(path) if path != keep_path else ():
            remove_item(os.path.join(path, name), keep_path)
    elif os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def find_old_data(program):
    '''Data in the program folder of an install done by hand; returns a dictionary of name in data folder: current path.'''
    server_dir = program.path('src', 'server')
    found = {name: os.path.join(server_dir, name) for name in OLD_DATA_ITEMS}
    for path in glob.glob(os.path.join(glob.escape(server_dir), 'config_bkp_*.json')):
        found['cfg_bkp/' + os.path.basename(path)] = path
    for path in glob.glob(os.path.join(glob.escape(server_dir), 'plugins', '*')):
        if os.path.basename(path) not in OLD_BUILTIN_PLUGINS + ('__pycache__',):
            found['plugins/' + os.path.basename(path)] = path
    for path in glob.glob(os.path.join(glob.escape(server_dir), 'static', 'user', '*')):
        if os.path.basename(path) != 'README.md':
            found['shared/' + os.path.basename(path)] = path
    return {name: path for name, path in found.items() if os.path.exists(path)}


def save_old_data(program, data_dir):
    '''Copies data in the program folder to the data folder, or to a new folder in it if there is other data there.'''
    found = find_old_data(program)
    if not set(found) - {'logs'}:
        return
    save_dir = os.path.join(data_dir, time.strftime('from_program_folder_%Y%m%d_%H%M%S'))
    try:
        os.makedirs(save_dir)
        for name, path in found.items():
            dest_path = os.path.join(save_dir, name)
            os.makedirs(os.path.dirname(dest_path), exist_ok=True)
            if os.path.isdir(path):
                shutil.copytree(path, dest_path, symlinks=True, dirs_exist_ok=True)
            else:
                shutil.copy2(path, dest_path)
        names = os.listdir(save_dir)
        if any(os.path.lexists(os.path.join(data_dir, name)) for name in names + ['config.json', 'database.db']):
            print('Data found in the program folder was copied to {}\n'
                  'It is not in use, because the data folder already has other data in it.'.format(save_dir))
            return
        for name in names:
            os.rename(os.path.join(save_dir, name), os.path.join(data_dir, name))
        os.rmdir(save_dir)
        print('Data found in the program folder was copied to ' + data_dir)
    except OSError as ex:
        raise SetupError('Unable to copy the data in the program folder, so nothing was overwritten: {}'.format(ex)) from ex


def move_kept_items(from_dir, to_dir, names):
    '''Moves items that stay in use from the old to the new files, or back.'''
    for name in names:
        from_path, to_path = os.path.join(from_dir, name), os.path.join(to_dir, name)
        if os.path.isdir(from_path) and os.path.isdir(os.path.dirname(to_path)) and not os.path.lexists(to_path):
            os.rename(from_path, to_path)


def restore_previous(program):
    move_kept_items(program.dir, program.path(PREVIOUS_DIR), (PYTHON_DIR, *VENV_DIRS))
    for name in os.listdir(program.path(PREVIOUS_DIR)):
        remove_item(program.path(name))
        os.rename(program.path(PREVIOUS_DIR, name), program.path(name))
    os.rmdir(program.path(PREVIOUS_DIR))


def copy_files(source_dir, program, keep_python):
    '''Copies the program files, putting the earlier version back if this fails.

    The earlier Python is kept if 'keep_python' is set, and so are virtual environments in the server directory.
    '''
    source_python_dir = os.path.join(source_dir, PYTHON_DIR)

    def ignored_names(path, names):
        return [name for name in names if keep_python and os.path.join(path, name) == source_python_dir]

    os.makedirs(program.dir, exist_ok=True)
    if os.path.exists(program.path(PREVIOUS_DIR)):  # left by an update that was cut short
        restore_previous(program)
    os.mkdir(program.path(PREVIOUS_DIR))
    try:
        for name in PROGRAM_ITEMS:
            if os.path.lexists(program.path(name)):
                os.rename(program.path(name), program.path(PREVIOUS_DIR, name))
        for name in PROGRAM_ITEMS:
            source_path = os.path.join(source_dir, name)
            if os.path.isdir(source_path):
                shutil.copytree(source_path, program.path(name), symlinks=True, ignore=ignored_names)
            elif os.path.exists(source_path):
                shutil.copy2(source_path, program.path(name))
        move_kept_items(program.path(PREVIOUS_DIR), program.dir, (*([PYTHON_DIR] if keep_python else []), *VENV_DIRS))
    except BaseException as ex:
        move_kept_items(program.dir, program.path(PREVIOUS_DIR), (PYTHON_DIR, *VENV_DIRS))
        for name in PROGRAM_ITEMS:
            remove_item(program.path(name))
        restore_previous(program)
        if isinstance(ex, (OSError, shutil.Error)):
            raise SetupError('Unable to copy the program files: {}'.format(ex)) from ex
        raise
    remove_item(program.path(PREVIOUS_DIR))


def set_up_libraries(source_dir, program, data_dir, options):
    '''Runs 'setup_env.py'; returns (whether it succeeded, whether the included Python was replaced).'''
    replaced = False
    args = ('-I', '-B', program.path('runtime', 'setup_env.py'), '--program-dir', program.dir, '--data-dir', data_dir)
    code = run_long(program.python, *args, *options)
    if code == EXIT_REPLACE_PYTHON:
        print('The Python from the earlier install cannot be used; replacing it...')
        if run_long(os.path.join(source_dir, PYTHON_DIR, 'bin', 'python3'), *args, '--replace-python') == 0:
            replaced = True
            code = run_long(program.python, *args, *options)
    return code == 0, replaced


def python_text(program, keep_python):
    '''Text saying whether the server uses an existing Python or the one just installed.'''
    if program.existing_python():
        return 'It uses the existing Python {0[1]}: {0[0]}'.format(program.existing_python())
    version = run_quiet(program.python, '-I', '-c', 'import platform; print(platform.python_version())')[1]
    return ('It uses the existing Python {} from the earlier install.' if keep_python else
            'It uses the newly installed Python {}.').format(version)


def install_command(args):
    source_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not args.yes and not sys.stdin.isatty():
        raise SetupError('Use --yes to install without questions, along with any options wanted (see --help).')
    for user_dir in (os.path.dirname(location_file()), os.path.dirname(menu_path(MENU_NAME))):
        if not is_writable(user_dir):
            raise SetupError('Unable to write to the folder: {}\nNothing was changed.'.format(user_dir))
    program, data_dir = choose_dirs(args)
    is_manual = program.is_manual_install()
    is_update = program.is_installed()
    is_existing = is_manual or is_update
    chosen = choose_options(args, current_options(program))
    if not args.yes:
        print('\nProgram folder:  {}\nData folder:     {}'.format(program.dir, data_dir))
        for name, wanted in chosen.items():
            if name != 'firewall' or wanted or is_firewall_active():
                print(option_line(name, 'yes' if wanted else 'no'))
        if not ask_yes_no('\nOverwrite the existing install now?' if is_existing else '\nInstall now?', True):
            print('Nothing was changed.')
            return 1
    was_active = stop_server(program)
    min_python = read_json(os.path.join(source_dir, 'runtime', 'build_info.json'))['min_python']
    options = ['--min-python', min_python]
    if not is_update:
        options.append('--keep-venv')
        python_path = service_python(program.path('src', 'server') if is_manual else None)
        options += (['--manual-setup'] if is_manual else []) + (['--service-python', python_path] if python_path else [])
    try:
        if is_manual:
            save_old_data(program, data_dir)
        print('Copying files...')
        keep_python = is_update and program.is_python_usable(min_python)
        copy_files(source_dir, program, keep_python)
    except SetupError:
        if was_active:
            print('Starting the earlier version again...')
            run_admin(program, ['service-start'])
        raise
    print('Setting up Python libraries...')
    ok, replaced = set_up_libraries(source_dir, program, data_dir, options)
    if not ok:
        raise SetupError('The Python libraries could not be set up, so the server will not run. Details are in ' +
                         program.path('setup_env.log'))
    os.makedirs(os.path.dirname(location_file()), exist_ok=True)
    write_json(location_file(), {'program_dir': program.dir})
    add_menu_entry(program)
    options_ok = apply_options(program, chosen, chosen['service'] or was_active)
    is_running = is_service_added() and is_service_active()
    print('\nRotorHazard Server {} is installed{}.'.format(program.version(), ' and running now as a service' if is_running else ''))
    print(python_text(program, keep_python and not replaced))
    if is_service_added():
        print('Service file: ' + SERVICE_FILE)
    if current_options(program)['service']:
        print('The server service will run whenever this PC is powered on.')
    if not options_ok:
        print('Some options could not be set; they can be set in the {}.'.format(MANAGER_NAME))
    print('\nTo launch the {}: {}'.format(MANAGER_NAME, display_command(program.path('server-manager.sh'))))
    return 0 if options_ok else 2


def run_long(*cmd):
    '''Runs a command that may take minutes, without showing its output; returns its exit code.'''
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return result.returncode


def network_address():
    '''Address of this PC on the network, or None; nothing is sent.'''
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(('192.0.2.1', 9))
            return sock.getsockname()[0]
        except OSError:
            return None


def server_state(program):
    '''Returns 'service', 'window' (started another way) or None (not running).'''
    if is_service_active():
        return 'service'
    return 'window' if program.server_pids() else None


def show_status(program, state):
    port = program.port()
    print('  Server:   ' + {'service': 'running as a service', 'window': 'running in another window'}.get(state, 'not running'))
    print('  Version:  ' + program.version())
    if state:
        address = network_address()
        local_url = 'http://localhost:{}'.format(port)
        print('  Address:  ' + ('http://{}:{}  (local: {})'.format(address, port, local_url) if address else local_url))
    print('  Program:  {}\n  Data:     {}'.format(program.dir, program.data_dir()))
    if program.existing_python():
        print('  Python:   {0[0]} ({0[1]})'.format(program.existing_python()))


def status_command(program, _args):
    state = server_state(program)
    show_status(program, state)
    print('\n Options')
    for name, value in option_values(program).items():
        print('  ' + option_line(name, value))
    return 0 if state else 3


def options_command(program, args):
    if not args.yes and not sys.stdin.isatty():
        raise SetupError('Use --yes along with the options wanted (see --help).')
    ok = apply_options(program, choose_options(args, current_options(program)))
    print('Options are set.' if ok else 'Some options could not be set.')
    return 0 if ok else 1


def start_command(program, _args):
    if server_state(program):
        print('The RotorHazard server is already running.')
        return 0
    if not has_systemd():
        raise SetupError('The server service is not available, as this system does not use systemd.')
    needs_file = not other_service_file() and read_text(SERVICE_FILE) != program.service_text(user_name())
    print('\nStarting the server service; this needs administrator permission.')
    if not run_admin(program, (['service-add'] if needs_file else []) + ['service-start']):
        return 1
    print('The server service was started.')
    return 0


def stop_command(program, _args):
    if not is_service_active():
        print('The server service is not running.')
        return 0
    print('\nStopping the server service; this needs administrator permission.')
    if not run_admin(program, ['service-stop']):
        return 1
    print('The server service was stopped.')
    return 0


def check_app_command(program, _args):
    '''Checks whether the server can be run as an application.'''
    if program.server_pids():
        raise SetupError('The RotorHazard server is already running.')
    return 0


def uninstall_command(program, args):
    if not args.yes:
        if not sys.stdin.isatty():
            raise SetupError('Use --yes to uninstall without being asked.')
        print('\nProgram folder: {}\nThe data folder ({}) will be kept.'.format(program.dir, program.data_dir()))
        if not ask_yes_no('Uninstall RotorHazard server?', False):
            print('Nothing was changed.')
            return 1
    stop_server(program)
    actions = [name + '-remove' for name in ('service', 'power', 'firewall') if program.system_items().get(name)]
    if actions:
        print('\nRemoving changes made to the system; this needs administrator permission.')
        if not run_admin(program, actions):
            raise SetupError('The changes made to the system could not be removed, so RotorHazard was not uninstalled.')
    data_dir = program.data_dir()
    existing = program.existing_python()
    keep_path = os.path.dirname(os.path.dirname(existing[0])) if existing else None  # not made by the installer
    remove_menu_entry()
    if read_json(location_file()).get('program_dir') == program.dir:
        os.remove(location_file())
    os.chdir('/')
    for name in CREATED_ITEMS + PROGRAM_ITEMS:
        remove_item(program.path(name), keep_path)
    if os.listdir(program.dir):
        print('Other files were left in ' + program.dir)
    else:
        os.rmdir(program.dir)
    print('RotorHazard server was uninstalled. Your data is still in ' + data_dir)
    return 0


#
# Interactive menu
#

def open_browser(program):
    url = 'http://localhost:{}'.format(program.port())
    if (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and shutil.which('xdg-open'):
        print('Opening ' + url)
        subprocess.Popen(['xdg-open', url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # pylint: disable=consider-using-with
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        print('No browser can be opened here; the address is ' + url)


def run_server_here(program):
    print('\nRunning the server; press Ctrl-C to stop it.\n')
    sys.stdout.flush()
    prev_handler = signal.signal(signal.SIGINT, lambda *_args: None)  # so Ctrl-C only stops the server
    try:
        subprocess.run(['sh', program.path('start-server.sh')], check=False)
    finally:
        signal.signal(signal.SIGINT, prev_handler)


def change_option(program, name):
    '''Turns an option on or off, after asking.'''
    question, title = OPTIONS[name]
    current, unavailable = current_options(program), unavailable_options()
    if name == 'serial' and current[name]:
        print('{} is already set.'.format(title))
        return
    if not current[name] and name in unavailable:
        print('Not available: {} ({})'.format(title, unavailable[name]))
        return
    if not current[name] and name == 'firewall' and not is_firewall_active():
        print('The firewall is not turned on, so it does not need to be changed.')
        return
    if current[name]:
        confirmed = ask_yes_no('Turn off "{}"?'.format(title), True)
    elif name == 'service' and other_service_file():
        confirmed = ask_replace_service()
    else:
        confirmed = ask_yes_no(question, True)
    if confirmed and apply_options(program, dict(current, **{name: not current[name]})):
        print('{}: {}'.format(title, 'no' if current[name] else 'yes'))


def menu_items(program, state):
    '''Items for the current state of the server; returns a dictionary of number: (text, function).'''
    args = argparse.Namespace(yes=False)
    items = []
    if state:
        items.append(('Open RotorHazard in browser', lambda: open_browser(program)))
        if state == 'service':
            items.append(('Stop the server service', lambda: stop_command(program, args)))
    else:
        if has_systemd():
            items.append(('Start the server service', lambda: start_command(program, args)))
        items.append(('Run the server here', lambda: run_server_here(program)))
    numbered = {str(num): item for num, item in enumerate(items, 1)}
    for num, (name, value) in enumerate(option_values(program).items(), 3):  # same numbers in all states
        numbered[str(num)] = (option_line(name, value), lambda name=name: change_option(program, name))
    numbered['7'] = ('Uninstall RotorHazard server', lambda: uninstall_command(program, args))
    return numbered


def menu_command(program, _args):
    while True:
        state = server_state(program)
        items = menu_items(program, state)
        print('\n{}\n'.format(MANAGER_NAME))
        show_status(program, state)
        for num, (text, _func) in items.items():
            print({'1': '\n', '3': '\n Options\n', '7': '\n'}.get(num, '') + '  {}) {}'.format(num, text))
        print('  x) Exit')
        reply = input('\nEnter a selection: ').strip().lower()
        if reply in ('x', 'q'):
            return 0
        if reply not in items:
            if reply:
                print('Not a valid selection: ' + reply)
            continue
        try:
            items[reply][1]()
        except (SetupError, OSError) as ex:
            print('ERROR: {}'.format(ex))
        except KeyboardInterrupt:
            print('\nCanceled.')
        if not program.is_installed():  # was uninstalled
            if sys.stdin.isatty():
                input('\nPress Enter to close the {} '.format(MANAGER_NAME))
            return 0


COMMANDS = {'menu': menu_command, 'status': status_command, 'start': start_command, 'stop': stop_command, 'options': options_command,
            'uninstall': uninstall_command, 'check-app': check_app_command}


def add_option_args(parser):
    parser.add_argument('--yes', action='store_true', help='ask no questions; options not given stay as they are')
    for name, (_question, title) in OPTIONS.items():
        parser.add_argument('--' + name, action=argparse.BooleanOptionalAction if name != 'serial' else 'store_true', default=None,
                            help=title[0].lower() + title[1:])


def parse_args():
    if sys.argv[1:2] == ['install']:
        parser = argparse.ArgumentParser(prog='sh RotorHazard-Setup.run', description='Install or update the RotorHazard server.')
        parser.add_argument('--dir', metavar='DIR', help='program folder')
        parser.add_argument('--data-dir', metavar='DIR', help='data folder')
        add_option_args(parser)
        args = parser.parse_args(sys.argv[2:])
        args.command = 'install'
        return args
    parser = argparse.ArgumentParser(prog='server-manager.sh', description=MANAGER_NAME)
    subparsers = parser.add_subparsers(dest='command', required=True, metavar='COMMAND')
    for name, text in (('menu', 'show the interactive menu (default)'),
                       ('status', 'show whether the server is running, and the options in use'),
                       ('start', 'start the server service'), ('stop', 'stop the server service'),
                       ('options', 'change the options'), ('uninstall', 'uninstall the server; the data folder is kept')):
        subparser = subparsers.add_parser(name, help=text)
        if name == 'options':
            add_option_args(subparser)
        elif name == 'uninstall':
            subparser.add_argument('--yes', action='store_true', help='ask no questions')
    subparsers.add_parser('check-app')
    admin_parser = subparsers.add_parser('admin')
    admin_parser.add_argument('--program-dir', required=True)
    admin_parser.add_argument('--user', required=True)
    admin_parser.add_argument('--port', type=int, required=True)
    admin_parser.add_argument('actions', nargs='+', choices=ADMIN_ACTIONS)
    return parser.parse_args()


def main():
    args = parse_args()
    try:
        if args.command == 'install':
            return install_command(args)
        if args.command == 'admin':
            return admin_command(args)
        return COMMANDS[args.command](Program(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), args)
    except (SetupError, OSError) as ex:
        print('ERROR: {}'.format(ex))
        return 1
    except (KeyboardInterrupt, EOFError):
        print('\nCanceled.')
        return 130


if __name__ == '__main__':
    sys.exit(main())

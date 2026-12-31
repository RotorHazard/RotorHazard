'''Runs the installed RotorHazard server in the background when the PC is powered on.

The "RotorHazard Server Task" is a Windows scheduled task that runs as the user, with nobody needing to be
signed in. The task runs this script's 'run' command, which starts the server and watches over it.

Usage: python server_task.py COMMAND [--quiet]
  register     add the task (needs administrator approval)
  unregister   stop and remove the task (needs administrator approval)
  start        start the task now
  stop         stop the task
  status       exit code 0 if running, 1 if registered but not running, 2 if registration is outdated, 3 if none
  show-status  show whether the server is running, with details such as its process ID
  check-app    exit code 1, with a message, if the task is running (used before running as an application)
  check-rule   exit code 1 if the firewall rule was added for a Python that is no longer used by the server
  run-app      run the server as an application, with any arguments given (used if it has a Python from an earlier setup)
  admin        do the given actions with administrator approval (used by the installer)
  run          run the server and watch over it (used by the scheduled task)
'''

import argparse
import base64
import ctypes
import json
import msvcrt
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from xml.sax.saxutils import escape

TASK_NAME = 'RotorHazard Server'
TASK_REVISION = 2                   # increase when the task definition is changed, so upgrades replace it
FIREWALL_RULE = 'RotorHazard Server'
TITLE = 'RotorHazard Server Task'
STATUS_TITLE = 'RotorHazard Server Status'
DEFAULT_PORT = 5000
START_DELAY = 'PT15S'               # wait after power-on, for USB nodes to be ready
POLL_SECS = 1.0
CLEAN_STOP_SECS = 12.0              # time for the server to shut itself down before it is ended
SUSPEND_MIN_SECS = 5.0              # shorter jumps in suspended time are ignored
CREATE_NO_WINDOW = 0x08000000

RUNTIME_DIR = os.path.dirname(os.path.abspath(__file__))
PROGRAM_DIR = os.path.dirname(RUNTIME_DIR)
SERVER_DIR = os.path.join(PROGRAM_DIR, 'src', 'server')
PYTHON_EXE = os.path.join(RUNTIME_DIR, 'python', 'python.exe')
PYTHONW_EXE = os.path.join(RUNTIME_DIR, 'python', 'pythonw.exe')
VENV_PYTHON_EXE = os.path.join(PROGRAM_DIR, '.venv', 'Scripts', 'python.exe')
EXISTING_PYTHON_PATH = os.path.join(PROGRAM_DIR, 'existing_python.txt')  # made by 'setup_env.py' if used
BUILD_INFO_PATH = os.path.join(RUNTIME_DIR, 'build_info.json')
LOCK_PATH = os.path.join(PROGRAM_DIR, 'task.lock')           # held locked while the task runs
STOP_PATH = os.path.join(PROGRAM_DIR, 'task.stop')           # created to ask the task to stop
LOG_PATH = os.path.join(PROGRAM_DIR, 'task.log')
PROCESSES_PATH = os.path.join(PROGRAM_DIR, 'task_processes.json')  # server processes, for showing the status
CONSOLE_PATH = os.path.join(PROGRAM_DIR, 'task_console.log')
FIREWALL_MARKER_PATH = os.path.join(PROGRAM_DIR, 'firewall_rule.txt')
LOGON_MARKER_PATH = os.path.join(PROGRAM_DIR, 'logon_right.txt')  # exists if the logon right was granted

STATUS_RUNNING, STATUS_REGISTERED, STATUS_OUTDATED, STATUS_NONE = 0, 1, 2, 3
ADMIN_ACTIONS = ('register', 'unregister', 'firewall-add', 'firewall-delete')
EXIT_LOGON_GRANTED = 10             # actions succeeded and the logon right was granted
BATCH_LOGON_RIGHT = 'SeBatchLogonRight'  # "Log on as a batch job"; needed to run tasks while not signed in
ADMINISTRATORS_SID = 'S-1-5-32-544'

CTRL_C_EVENT, CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT = 0, 2, 5, 6

BOOT_QUERY = "*[System[Provider[@Name='Microsoft-Windows-Kernel-Boot'] and (EventID=27)]{}]"
FAST_STARTUP_DATA = " and EventData[Data[@Name='BootType']='1']"

TASK_XML = '''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{description}</Description></RegistrationInfo>
  <Triggers>
    <BootTrigger><Enabled>true</Enabled><Delay>{delay}</Delay></BootTrigger>
    <EventTrigger><Enabled>true</Enabled><Subscription>{subscription}</Subscription><Delay>{delay}</Delay></EventTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>{user_sid}</UserId><LogonType>S4U</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>4</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>{command}</Command><Arguments>{arguments}</Arguments><WorkingDirectory>{work_dir}</WorkingDirectory></Exec></Actions>
</Task>'''


class TaskError(Exception):
    pass


#
# Messages and commands
#

class Reporter:
    '''Shows results in a message box, or as text if quiet.'''
    on_top = False  # set after asking for administrator approval, as windows shown then can end up behind others

    def __init__(self, quiet):
        self.quiet = quiet

    def show(self, text, error=False):
        if self.quiet:
            if sys.stdout:
                print(text, flush=True)
        else:
            flags = (0x10 if error else 0x40) | 0x10000  # error or information icon; to foreground
            ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags | (0x40000 if self.on_top else 0))


def server_python():
    '''(path, base path) of the Python used by the server; these differ for a virtual environment.'''
    try:
        with open(EXISTING_PYTHON_PATH, encoding='utf-8-sig') as f:
            python_exe, base_exe = f.read().splitlines()[:2]
        return python_exe, base_exe
    except (OSError, ValueError):
        return VENV_PYTHON_EXE, PYTHON_EXE


def check_server_python():
    python_exe = server_python()[0]
    if not os.path.exists(python_exe):
        raise TaskError('The Python used by the server was not found:\n{}\n\nTo fix this, run the RotorHazard setup program '
                        'again.'.format(python_exe))
    return python_exe


def run_with_window(text, func):
    '''Runs a function while showing a small window with a moving progress bar; returns the function's result.'''
    user32, gdi32, kernel32 = ctypes.WinDLL('user32'), ctypes.WinDLL('gdi32'), ctypes.WinDLL('kernel32')
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    gdi32.CreateFontW.restype = wintypes.HANDLE
    kernel32.LoadLibraryW('comctl32.dll')  # provides the progress bar
    user32.SetProcessDPIAware()
    scale = user32.GetDpiForSystem() / 96.0
    width, height = int(380 * scale), int(130 * scale)
    left, top = (user32.GetSystemMetrics(0) - width) // 2, (user32.GetSystemMetrics(1) - height) // 2
    window = user32.CreateWindowExW(0x8 if Reporter.on_top else 0, '#32770', TITLE, 0x90C00000, left, top, width, height, None, None, None, None)
    label = user32.CreateWindowExW(0, 'STATIC', text, 0x50000001, 0, int(18 * scale), width - int(16 * scale),
                                   int(24 * scale), window, None, None, None)
    progress = user32.CreateWindowExW(0, 'msctls_progress32', None, 0x50000008, int(30 * scale), int(52 * scale),
                                      width - int(76 * scale), int(16 * scale), window, None, None, None)
    font = gdi32.CreateFontW(int(-13 * scale), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, 'Segoe UI')
    user32.SendMessageW(label, 0x30, font, 1)  # WM_SETFONT
    user32.SendMessageW(progress, 0x40A, 1, 30)  # PBM_SETMARQUEE
    user32.SetForegroundWindow(wintypes.HWND(window))
    results = {}

    def work():
        try:
            results['value'] = func()
        except Exception as ex:
            results['error'] = ex

    thread = threading.Thread(target=work)
    thread.start()
    message = wintypes.MSG()
    while thread.is_alive():
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        thread.join(0.02)
    user32.DestroyWindow(window)
    if 'error' in results:
        raise results['error']
    return results['value']


def run_hidden(cmd, input_text=None):
    '''Runs a command without a window; returns (exit code, output).'''
    result = subprocess.run(cmd, input=input_text.encode('utf-8') if input_text else None, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, check=False, creationflags=CREATE_NO_WINDOW,
                            **({} if input_text else {'stdin': subprocess.DEVNULL}))
    return result.returncode, result.stdout.decode('utf-8', 'replace').strip()


def system_exe(*names):
    return os.path.join(os.environ['SystemRoot'], 'System32', *names)


def current_user_sid():
    _code, output = run_hidden([system_exe('whoami.exe'), '/user', '/fo', 'csv', '/nh'])
    match = re.search(r'S-1-[\d-]+', output)
    if not match:
        raise TaskError('Unable to identify the current user')
    return match.group(0)


def is_user_administrator():
    '''Whether the current user is in the Administrators group, even if not running with administrator rights.'''
    _code, output = run_hidden([system_exe('whoami.exe'), '/groups', '/fo', 'csv', '/nh'])
    return '"{}"'.format(ADMINISTRATORS_SID) in output


#
# Logon right
#

class LsaUnicodeString(ctypes.Structure):
    _fields_ = [('Length', wintypes.USHORT), ('MaximumLength', wintypes.USHORT), ('Buffer', wintypes.LPWSTR)]


class LsaObjectAttributes(ctypes.Structure):
    _fields_ = [('Length', wintypes.ULONG), ('RootDirectory', wintypes.HANDLE), ('ObjectName', ctypes.c_void_p),
                ('Attributes', wintypes.ULONG), ('SecurityDescriptor', ctypes.c_void_p),
                ('SecurityQualityOfService', ctypes.c_void_p)]


class UserRights:
    '''The rights given directly to a user in the PC's security policy.'''
    def __init__(self, user_sid, access=0x811):  # view policy, create account, look up names
        self.advapi32 = ctypes.WinDLL('advapi32')
        self.sid = ctypes.c_void_p()
        self.advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        if not self.advapi32.ConvertStringSidToSidW(user_sid, ctypes.byref(self.sid)):
            raise TaskError('Invalid user ID: ' + user_sid)
        self.policy = ctypes.c_void_p()
        attributes = LsaObjectAttributes(Length=ctypes.sizeof(LsaObjectAttributes))
        self.check(self.advapi32.LsaOpenPolicy(None, ctypes.byref(attributes), access, ctypes.byref(self.policy)))

    def check(self, status):
        if status != 0:
            code = self.advapi32.LsaNtStatusToWinError(ctypes.c_long(status))
            raise TaskError('Unable to access user rights: ' + ctypes.FormatError(code))

    @staticmethod
    def lsa_string(text):
        return LsaUnicodeString(len(text) * 2, (len(text) + 1) * 2, text)

    def get_all(self):
        rights, count = ctypes.POINTER(LsaUnicodeString)(), wintypes.ULONG()
        status = self.advapi32.LsaEnumerateAccountRights(self.policy, self.sid, ctypes.byref(rights), ctypes.byref(count))
        if ctypes.c_ulong(status).value == 0xC0000034:  # user has no rights of its own
            return []
        self.check(status)
        names = [rights[idx].Buffer[:rights[idx].Length // 2] for idx in range(count.value)]
        self.advapi32.LsaFreeMemory(rights)
        return names

    def add(self, right):
        self.check(self.advapi32.LsaAddAccountRights(self.policy, self.sid, ctypes.byref(self.lsa_string(right)), 1))

    def remove(self, right):
        self.check(self.advapi32.LsaRemoveAccountRights(self.policy, self.sid, 0, ctypes.byref(self.lsa_string(right)), 1))


#
# Scheduled task and firewall rule
#

def task_xml(user_sid):
    query = BOOT_QUERY.format(FAST_STARTUP_DATA)
    subscription = '<QueryList><Query Id="0" Path="System"><Select Path="System">{}</Select></Query></QueryList>'.format(query)
    return TASK_XML.format(
        description='Runs the RotorHazard server when the PC is powered on (revision {})'.format(TASK_REVISION),
        delay=START_DELAY, subscription=escape(subscription), user_sid=escape(user_sid), command=escape(PYTHON_EXE),
        arguments=escape('"{}" run'.format(os.path.abspath(__file__))), work_dir=escape(PROGRAM_DIR))


def register_script(user_sid):
    '''PowerShell commands to register the task, letting the user start it without administrator approval.'''
    if not re.fullmatch(r'S-1-[\d-]+', user_sid):
        raise TaskError('Invalid user ID: ' + user_sid)
    xml_data = base64.b64encode(task_xml(user_sid).encode('utf-8')).decode()
    return '\n'.join((
        "$ErrorActionPreference = 'Stop'",
        "$xml = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{}'))".format(xml_data),
        '$service = New-Object -ComObject Schedule.Service',
        '$service.Connect()',
        "$null = $service.GetFolder('\\').RegisterTask('{}', $xml, 6, $null, $null, 2, "
        "'D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;GRGX;;;{})')".format(TASK_NAME, user_sid),
        "Write-Output 'TASK-REGISTERED'", ''))


def firewall_commands(action):
    netsh = [system_exe('netsh.exe'), 'advfirewall', 'firewall']
    commands = [netsh + ['delete', 'rule', 'name=' + FIREWALL_RULE]]
    if action == 'firewall-add':
        commands.append(netsh + ['add', 'rule', 'name=' + FIREWALL_RULE, 'dir=in', 'action=allow', 'protocol=TCP',
                                 'profile=private,domain', 'program=' + server_python()[1]])
    return commands


def do_admin_action(action, user_sid, logon_right=False):
    '''Does an action that needs administrator rights, giving the user the logon right (or, for 'unregister', taking
       it back) if 'logon_right' is set; returns whether it was given.'''
    granted = False
    if action == 'register' and logon_right:
        rights = UserRights(user_sid)
        if BATCH_LOGON_RIGHT not in rights.get_all():
            rights.add(BATCH_LOGON_RIGHT)
            granted = True
    if action == 'register':
        _code, output = run_hidden([system_exe('WindowsPowerShell', 'v1.0', 'powershell.exe'), '-NoProfile',
                                    '-NonInteractive', '-Command', '-'], register_script(user_sid))
        if 'TASK-REGISTERED' not in output:
            raise TaskError('Unable to add the task:\n' + output)
    elif action == 'unregister':
        if task_revision() is not None:
            code, output = run_hidden([system_exe('schtasks.exe'), '/delete', '/tn', TASK_NAME, '/f'])
            if code != 0:
                raise TaskError('Unable to remove the task:\n' + output)
        if logon_right:
            UserRights(user_sid).remove(BATCH_LOGON_RIGHT)
    else:
        for cmd in firewall_commands(action):  # deleting fails if there is no such rule, which is fine
            code, output = run_hidden(cmd)
        if action == 'firewall-add' and code != 0:
            raise TaskError('Unable to add the firewall rule:\n' + output)
    return granted


class ShellExecuteInfo(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('fMask', wintypes.ULONG), ('hwnd', wintypes.HWND),
                ('lpVerb', wintypes.LPCWSTR), ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
                ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', wintypes.HINSTANCE),
                ('lpIDList', ctypes.c_void_p), ('lpClass', wintypes.LPCWSTR), ('hkeyClass', wintypes.HKEY),
                ('dwHotKey', wintypes.DWORD), ('hIcon', wintypes.HANDLE), ('hProcess', wintypes.HANDLE)]


def run_elevated(params):
    '''Runs this script with administrator rights; returns its exit code, or None if not approved.'''
    Reporter.on_top = True
    exec_info = ShellExecuteInfo(fMask=0x40, lpVerb='runas', lpFile=PYTHONW_EXE,  # 0x40: provide process handle
                                 lpParameters=subprocess.list2cmdline([os.path.abspath(__file__), *params]),
                                 lpDirectory=PROGRAM_DIR, nShow=0)
    exec_info.cbSize = ctypes.sizeof(exec_info)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(exec_info)) or not exec_info.hProcess:
        return None
    kernel32 = ctypes.windll.kernel32
    handle = wintypes.HANDLE(exec_info.hProcess)
    kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
    exit_code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
    kernel32.CloseHandle(handle)
    return exit_code.value


def do_admin_actions(actions, user_sid, logon_right):
    '''Does the actions with the administrator rights already held; returns whether the logon right was given.'''
    return any([do_admin_action(action, user_sid, logon_right) for action in actions])


def not_approved_text(actions):
    if 'register' in actions:
        return ('The background task was not added, because it needs an administrator\'s approval.\n\n'
                'You can still run the server with "Run RotorHazard Server (application)". To add the task later, '
                'use "Register RotorHazard Server Task".')
    if 'firewall-add' in actions:
        return ('The firewall rule was not added, because it needs an administrator\'s approval. Other devices may '
                'not be able to connect to the server.\n\nTo add it later, run the RotorHazard setup program again.')
    return 'This needs an administrator\'s approval, so nothing was changed.'


def do_actions(actions, quiet=False):
    '''Does the actions, asking for administrator approval if needed.'''
    user_sid = current_user_sid()
    if 'register' in actions:
        logon_right = not is_user_administrator()
    else:
        logon_right = 'unregister' in actions and os.path.exists(LOGON_MARKER_PATH)
    if ctypes.windll.shell32.IsUserAnAdmin():
        granted = do_admin_actions(actions, user_sid, logon_right)
    else:
        exit_code = run_elevated(['admin', *actions, '--elevated', '--user-sid', user_sid,
                                  *(['--logon-right'] if logon_right else []), *(['--quiet'] if quiet else [])])
        if exit_code is None:
            raise TaskError(not_approved_text(actions))
        if exit_code not in (0, EXIT_LOGON_GRANTED):  # the error was shown by the elevated process
            raise TaskError('The change was not completed.')
        granted = exit_code == EXIT_LOGON_GRANTED
    if granted:
        with open(LOGON_MARKER_PATH, 'w') as f:
            f.write('{} granted to {}\n'.format(BATCH_LOGON_RIGHT, user_sid))
    if 'firewall-add' in actions:
        with open(FIREWALL_MARKER_PATH, 'w', encoding='utf-8') as f:
            f.write('{}\n{}\n'.format(FIREWALL_RULE, server_python()[1]))
    for action, path in (('unregister', LOGON_MARKER_PATH), ('firewall-delete', FIREWALL_MARKER_PATH)):
        if action in actions and os.path.exists(path):
            os.remove(path)


def is_firewall_rule_outdated():
    try:
        with open(FIREWALL_MARKER_PATH, encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError:
        return False
    rule_exe = lines[1] if len(lines) > 1 else PYTHON_EXE
    return os.path.normcase(rule_exe) != os.path.normcase(server_python()[1])


def task_revision():
    '''Revision of the registered task, 0 if it is not for this installation, or None if there is no task.'''
    code, output = run_hidden([system_exe('schtasks.exe'), '/query', '/tn', TASK_NAME, '/xml'])
    if code != 0:
        return None
    match = re.search(r'\(revision (\d+)\)', output)
    same_program = escape(os.path.abspath(__file__)).lower() in output.lower()
    return int(match.group(1)) if match and same_program else 0


#
# Task state
#

def open_lock():
    '''Locks the task's lock file; returns the open file, or None if the task is running.'''
    lock_file = open(LOCK_PATH, 'a+')
    try:
        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        return lock_file
    except OSError:
        lock_file.close()
        return None


def is_task_running():
    if not os.path.exists(LOCK_PATH):
        return False
    lock_file = open_lock()
    if lock_file:
        lock_file.close()
    return not lock_file


def read_data_dir():
    '''Data directory used by the server.'''
    with open(os.path.join(SERVER_DIR, 'datapath.ini')) as f:
        return os.path.expanduser(f.readline().strip())


def read_port():
    '''Port in the server's configuration.'''
    try:
        with open(os.path.join(read_data_dir(), 'config.json'), encoding='utf-8') as f:
            return int(json.load(f)['GENERAL']['HTTP_PORT'])
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_PORT


def is_port_used(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=1):
            return True
    except OSError:
        return False


def wait_until(check_fn, timeout_secs):
    end_time = time.monotonic() + timeout_secs
    while not check_fn():
        if time.monotonic() > end_time:
            return False
        time.sleep(0.25)
    return True


def start_task():
    '''Starts the task; returns text to show, if any.'''
    if is_task_running():
        return 'The task is already running.'
    if task_revision() is None:
        raise TaskError('The task is not registered.\n\nUse "Register RotorHazard Server Task" first.')
    check_server_python()
    port = read_port()
    if is_port_used(port):
        raise TaskError('Port {} is already in use, so the task was not started.\n\n'
                           'If the RotorHazard server is running as an application, close its window first.'.format(port))
    code, output = run_hidden([system_exe('schtasks.exe'), '/run', '/tn', TASK_NAME])
    if code != 0:
        raise TaskError('Unable to start the task:\n' + output)
    if not wait_until(lambda: is_task_running() and is_port_used(read_port()), 45):
        raise TaskError('The task did not start properly. Details may be in these files:\n\n{}\n{}'.format(
            LOG_PATH, CONSOLE_PATH))
    return None


def stop_task():
    '''Stops the task; returns text to show, if any.'''
    if not is_task_running():
        return 'The task is not running.'
    with open(STOP_PATH, 'w'):
        pass
    if not wait_until(lambda: not is_task_running(), CLEAN_STOP_SECS + 15):
        raise TaskError('The task did not stop.')
    return None


#
# Status window
#

class TaskDialogButton(ctypes.Structure):
    _pack_ = 1
    _fields_ = [('nButtonID', ctypes.c_int), ('pszButtonText', wintypes.LPCWSTR)]


DIALOG_CALLBACK_TYPE = ctypes.WINFUNCTYPE(ctypes.c_long, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                          ctypes.c_ssize_t)


class TaskDialogConfig(ctypes.Structure):
    _pack_ = 1
    _fields_ = [('cbSize', wintypes.UINT), ('hwndParent', wintypes.HWND), ('hInstance', wintypes.HINSTANCE),
                ('dwFlags', ctypes.c_int), ('dwCommonButtons', ctypes.c_int), ('pszWindowTitle', wintypes.LPCWSTR),
                ('pszMainIcon', ctypes.c_void_p), ('pszMainInstruction', wintypes.LPCWSTR),
                ('pszContent', wintypes.LPCWSTR), ('cButtons', wintypes.UINT),
                ('pButtons', ctypes.POINTER(TaskDialogButton)), ('nDefaultButton', ctypes.c_int),
                ('cRadioButtons', wintypes.UINT), ('pRadioButtons', ctypes.c_void_p), ('nDefaultRadioButton', ctypes.c_int),
                ('pszVerificationText', wintypes.LPCWSTR), ('pszExpandedInformation', wintypes.LPCWSTR),
                ('pszExpandedControlText', wintypes.LPCWSTR), ('pszCollapsedControlText', wintypes.LPCWSTR),
                ('pszFooterIcon', ctypes.c_void_p), ('pszFooter', wintypes.LPCWSTR), ('pfCallback', DIALOG_CALLBACK_TYPE),
                ('lpCallbackData', ctypes.c_ssize_t), ('cxWidth', wintypes.UINT)]


def copy_text(window, text):
    '''Puts text on the clipboard; returns whether it worked.'''
    user32, kernel32 = ctypes.WinDLL('user32'), ctypes.WinDLL('kernel32')
    kernel32.GlobalAlloc.restype = kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.argtypes = kernel32.GlobalUnlock.argtypes = kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    data = text.replace('\n', '\r\n').encode('utf-16-le') + b'\0\0'
    if not wait_until(lambda: user32.OpenClipboard(window), 1):  # another program may be using it
        return False
    try:
        user32.EmptyClipboard()
        memory = kernel32.GlobalAlloc(0x2, len(data))  # GMEM_MOVEABLE
        ctypes.memmove(kernel32.GlobalLock(memory), data, len(data))
        kernel32.GlobalUnlock(memory)
        if user32.SetClipboardData(13, memory):  # CF_UNICODETEXT; Windows then owns the memory
            return True
        kernel32.GlobalFree(memory)
        return False
    finally:
        user32.CloseClipboard()


def show_status_window(heading, text):
    '''Shows the status in a window with a button for copying the text.'''
    copy_id, copy_label, copied_label = 100, 'Copy Text', 'Copied'
    user32 = ctypes.WinDLL('user32')
    user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    child_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumChildWindows.argtypes = [wintypes.HWND, child_type, wintypes.LPARAM]

    def relabel(child, _param):
        label = ctypes.create_unicode_buffer(50)
        user32.GetWindowTextW(wintypes.HWND(child), label, len(label))
        if label.value == copy_label:
            user32.SetWindowTextW(child, copied_label)
        return True

    def on_event(window, event, button_id, _lparam, _data):
        if event == 2 and button_id == copy_id:  # TDN_BUTTON_CLICKED
            if copy_text(window, heading + '\n\n' + text):
                user32.EnumChildWindows(window, child_type(relabel), 0)
            return 1  # keeps the window open
        return 0

    user32.SetProcessDPIAware()
    callback = DIALOG_CALLBACK_TYPE(on_event)
    buttons = (TaskDialogButton * 1)(TaskDialogButton(copy_id, copy_label))
    config = TaskDialogConfig(dwFlags=0x01000008, dwCommonButtons=1,  # size to content, allow Esc; OK button
                              pszWindowTitle=STATUS_TITLE, pszMainIcon=0xFFFD,  # information icon
                              pszMainInstruction=heading, pszContent=text, cButtons=1, pButtons=buttons,
                              nDefaultButton=1, pfCallback=callback)
    config.cbSize = ctypes.sizeof(config)
    ctypes.OleDLL('comctl32').TaskDialogIndirect(ctypes.byref(config), None, None, None)


#
# Server status
#

class TcpRow(ctypes.Structure):
    _fields_ = [('state', wintypes.DWORD), ('local_addr', wintypes.DWORD), ('local_port', wintypes.DWORD),
                ('remote_addr', wintypes.DWORD), ('remote_port', wintypes.DWORD), ('pid', wintypes.DWORD)]


def port_owners():
    '''Process IDs of the programs accepting connections, by port.'''
    size = wintypes.DWORD(0)
    get_table = ctypes.WinDLL('iphlpapi').GetExtendedTcpTable
    while True:
        table = ctypes.create_string_buffer(max(size.value, 4))
        result = get_table(table, ctypes.byref(size), False, 2, 3, 0)  # AF_INET, TCP_TABLE_OWNER_PID_LISTENER
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
    if result != 0:
        raise ctypes.WinError(result)
    count = wintypes.DWORD.from_buffer(table).value
    return {socket.ntohs(row.local_port & 0xFFFF): row.pid for row in (TcpRow * count).from_buffer(table, 4)}


def process_info(pid):
    '''Program path and start time (seconds since 1970) of a process; None for each if not available.'''
    kernel32 = ctypes.WinDLL('kernel32')
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(kernel32.OpenProcess(0x1000, False, pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None, None
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        times = (ctypes.c_uint64 * 4)()
        refs = [ctypes.byref(times, 8 * num) for num in range(4)]
        has_path = kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
        has_times = kernel32.GetProcessTimes(handle, *refs)
        return path.value if has_path else None, times[0] / 1e7 - 11644473600 if has_times else None
    finally:
        kernel32.CloseHandle(handle)


def is_same_file(path1, path2):
    try:
        return bool(path1) and os.path.samefile(path1, path2)
    except OSError:
        return False


def is_server_process_running():
    '''Whether the server's Python launcher is running; Windows does not allow writing to a program in use.'''
    python_exe, base_exe = server_python()
    if is_same_file(python_exe, base_exe):  # not a virtual environment, so may be running something else
        return False
    try:
        with open(python_exe, 'r+b'):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def read_task_processes():
    '''Start times of the server processes run by the task, by process ID.'''
    try:
        with open(PROCESSES_PATH, encoding='utf-8') as f:
            return {int(pid): start_time for pid, start_time in json.load(f).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def find_server(task_running):
    '''Port, process ID and start time (None if unknown) of the server, or None if it is not accepting connections.'''
    owners = port_owners()
    config_port = read_port()
    task_processes = read_task_processes() if task_running else {}
    base_exe = server_python()[1]
    for port in sorted(owners, key=lambda num: (num != config_port, num)):
        pid = owners[port]
        if pid in task_processes:
            return port, pid, task_processes[pid]
        path, start_time = process_info(pid)
        # details are not available for processes run by the task or by an administrator
        # a Python from an earlier setup may also be running other programs
        if (is_same_file(path, base_exe) and (port == config_port or base_exe == PYTHON_EXE)) or \
                (path is None and port == config_port and is_server_process_running()):
            return port, pid, start_time
    return None


def network_address():
    '''Address of this PC on its network, or None.'''
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('192.0.2.1', 9))  # only selects a network interface; nothing is sent
            return sock.getsockname()[0]
    except OSError:
        return None


def start_time_text(start_time):
    mins = max(0, int(time.time() - start_time)) // 60
    parts = [(mins // 1440, 'day'), (mins // 60 % 24, 'hour'), (mins % 60, 'minute')]
    ago = ' '.join('{} {}{}'.format(num, name, '' if num == 1 else 's') for num, name in parts if num)
    when = time.localtime(start_time)
    return '{} {}, {}:{:02d} {} ({})'.format(time.strftime('%b', when), when.tm_mday, when.tm_hour % 12 or 12, when.tm_min,
                                             'AM' if when.tm_hour < 12 else 'PM', ago + ' ago' if ago else 'just now')


def server_status():
    '''Heading and text describing the server.'''
    task_running = is_task_running()
    server = find_server(task_running)
    heading = 'RotorHazard Server is '
    details = []
    if server:
        port, pid, start_time = server
        heading += 'running, as ' + ('a background task' if task_running else 'an application')
        details.append(('PID', pid))
        if start_time:
            details.append(('Started', start_time_text(start_time)))
        details.append(('Address', 'http://localhost:{}'.format(port)))
        address = network_address()
        if address:
            details.append(('Network address', 'http://{}:{}'.format(address, port)))
    else:
        port = read_port()
        pid = port_owners().get(port)
        if pid is not None:
            heading += 'not running'
            name = 'System' if pid == 4 else os.path.basename(process_info(pid)[0] or 'another program')
            details.append(('Problem', 'Port {} is in use by {} (PID {})'.format(port, name, pid)))
        else:
            heading += 'starting' if task_running or is_server_process_running() else 'not running'
    try:
        with open(BUILD_INFO_PATH, encoding='utf-8') as f:
            version = json.load(f)['version']
    except (OSError, ValueError, KeyError):
        version = 'unknown'
    try:
        data_dir = read_data_dir()
    except (OSError, ValueError):
        data_dir = 'unknown'
    revision = task_revision()
    details.insert(0, ('Version', version))
    if os.path.exists(EXISTING_PYTHON_PATH):
        details.append(('Python', server_python()[0]))
    details += [('Background task', 'Not registered' if revision is None else
                 'Registered for a different installation' if revision == 0 else
                 'Registered; runs when this PC is powered on'),
                ('Program folder', PROGRAM_DIR), ('Data folder', data_dir)]
    return heading, '\n'.join('{}: {}'.format(*item) for item in details)


#
# Running the server
#

class BasicLimitInfo(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]


class ExtendedLimitInfo(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', BasicLimitInfo), ('IoInfo', ctypes.c_uint64 * 6),
                ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]


class ProcessIdList(ctypes.Structure):
    _fields_ = [('NumberOfAssignedProcesses', wintypes.DWORD), ('NumberOfProcessIdsInList', wintypes.DWORD),
                ('ProcessIdList', ctypes.c_size_t * 500)]


class ServerJob:
    '''Windows job object holding this process and all server processes; they are ended when this process ends.'''
    def __init__(self):
        self.kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.job = wintypes.HANDLE(self.kernel32.CreateJobObjectW(None, None))
        limits = ExtendedLimitInfo()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel32.SetInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or \
                not self.kernel32.AssignProcessToJobObject(self.job, wintypes.HANDLE(self.kernel32.GetCurrentProcess())):
            raise ctypes.WinError(ctypes.get_last_error())

    def server_pids(self):
        '''IDs of the Python processes started for the server.'''
        id_list = ProcessIdList()
        if not self.kernel32.QueryInformationJobObject(self.job, 3, ctypes.byref(id_list), ctypes.sizeof(id_list), None):
            raise ctypes.WinError(ctypes.get_last_error())
        pids = id_list.ProcessIdList[:id_list.NumberOfProcessIdsInList]
        return [pid for pid in pids if pid != os.getpid() and self.is_python(pid)]

    def is_python(self, pid):
        handle = self.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            path = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(path))
            return bool(self.kernel32.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, path, ctypes.byref(size))) \
                and os.path.basename(path.value).lower() == 'python.exe'
        finally:
            self.kernel32.CloseHandle(wintypes.HANDLE(handle))

    def end_server(self):
        '''Has the server shut itself down, as Ctrl-C does, or ends it if it takes too long; returns whether it was clean.'''
        self.kernel32.GenerateConsoleCtrlEvent(CTRL_C_EVENT, 0)  # goes to all processes sharing this console
        if wait_until(lambda: not self.server_pids(), CLEAN_STOP_SECS):
            return True
        for pid in self.server_pids():
            handle = self.kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
            if handle:
                self.kernel32.TerminateProcess(wintypes.HANDLE(handle), 1)
                self.kernel32.CloseHandle(wintypes.HANDLE(handle))
        wait_until(lambda: not self.server_pids(), 5)
        return False


def suspended_secs():
    '''Total time the PC has spent asleep or hibernated since it was started.'''
    unbiased = ctypes.c_uint64()
    ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(unbiased))
    ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64
    return ctypes.windll.kernel32.GetTickCount64() / 1000.0 - unbiased.value / 1e7


def last_boot_event():
    '''(record ID, whether Fast Startup) of the latest boot event, or None.'''
    code, output = run_hidden([system_exe('wevtutil.exe'), 'qe', 'System', '/q:' + BOOT_QUERY.format(''), '/c:1',
                               '/rd:true', '/f:xml'])
    record = re.search(r'<EventRecordID>(\d+)<', output)
    boot_type = re.search(r"Name=['\"]BootType['\"]>(\d+)<", output)
    if code != 0 or not record or not boot_type:
        return None
    return int(record.group(1)), boot_type.group(1) == '1'


class TaskRunner:
    '''Starts the server and watches over it until it ends or is asked to stop.'''
    def __init__(self):
        self.job = None
        self.saved_pids = None
        self.stop_reason = None                 # why the server is to be stopped
        self.wake_event = threading.Event()     # set to have 'run' check for a stop right away
        self.ended_event = threading.Event()
        self.suspend_secs = suspended_secs()
        self.boot_event = last_boot_event()

    def log(self, text):
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write('{}  {}\n'.format(time.strftime('%Y-%m-%d %H:%M:%S'), text))

    def setup_console(self):
        '''Makes sure there is a console to share with the server, and gets told of Ctrl-C and PC shutdown.'''
        kernel32 = ctypes.WinDLL('kernel32')
        if not kernel32.GetConsoleCP():
            kernel32.AllocConsole()
        kernel32.SetConsoleCtrlHandler(None, False)  # undo any inherited ignoring of Ctrl-C, for the server
        kernel32.SetProcessShutdownParameters(0x3FF, 0)  # get told of a PC shutdown before the server process
        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
        self.console_handler = handler_type(self.on_console_event)  # kept, as Windows refers to it
        kernel32.SetConsoleCtrlHandler(self.console_handler, True)

    def on_console_event(self, event):
        '''Called by Windows, in a separate thread; the process is ended after this returns for a PC shutdown.'''
        if event in (CTRL_SHUTDOWN_EVENT, CTRL_CLOSE_EVENT):
            self.stop_reason = 'PC is shutting down' if event == CTRL_SHUTDOWN_EVENT else 'Console was closed'
            self.wake_event.set()
            self.ended_event.wait(CLEAN_STOP_SECS + 5)
        return True

    def start_server(self):
        env = {key: val for key, val in os.environ.items() if not key.upper().startswith('PYTHON')}
        env['PYTHONIOENCODING'] = 'utf-8'
        env['RH_SHOW_SHUTDOWN_BUTTONS'] = '1'  # server enables the buttons if the user has not set the option
        with open(CONSOLE_PATH, 'wb') as console_file:
            subprocess.Popen([check_server_python(), 'server.py'], cwd=SERVER_DIR, env=env, stdin=subprocess.DEVNULL,
                             stdout=console_file, stderr=subprocess.STDOUT)
        self.log('Server started')

    def save_processes(self, pids):
        '''Saves the IDs and start times of the server processes, if changed, as other programs cannot look them up.'''
        if pids != self.saved_pids:
            try:
                with open(PROCESSES_PATH, 'w', encoding='utf-8') as f:
                    json.dump({pid: process_info(pid)[1] for pid in pids}, f)
                self.saved_pids = pids
            except OSError:
                pass  # tried again on the next check

    def stop_server(self, reason):
        self.log('{}; stopping server'.format(reason))
        self.log('Server shut down cleanly' if self.job.end_server() else 'Server did not respond and was ended')

    def resumed_by_fast_startup(self):
        '''Whether the PC was powered on with Fast Startup, which continues this process from before.'''
        now_secs = suspended_secs()
        if now_secs - self.suspend_secs < SUSPEND_MIN_SECS:
            return False
        self.suspend_secs = now_secs
        time.sleep(10)  # allow time for the boot event to be logged and USB nodes to be ready
        prev_event = self.boot_event
        self.boot_event = last_boot_event()
        self.log('PC resumed; latest boot event {}'.format(self.boot_event))
        return bool(self.boot_event and self.boot_event != prev_event and self.boot_event[1])

    def run(self):
        lock_file = open_lock()
        if not lock_file:
            return 1
        with open(LOG_PATH, 'w', encoding='utf-8'):
            pass
        try:
            if os.path.exists(STOP_PATH):
                os.remove(STOP_PATH)
            self.log('Task started')
            self.setup_console()
            self.job = ServerJob()
            self.start_server()
            idle_polls = 0
            while idle_polls < 2:  # the server may be between processes when restarting itself
                self.wake_event.wait(POLL_SECS)
                if os.path.exists(STOP_PATH):
                    self.stop_reason = 'Stop was requested'
                    os.remove(STOP_PATH)
                if self.stop_reason:
                    self.stop_server(self.stop_reason)
                    break
                if self.resumed_by_fast_startup():
                    self.stop_server('Restarting after Fast Startup')
                    self.start_server()
                pids = self.job.server_pids()
                self.save_processes(pids)
                idle_polls = idle_polls + 1 if not pids else 0
            else:
                self.log('Server has ended')
        except Exception as ex:
            self.log('ERROR: {!r}'.format(ex))
            return 1
        finally:
            self.log('Task ended')
            self.ended_event.set()
        return 0


def run_app(server_args):
    '''Runs the server in this console window; returns its exit code.'''
    try:
        python_exe = check_server_python()
    except TaskError as ex:
        print(ex, flush=True)
        return 1
    signal.signal(signal.SIGINT, lambda *_args: None)  # Ctrl-C is for the server, which shares the console
    return subprocess.run([python_exe, 'server.py', *server_args], cwd=SERVER_DIR, check=False).returncode


def main():
    if sys.argv[1:2] == ['run-app']:
        return run_app(sys.argv[2:])
    parser = argparse.ArgumentParser(description='Run the installed RotorHazard server in the background.')
    parser.add_argument('command', choices=('register', 'unregister', 'start', 'stop', 'status', 'show-status',
                                            'check-app', 'check-rule', 'admin', 'run'))
    parser.add_argument('actions', nargs='*', help='for "admin": ' + ', '.join(ADMIN_ACTIONS))
    parser.add_argument('--quiet', action='store_true', help='show results as text instead of in a message box')
    parser.add_argument('--user-sid', help=argparse.SUPPRESS)
    parser.add_argument('--logon-right', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--elevated', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.actions and (args.command != 'admin' or not set(args.actions) <= set(ADMIN_ACTIONS)):
        parser.error('invalid actions')
    reporter = Reporter(args.quiet)
    Reporter.on_top = args.elevated

    def run_step(text, func):
        return func() if args.quiet else run_with_window(text, func)

    try:
        if args.command == 'run':
            return TaskRunner().run()
        if args.command == 'status':
            revision = task_revision()
            if is_task_running():
                return STATUS_RUNNING if revision in (TASK_REVISION, None) else STATUS_OUTDATED
            return STATUS_NONE if revision is None else STATUS_REGISTERED if revision == TASK_REVISION else STATUS_OUTDATED
        if args.command == 'show-status':
            heading, text = server_status()
            if args.quiet:
                reporter.show(heading + '\n\n' + text)
            else:
                show_status_window(heading, text)
            return 0
        if args.command == 'check-app':
            if is_task_running():
                print('The RotorHazard server is already running as a background task.\n'
                      'To run it as an application instead, use "Stop RotorHazard Server Task" first.', flush=True)
                return 1
            return 0
        if args.command == 'check-rule':
            return 1 if is_firewall_rule_outdated() else 0
        if args.elevated and not ctypes.windll.shell32.IsUserAnAdmin():
            raise TaskError('Administrator rights are needed')
        if args.command == 'admin':
            if args.elevated:
                granted = do_admin_actions(args.actions, args.user_sid or current_user_sid(), args.logon_right)
                return EXIT_LOGON_GRANTED if granted else 0
            do_actions(args.actions, args.quiet)
        elif args.command == 'register':
            do_actions(['register'], args.quiet)
            reporter.show('The task is registered. It will run whenever this PC is powered on.\n\n'
                          'To run it now, use "Start RotorHazard Server Task".')
        elif args.command == 'unregister':
            if task_revision() is None:
                reporter.show('The task is not registered.')
            else:
                do_actions(['unregister'], args.quiet)
                run_step('Stopping the RotorHazard server...', stop_task)
                reporter.show('The task has been removed.')
        else:
            text = run_step('Starting the RotorHazard server...', start_task) if args.command == 'start' \
                else run_step('Stopping the RotorHazard server...', stop_task)
            if text:
                reporter.show(text)
        return 0
    except (TaskError, OSError) as ex:
        reporter.show(str(ex), error=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())

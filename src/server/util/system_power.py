# System shutdown and reboot functions

import logging
import platform
import subprocess
import RHUtils

logger = logging.getLogger(__name__)

CHECK_TIMEOUT_SECS = 5
COMMAND_TIMEOUT_SECS = 15

METHOD_SYSTEMCTL = 'systemctl'  # permission via system login service
METHOD_SUDO = 'sudo'            # permission via 'sudo' without password
METHOD_NONE = 'none'            # no permission detected

Linux_method = None  # result of permission check (None if not checked yet)

def is_windows():
    return platform.system() == "Windows"

def is_linux():
    return platform.system() == "Linux"

# Runs command and returns its output, or None if it fails
def _run_check(args):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=CHECK_TIMEOUT_SECS, check=False)
        return result.stdout.decode('utf-8', 'replace') if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError) as ex:
        logger.debug("Unable to run '{}': {}".format(args[0], ex))
        return None

# Returns True if login service reports that given function ('CanPowerOff' or 'CanReboot') is allowed
def _is_login_service_allowed(func_name):
    reply = _run_check(['busctl', '--system', 'call', 'org.freedesktop.login1', '/org/freedesktop/login1',
                        'org.freedesktop.login1.Manager', func_name])
    return reply is not None and reply.strip() == 's "yes"'

# Returns the method the user has permission for on a Linux system (checked once)
def get_linux_method():
    global Linux_method
    if Linux_method is None:
        if _is_login_service_allowed('CanPowerOff') and _is_login_service_allowed('CanReboot'):
            Linux_method = METHOD_SYSTEMCTL
        elif _run_check(['sudo', '-k', '-n', 'shutdown', '--help']) is not None:  # (only displays help)
            Linux_method = METHOD_SUDO
        else:
            Linux_method = METHOD_NONE
        logger.debug("System shutdown/reboot permission check result: {}".format(Linux_method))
    return Linux_method

# Returns True if shutdown/reboot buttons are shown; default for system is used if option was not set by user
def is_buttons_shown(config):
    value = config.get_item('GENERAL', 'SHOW_SHUTDOWN_BUTTONS')
    if value is not None:
        return bool(value)
    if RHUtils.is_sys_raspberry_pi():
        return True
    return is_linux() and get_linux_method() != METHOD_NONE

# Returns the system command for shutdown (or reboot), or None if it should not be performed
def get_command(config, reboot_flag=False):
    if RHUtils.is_sys_raspberry_pi():  # (not dependent on option, for hardware shutdown button)
        return "sudo -n reboot now" if reboot_flag else "sudo -n shutdown now"
    if not is_buttons_shown(config):
        return None
    if is_windows():
        return "shutdown /r /t 10" if reboot_flag else "shutdown /s /t 10"
    if is_linux():
        if get_linux_method() == METHOD_SYSTEMCTL:
            return "systemctl --no-ask-password reboot" if reboot_flag else "systemctl --no-ask-password poweroff"
        return "sudo -n shutdown -r now" if reboot_flag else "sudo -n shutdown now"
    return None

# Returns True if system reports that shutdown/reboot command is allowed; False if not allowed or unable to check
def is_command_allowed(system_cmd, reboot_flag=False):
    args = system_cmd.split()
    if args[0] == 'systemctl':
        return _is_login_service_allowed('CanReboot' if reboot_flag else 'CanPowerOff')
    if args[0] == 'sudo':  # 'sudo -n shutdown' or 'sudo -n reboot'
        return _run_check(args[:3] + ['--help']) is not None  # (only displays help)
    return False

# Runs shutdown/reboot command; returns None if successful, or error-message string if not
def run_command(system_cmd):
    try:
        proc = subprocess.Popen(system_cmd.split(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        output = proc.communicate(timeout=COMMAND_TIMEOUT_SECS)[0]
    except (OSError, subprocess.SubprocessError) as ex:
        return str(ex)
    if proc.returncode == 0:
        return None
    return output.decode('utf-8', 'replace').strip() or "Command returned code {}".format(proc.returncode)

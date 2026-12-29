'''python -m unittest discover'''
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'server'))

import util.system_power as system_power  #pylint: disable=import-error

class StubConfig:
    def __init__(self, value):
        self.value = value

    def get_item(self, _section, _key):
        return self.value

class SystemPowerTest(unittest.TestCase):

    def setUp(self):
        self.checks = []    # commands run for permission check
        self.replies = {}   # replies for commands (by last argument)
        self.set_system("Linux")
        for patcher in (patch.object(system_power, 'Linux_method', None),
                        patch.object(system_power, '_run_check', self.run_check)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def set_system(self, name, rpi_flag=False):
        for patcher in (patch.object(system_power.platform, 'system', return_value=name),
                        patch.object(system_power.RHUtils, 'is_sys_raspberry_pi', return_value=rpi_flag)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_check(self, args):
        self.checks.append(args)
        return self.replies.get(args[-1])

    def check(self, option, shown, shutdown_cmd, reboot_cmd):
        config = StubConfig(option)
        self.assertIs(system_power.is_buttons_shown(config), shown)
        self.assertEqual(system_power.get_command(config), shutdown_cmd)
        self.assertEqual(system_power.get_command(config, True), reboot_cmd)

    def test_raspberry_pi(self):
        self.set_system("Linux", True)
        for option, shown in ((None, True), (True, True), (False, False)):
            self.check(option, shown, "sudo -n shutdown now", "sudo -n reboot now")
        self.assertEqual(self.checks, [])

    def test_windows(self):
        self.set_system("Windows")
        self.check(None, False, None, None)
        self.check(False, False, None, None)
        self.check(True, True, "shutdown /s /t 10", "shutdown /r /t 10")
        self.assertEqual(self.checks, [])

    def test_linux_login_service(self):
        self.replies = {'CanPowerOff': 's "yes"\n', 'CanReboot': 's "yes"\n'}
        self.check(None, True, "systemctl --no-ask-password poweroff", "systemctl --no-ask-password reboot")
        self.check(False, False, None, None)
        self.assertEqual(len(self.checks), 2)  # (checked once)

    def test_linux_sudo(self):
        self.replies = {'CanPowerOff': 's "challenge"\n', '--help': 'help text'}
        self.check(None, True, "sudo -n shutdown now", "sudo -n shutdown -r now")

    def test_linux_no_permission(self):
        self.replies = {'CanPowerOff': 's "yes"\n', 'CanReboot': 's "no"\n'}
        self.check(None, False, None, None)
        self.check(True, True, "sudo -n shutdown now", "sudo -n shutdown -r now")

    def test_command_allowed(self):
        for cmd, reboot_flag, check_arg, reply in (("systemctl --no-ask-password poweroff", False, 'CanPowerOff', 's "yes"\n'),
                                                   ("systemctl --no-ask-password reboot", True, 'CanReboot', 's "yes"\n'),
                                                   ("sudo -n shutdown -r now", True, '--help', 'help text')):
            self.replies = {}
            self.assertFalse(system_power.is_command_allowed(cmd, reboot_flag))
            self.replies = {check_arg: reply}
            self.assertTrue(system_power.is_command_allowed(cmd, reboot_flag))
        self.assertEqual(self.checks[-1], ['sudo', '-n', 'shutdown', '--help'])
        self.replies = {'CanReboot': 's "challenge"\n'}
        self.assertFalse(system_power.is_command_allowed("systemctl --no-ask-password reboot", True))
        self.assertFalse(system_power.is_command_allowed("shutdown /s /t 10"))

    def test_other_system(self):
        self.set_system("Darwin")
        self.check(None, False, None, None)
        self.check(True, True, None, None)

class RunCheckTest(unittest.TestCase):

    def test_run_check(self):
        self.assertEqual(system_power._run_check([sys.executable, '-c', 'print("ok")']).strip(), 'ok')
        self.assertIsNone(system_power._run_check([sys.executable, '-c', 'raise SystemExit(1)']))
        self.assertIsNone(system_power._run_check(['rh-command-not-present']))

subprocess_popen = subprocess.Popen  # (kept for use while patched)

class RunCommandTest(unittest.TestCase):

    def test_run_command(self):
        with tempfile.TemporaryDirectory() as dir_path:
            for code_str, result in (('print("ok")', None), ('raise SystemExit("not allowed")', 'not allowed'),
                                     ('raise SystemExit(3)', 'Command returned code 3')):
                file_path = os.path.join(dir_path, 'cmd.py')
                with open(file_path, 'w') as file_obj:
                    file_obj.write(code_str)
                with patch.object(system_power.subprocess, 'Popen') as popen:
                    popen.side_effect = lambda args, **kwargs: subprocess_popen([sys.executable, file_path], **kwargs)
                    self.assertEqual(system_power.run_command('cmd'), result)
        self.assertTrue(system_power.run_command('rh-command-not-present'))

if __name__ == '__main__':
    unittest.main()

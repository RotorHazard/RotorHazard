'''python -m unittest discover'''
import json
import os
import sys
import unittest
from unittest import mock

sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'server'))
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'interface'))

import util.esp32_fwupd as esp32_fwupd  #pylint: disable=import-error
from util.esp32_fwupd import Esp32Fwupd, FWUPD_TYPE_ESP32  #pylint: disable=import-error


def make_fwupd(selection=None, port='/dev/serial0', cur_ver_type=(None, None)):
    emitted = []
    calls = []
    race_context = mock.MagicMock()
    fwupd = Esp32Fwupd(race_context, lambda *args: emitted.append(args), lambda s: s, lambda: None,
                       lambda: selection, lambda: port, lambda intf: cur_ver_type, lambda p: None,
                       lambda: calls.append('stop'), lambda p: calls.append('configure'))
    return fwupd, emitted, calls, race_context


class Esp32FwupdTest(unittest.TestCase):
    def test_default_fw_pathname(self):
        path = esp32_fwupd.NODE_ESP32_FW_PATHNAMES['Widscan58']
        self.assertEqual(Esp32Fwupd.default_fw_pathname({'type': FWUPD_TYPE_ESP32}, None), path)
        self.assertIsNone(Esp32Fwupd.default_fw_pathname({'type': 'S32_BPill'}, 'Widscan58'))
        self.assertEqual(Esp32Fwupd.default_fw_pathname(None, 'Widscan58 ESP32-C5'), path)
        self.assertEqual(Esp32Fwupd.default_fw_pathname(None, 'xiaoc5'), path)
        self.assertIsNone(Esp32Fwupd.default_fw_pathname(None, 'STM32F103'))
        self.assertIsNone(Esp32Fwupd.default_fw_pathname(None, None))
        for proctype in ('c5_generic', None):  # (on an Espressif USB port)
            self.assertEqual(Esp32Fwupd.default_fw_pathname(None, proctype, True), path)
        self.assertIsNone(Esp32Fwupd.default_fw_pathname(None, 'c5_generic'))

    def test_find_module_port(self):
        with mock.patch.object(Esp32Fwupd, 'is_module_port', side_effect=lambda p: p == '/dev/serial0'), \
                mock.patch.object(Esp32Fwupd, 'is_assumed_port', return_value=True):
            self.assertEqual(Esp32Fwupd.find_module_port(['/dev/ttyUSB0', '/dev/serial0']), ('/dev/serial0', True))
            self.assertEqual(Esp32Fwupd.find_module_port(['/dev/ttyUSB0']), (None, False))

    def test_handles_src(self):
        fwupd, _emitted, _calls, _rc = make_fwupd(selection={'type': FWUPD_TYPE_ESP32})
        with mock.patch.object(esp32_fwupd.esp32flasher, 'is_erase_src', side_effect=lambda s: s == 'empty.bin'):
            self.assertTrue(fwupd.handles_src('fw.zip'))
            self.assertTrue(fwupd.handles_src('empty.bin'))
            self.assertFalse(fwupd.handles_src('node.bin'))
            fwupd, _emitted, _calls, _rc = make_fwupd(selection={'type': 'S32_BPill'}, cur_ver_type=('1.2', 'STM32F1'))
            self.assertFalse(fwupd.handles_src('empty.bin'))

    def test_run_update_erase(self):
        fwupd, emitted, calls, race_context = make_fwupd(selection={'type': FWUPD_TYPE_ESP32},
                                                         cur_ver_type=('0.9.2', 'Widscan58'))
        with mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=False), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'erase_flash', return_value=True) as erase_mock, \
                mock.patch.object(esp32_fwupd.gevent, 'sleep'), mock.patch.object(esp32_fwupd.gevent, 'idle'):
            fwupd.run_update('empty.bin', False)
        erase_mock.assert_called_once_with('/dev/serial0', mock.ANY, True)
        self.assertEqual(calls, ['stop'])  # (port not added to configuration for an erase)
        race_context.interface.close_fwupd_serial_port.assert_called_once_with()
        race_context.serverstate.set_restart_required.assert_called_once_with(1.0)
        self.assertEqual(emitted[0][0], 'upd_messages_init')
        self.assertIn(('upd_messages_append', '\nNode flash erase succeeded'), emitted)
        self.assertEqual(emitted[-1], ('upd_messages_finish', {'restart': True}))

    def test_run_update_flash_esptool_missing(self):
        fwupd, emitted, calls, race_context = make_fwupd(selection={'type': FWUPD_TYPE_ESP32})
        package = mock.MagicMock(fallback_src=None)
        with mock.patch.object(esp32_fwupd.esp32flasher, 'load_package', return_value=package), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=True), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'flash_package') as flash_mock, \
                mock.patch.object(esp32_fwupd.gevent, 'sleep'), mock.patch.object(esp32_fwupd.gevent, 'idle'):
            fwupd.run_update('fw.zip', False)
        flash_mock.assert_not_called()
        self.assertEqual(calls, [])
        race_context.serverstate.set_restart_required.assert_not_called()
        self.assertIn(('upd_messages_append', "Error: The 'esptool' package is not installed"), emitted)
        self.assertIn(('upd_messages_append', '\nNode update failed'), emitted)
        self.assertEqual(emitted[-1], ('upd_messages_finish', {'restart': False}))

    def test_run_update_flash(self):
        fwupd, emitted, calls, _rc = make_fwupd(selection={'type': FWUPD_TYPE_ESP32})
        package = mock.MagicMock(fallback_src=None)
        with mock.patch.object(esp32_fwupd.esp32flasher, 'load_package', return_value=package), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=False), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'flash_package', return_value=True) as flash_mock, \
                mock.patch.object(esp32_fwupd.gevent, 'sleep'), mock.patch.object(esp32_fwupd.gevent, 'idle'):
            fwupd.run_update('fw.zip', False)
        flash_mock.assert_called_once_with('/dev/serial0', package, mock.ANY, False)  # (no firmware type known)
        self.assertEqual(calls, ['stop', 'configure'])
        self.assertIn(('upd_messages_append', '\nNode update succeeded'), emitted)

    def test_run_update_flash_fw_defaults(self):
        package = mock.MagicMock(fallback_src=None)
        package.name = 'Widscan58'
        values = {'gain_mode': 'MANUAL', 'gain': 35, 'metrics': 'RSSI', 'nfft': 64, 'mode': 'GROUP'}
        config = {'gain_mode': 'MANUAL', 'gain': 45, 'gain_max': 83, 'metrics': 'RSSI', 'nfft': 64, 'mode': 'GROUP'}
        for load_effect, flash_ok, apply_flag in ((values, True, True),
                                                  (esp32_fwupd.esp32flasher.FwFileNotFoundError('none'), True, False),
                                                  (RuntimeError('Invalid JSON data'), True, False),
                                                  (values, False, False)):
            fwupd, emitted, _calls, _rc = make_fwupd(selection={'type': FWUPD_TYPE_ESP32})
            with mock.patch.object(esp32_fwupd.esp32flasher, 'load_package', return_value=package), \
                    mock.patch.object(esp32_fwupd.esp32flasher, 'load_fw_defaults', side_effect=[load_effect]) \
                        as load_mock, \
                    mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=False), \
                    mock.patch.object(esp32_fwupd.esp32flasher, 'flash_package', return_value=flash_ok), \
                    mock.patch.object(esp32_fwupd.esp32flasher, 'apply_fw_settings', return_value=True) as apply_mock, \
                    mock.patch.object(esp32_fwupd.logger, 'warning') as warn_mock, \
                    mock.patch.object(esp32_fwupd.gevent, 'sleep'), mock.patch.object(esp32_fwupd.gevent, 'idle'):
                fwupd.run_update('/fw/widscan58_esp32c5.zip', False)
            load_mock.assert_called_once_with(esp32_fwupd.esp32flasher.fw_defaults_src('/fw/widscan58_esp32c5.zip'))
            self.assertEqual(warn_mock.call_count, 1 if type(load_effect) is RuntimeError else 0)
            self.assertEqual(apply_mock.call_count, 1 if apply_flag else 0)
            self.assertIn(('upd_messages_append', '\nNode update ' + ('succeeded' if flash_ok else 'failed')), emitted)
            if apply_flag:
                self.assertEqual(apply_mock.call_args[0][1](config), ['GAIN MANUAL 35'])
                self.assertIn(('upd_messages_append', 'Node settings applied and saved: ' + json.dumps(values)), emitted)

    def test_run_update_flash_fw_defaults_widscan58_running(self):
        fwupd, emitted, _calls, _rc = make_fwupd(selection={'type': FWUPD_TYPE_ESP32},
                                                 cur_ver_type=('0.9.2', 'Widscan58 c5'))
        package = mock.MagicMock(fallback_src=None)
        package.name = 'Widscan58'
        with mock.patch.object(esp32_fwupd.esp32flasher, 'load_package', return_value=package), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'load_fw_defaults') as load_mock, \
                mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=False), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'flash_package', return_value=True), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'apply_fw_settings') as apply_mock, \
                mock.patch.object(esp32_fwupd.gevent, 'sleep'), mock.patch.object(esp32_fwupd.gevent, 'idle'):
            fwupd.run_update('/fw/widscan58_esp32c5.zip', False)
        load_mock.assert_not_called()
        apply_mock.assert_not_called()
        self.assertIn(('upd_messages_append', '\nNode update succeeded'), emitted)

    def test_check_package_unknown_firmware_on_host_uart(self):
        fwupd, emitted, _calls, _rc = make_fwupd(selection={'type': FWUPD_TYPE_ESP32})
        package = mock.MagicMock(fallback_src=None, board_name=None)
        package.summary_str.return_value = 'Widscan58 0.9.2'
        package.total_size.return_value = 1000
        with mock.patch.object(esp32_fwupd.esp32flasher, 'load_package', return_value=package), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'is_host_uart_port', return_value=True), \
                mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=False):
            fwupd.check_src('fw.zip')
        info_str = [e[1] for e in emitted if e[0] == 'upd_set_info_text'][0]
        self.assertIn('BOOT button', info_str)
        self.assertIn(('upd_enable_update_button',), emitted)


    def test_check_package_unrecognized_type(self):
        import util.SerialPortInfo as SerialPortInfo
        package = mock.MagicMock(fallback_src=None, board_name=None, chip_family='ESP32-C5')
        package.summary_str.return_value = 'Widscan58 0.9.2'
        package.total_size.return_value = 1000
        for selection, usb_flag, warn_flag in (({'type': FWUPD_TYPE_ESP32}, False, False),
                                               (None, True, False), (None, False, True)):
            fwupd, emitted, _calls, _rc = make_fwupd(selection=selection, cur_ver_type=('0.9.2', 'c5_generic'))
            with mock.patch.object(esp32_fwupd.esp32flasher, 'load_package', return_value=package), \
                    mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=False), \
                    mock.patch.object(SerialPortInfo, 'is_espressif_usb_port', return_value=usb_flag):
                self.assertEqual(fwupd.is_board_selected(), not warn_flag)
                fwupd.check_src('fw.zip')
            info_str = [e[1] for e in emitted if e[0] == 'upd_set_info_text'][0]
            self.assertIn('0.9.2 (c5_generic)', info_str)
            self.assertEqual('does not match' in info_str, warn_flag)

    def test_check_erase_boot_note(self):
        for cur_ver_type, host_uart_flag, note_flag in ((('0.9.2', 'Widscan58'), True, False),
                                                       ((None, None), True, True),
                                                       ((None, None), False, False)):
            fwupd, emitted, _calls, _rc = make_fwupd(selection={'type': FWUPD_TYPE_ESP32}, cur_ver_type=cur_ver_type)
            with mock.patch.object(esp32_fwupd.esp32flasher, 'is_erase_src', return_value=True), \
                    mock.patch.object(esp32_fwupd.esp32flasher, 'is_host_uart_port', return_value=host_uart_flag), \
                    mock.patch.object(esp32_fwupd.esp32flasher, 'esptool_needs_install', return_value=False):
                fwupd.check_src('empty.bin')
            info_str = [e[1] for e in emitted if e[0] == 'upd_set_info_text'][0]
            self.assertIn('will erase all of the flash memory', info_str)
            self.assertEqual('BOOT button' in info_str, note_flag)


if __name__ == '__main__':
    unittest.main()

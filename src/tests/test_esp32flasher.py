'''python -m unittest discover'''
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
                             'server', 'util'))
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
                             'interface'))

import esp32flasher  #pylint: disable=import-error
import SerialPortInfo  #pylint: disable=import-error

PART_DATA = {
    'esp32c5/bootloader.bin': b'\x01' * 100,
    'esp32c5/partitions.bin': b'\x02' * 50,
    'esp32c5/firmware.bin': b'\x03' * 300,
}
PART_OFFSETS = {
    'esp32c5/bootloader.bin': 0x2000,
    'esp32c5/partitions.bin': 0x8000,
    'esp32c5/firmware.bin': 0x10000,
}


def make_manifest(chip_family='ESP32-C5', parts=None):
    if parts is None:
        parts = [{'path': path, 'offset': PART_OFFSETS[path], 'size': len(data),
                  'sha256': hashlib.sha256(data).hexdigest()} for path, data in PART_DATA.items()]
    return {'name': 'Widscan58', 'version': 'a9fff97', 'date': '2026-11-14T15:49:21-05:00',
            'builds': [{'chipFamily': chip_family, 'parts': parts}]}


def make_zip(manifest=None, files=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zip_obj:
        if manifest is not None:
            zip_obj.writestr('manifest.json', json.dumps(manifest))
        for path, data in (PART_DATA if files is None else files).items():
            zip_obj.writestr(path, data)
    return buf.getvalue()


def make_app_image(version='1.3.0+c5zero', chip_id=23):
    header = bytes([0xE9, 4, 2, 0x2F]) + b'\x00' * 8 + struct.pack('<H', chip_id) + b'\x00' * 10
    desc = struct.pack('<III', 0xABCD5432, 0, 0) + b'\x00' * 4
    desc += version.encode().ljust(32, b'\x00') + b'fpvgate_c5mk'.ljust(32, b'\x00')
    desc += b'13:57:55'.ljust(16, b'\x00') + b'Nov 17 2026'.ljust(16, b'\x00')
    return header + b'\x00' * 8 + desc.ljust(256, b'\x00') + b'\x05' * 100


def make_fpvgate_zip(app_image=None, sums=True, bad_sum=False, omit=None):
    files = {'bootloader.bin': b'\x01' * 100, 'partitions.bin': b'\x02' * 50,
             'ota_data_initial.bin': b'\xff' * 80,
             'firmware.bin': make_app_image() if app_image is None else app_image}
    lines = ['{}  {}'.format('0' * 64 if bad_sum and name == 'firmware.bin' else hashlib.sha256(data).hexdigest(), name)
             for name, data in files.items()]
    if omit:
        files.pop(omit)
    if sums:
        files['SHA256SUMS'] = ('﻿' + '\n'.join(lines) + '\n').encode('utf-8')
    files['INSTALL.md'] = b'# Installing'
    return make_zip(None, files)


class Esp32FlasherTest(unittest.TestCase):
    def test_parse_fpvgate_package(self):
        package = esp32flasher.parse_package(make_fpvgate_zip())
        self.assertEqual(package.name, 'fpvgate_c5mk')
        self.assertEqual(package.version, '1.3.0+c5zero')
        self.assertEqual(package.date, 'Nov 17 2026 13:57:55')
        self.assertEqual(package.chip_family, 'ESP32-C5')
        self.assertEqual(package.board_name, 'c5zero')
        self.assertEqual([(p[0], p[1]) for p in package.parts],
                         [(0x2000, 'bootloader.bin'), (0x8000, 'partitions.bin'),
                          (0xf000, 'ota_data_initial.bin'), (0x20000, 'firmware.bin')])
        package = esp32flasher.parse_package(make_fpvgate_zip(sums=False))  # (no SHA256SUMS file)
        self.assertEqual(package.total_size(), 230 + len(make_app_image()))
        package = esp32flasher.parse_package(make_fpvgate_zip(make_app_image('1.3.0+other')))
        self.assertIsNone(package.board_name)

    def test_parse_fpvgate_package_errors(self):
        with self.assertRaisesRegex(RuntimeError, 'SHA-256'):
            esp32flasher.parse_package(make_fpvgate_zip(bad_sum=True))
        with self.assertRaisesRegex(RuntimeError, 'ota_data_initial.bin.*not found'):
            esp32flasher.parse_package(make_fpvgate_zip(omit='ota_data_initial.bin'))
        with self.assertRaisesRegex(RuntimeError, 'not an ESP32 application image'):
            esp32flasher.parse_package(make_fpvgate_zip(b'\x00' * 400))
        with self.assertRaisesRegex(RuntimeError, 'Unsupported chip id'):
            esp32flasher.parse_package(make_fpvgate_zip(make_app_image(chip_id=9)))
        with self.assertRaisesRegex(RuntimeError, 'No matching build'):
            esp32flasher.parse_package(make_fpvgate_zip(), chip_family='ESP32-S3')

    def test_esp32_proctype(self):
        for proctype in ('Widscan58 c5', 'c5zero', 'xiaoc5', 'c5mkaio'):
            self.assertTrue(esp32flasher.is_esp32_proctype(proctype))
        for proctype in ('STM32F1', 'c5', 'C5ZERO', '', None):
            self.assertFalse(esp32flasher.is_esp32_proctype(proctype))
        self.assertEqual(esp32flasher.fpvgate_board_name('xiaoc5'), 'xiaoc5')
        self.assertIsNone(esp32flasher.fpvgate_board_name('Widscan58 c5'))
        self.assertIsNone(esp32flasher.fpvgate_board_name(None))

    def test_is_fw_package_src(self):
        self.assertTrue(esp32flasher.is_fw_package_src('firmware/widscan58_esp32c5.zip'))
        self.assertTrue(esp32flasher.is_fw_package_src(' https://example.com/FW.ZIP '))
        self.assertTrue(esp32flasher.is_fw_package_src('https://example.com/firmware/manifest.json'))
        self.assertFalse(esp32flasher.is_fw_package_src('firmware/RH_S32_BPill_node.bin'))
        self.assertFalse(esp32flasher.is_fw_package_src(''))
        self.assertFalse(esp32flasher.is_fw_package_src(None))

    def test_parse_package(self):
        package = esp32flasher.parse_package(make_zip(make_manifest()))
        self.assertEqual(package.name, 'Widscan58')
        self.assertEqual(package.version, 'a9fff97')
        self.assertEqual(package.chip_family, 'ESP32-C5')
        self.assertEqual(package.chip_arg(), 'esp32c5')
        self.assertEqual([(p[0], p[1]) for p in package.parts],
                         [(0x2000, 'esp32c5/bootloader.bin'), (0x8000, 'esp32c5/partitions.bin'),
                          (0x10000, 'esp32c5/firmware.bin')])
        self.assertEqual(package.total_size(), 450)
        self.assertIn('a9fff97', package.summary_str())

    def test_parse_package_errors(self):
        with self.assertRaisesRegex(RuntimeError, 'not a valid'):
            esp32flasher.parse_package(b'not a zip file')
        with self.assertRaisesRegex(RuntimeError, 'manifest.json'):
            esp32flasher.parse_package(make_zip(None))
        with self.assertRaisesRegex(RuntimeError, 'not found'):
            esp32flasher.parse_package(make_zip(make_manifest(), files={}))
        bad_sha = make_manifest()
        bad_sha['builds'][0]['parts'][2]['sha256'] = '0' * 64
        with self.assertRaisesRegex(RuntimeError, 'SHA-256'):
            esp32flasher.parse_package(make_zip(bad_sha))
        bad_size = make_manifest()
        bad_size['builds'][0]['parts'][0]['size'] = 1
        with self.assertRaisesRegex(RuntimeError, 'Size'):
            esp32flasher.parse_package(make_zip(bad_size))
        with self.assertRaisesRegex(RuntimeError, 'Unsupported'):
            esp32flasher.parse_package(make_zip(make_manifest(chip_family='STM32')))
        with self.assertRaisesRegex(RuntimeError, 'No parts'):
            esp32flasher.parse_package(make_zip(make_manifest(parts=[])))
        with self.assertRaisesRegex(RuntimeError, 'No matching build'):
            esp32flasher.parse_package(make_zip(make_manifest()), chip_family='ESP32-S3')

    def write_manifest_dir(self, tmp_dir, manifest=None, files=None, zip_name=None):
        manifest_path = os.path.join(tmp_dir, 'fw', 'manifest.json')
        os.makedirs(os.path.dirname(manifest_path))
        with open(manifest_path, 'w') as file_obj:
            json.dump(make_manifest() if manifest is None else manifest, file_obj)
        for path, data in (PART_DATA if files is None else files).items():
            part_path = os.path.join(tmp_dir, 'fw', *path.split('/'))
            os.makedirs(os.path.dirname(part_path), exist_ok=True)
            with open(part_path, 'wb') as file_obj:
                file_obj.write(data)
        if zip_name:
            with open(os.path.join(tmp_dir, 'fw', zip_name), 'wb') as file_obj:
                file_obj.write(make_zip(make_manifest()))
        return manifest_path

    def test_manifest_part_src(self):
        self.assertEqual(esp32flasher.manifest_part_src(
            'https://capnbry.github.io/widscan58/firmware/manifest.json', 'esp32c5/firmware.bin'),
            'https://capnbry.github.io/widscan58/firmware/esp32c5/firmware.bin')
        self.assertEqual(esp32flasher.manifest_part_src(
            'https://example.com/fw/manifest.json', 'https://other.com/x.bin'), 'https://other.com/x.bin')
        self.assertEqual(esp32flasher.manifest_part_src(os.path.join('a', 'fw', 'manifest.json'), 'esp32c5/firmware.bin'),
                         os.path.join(os.path.abspath(os.path.join('a', 'fw')), 'esp32c5', 'firmware.bin'))
        self.assertEqual(esp32flasher.manifest_fallback_src(' fw/widscan58.json '), 'fw/widscan58.zip')

    def test_load_manifest_package(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            package = esp32flasher.load_package(self.write_manifest_dir(tmp_dir))
            self.assertEqual([(p[0], p[1], p[2]) for p in package.parts],
                             [(PART_OFFSETS[k], k, v) for k, v in PART_DATA.items()])
            self.assertIsNone(package.fallback_src)
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_sha = make_manifest()
            bad_sha['builds'][0]['parts'][2]['sha256'] = '0' * 64
            with self.assertRaisesRegex(RuntimeError, 'SHA-256'):  # (no .zip fallback for a bad file)
                esp32flasher.load_package(self.write_manifest_dir(tmp_dir, bad_sha, zip_name='manifest.zip'))

    def test_load_manifest_package_url(self):
        responses = {'https://example.com/fw/manifest.json': json.dumps(make_manifest()).encode('utf-8')}
        for path, data in PART_DATA.items():
            responses['https://example.com/fw/' + path] = data
        def fake_get(url, headers=None, timeout=None):
            return mock.Mock(status_code=200 if url in responses else 404, content=responses.get(url, b''))
        with mock.patch.object(esp32flasher.requests, 'get', side_effect=fake_get):
            package = esp32flasher.load_package('https://example.com/fw/manifest.json')
            self.assertEqual(package.total_size(), 450)
            responses.pop('https://example.com/fw/esp32c5/firmware.bin')
            responses['https://example.com/fw/manifest.zip'] = make_zip(make_manifest())
            package = esp32flasher.load_package('https://example.com/fw/manifest.json')
            self.assertEqual(package.fallback_src, 'https://example.com/fw/manifest.zip')
            self.assertEqual(package.total_size(), 450)

    def test_load_manifest_package_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_dir:  # part file missing; .zip used
            manifest_path = self.write_manifest_dir(tmp_dir, files={}, zip_name='manifest.zip')
            package = esp32flasher.load_package(manifest_path)
            self.assertEqual(package.fallback_src, manifest_path[:-len('.json')] + '.zip')
            self.assertEqual(package.total_size(), 450)
        with tempfile.TemporaryDirectory() as tmp_dir:  # manifest missing; .zip used
            zip_path = os.path.join(tmp_dir, 'widscan58.zip')
            with open(zip_path, 'wb') as file_obj:
                file_obj.write(make_zip(make_manifest()))
            package = esp32flasher.load_package(os.path.join(tmp_dir, 'widscan58.json'))
            self.assertEqual(package.fallback_src, zip_path)
        with tempfile.TemporaryDirectory() as tmp_dir:  # part file and .zip missing
            with self.assertRaisesRegex(RuntimeError, 'not found.*manifest.zip'):
                esp32flasher.load_package(self.write_manifest_dir(tmp_dir, files={}))

    def test_esptool_needs_install(self):
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value=None):
            self.assertTrue(esp32flasher.esptool_needs_install())
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value='4.7.0'):
            self.assertTrue(esp32flasher.esptool_needs_install())
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value='4.8.1'):
            self.assertFalse(esp32flasher.esptool_needs_install())
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value='5.7.0'):
            self.assertFalse(esp32flasher.esptool_needs_install())

    def test_installed_package_constraints(self):
        class FakeDist:
            def __init__(self, name, version):
                self.metadata = {'Name': name}
                self.version = version
        dists = [FakeDist('cffi', '1.17.1'), FakeDist('esptool', '4.0'), FakeDist('Rich_Click', '1.9.9'),
                 FakeDist('rich-click', '1.0'), FakeDist(None, '1.0')]
        with mock.patch('importlib.metadata.distributions', return_value=dists):
            self.assertEqual(esp32flasher.installed_package_constraints(),
                             ['cffi==1.17.1', 'Rich_Click==1.9.9'])

    def test_is_espressif_usb_port(self):
        class FakePortInfo:
            def __init__(self, device, vid):
                self.device = device
                self.vid = vid
        port_infos = [FakePortInfo('COM5', 0x10C4), FakePortInfo('COM10', 0x303A), FakePortInfo('COM11', None)]
        with mock.patch.object(SerialPortInfo, '_comports', return_value=port_infos), \
                mock.patch.object(SerialPortInfo, '_norm_key', side_effect=lambda p: str(p).upper()):
            self.assertTrue(SerialPortInfo.is_espressif_usb_port('com10'))
            self.assertFalse(SerialPortInfo.is_espressif_usb_port('COM5'))
            self.assertFalse(SerialPortInfo.is_espressif_usb_port('COM11'))
            self.assertFalse(SerialPortInfo.is_espressif_usb_port('COM99'))
        with mock.patch.object(SerialPortInfo, '_comports', return_value=None):
            self.assertFalse(SerialPortInfo.is_espressif_usb_port('COM10'))

    def test_is_espressif_usb_port_alias_wait(self):
        class FakePortInfo:
            def __init__(self, device, vid):
                self.device = device
                self.vid = vid
        alias = '/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit-if00'
        state = {'present': False}
        def fake_comports():
            polls = fake_comports.polls = getattr(fake_comports, 'polls', 0) + 1
            state['present'] = polls >= 3  # device comes back at the third poll
            return [FakePortInfo('/dev/ttyACM0', 0x303A)] if state['present'] else []
        def fake_norm_key(path):  # (alias resolves to the device only while it is present)
            return '/dev/ttyACM0' if (path == alias and state['present']) else path
        with mock.patch.object(SerialPortInfo, '_comports', side_effect=fake_comports), \
                mock.patch.object(SerialPortInfo, '_norm_key', side_effect=fake_norm_key), \
                mock.patch.object(SerialPortInfo.time, 'sleep'):
            self.assertTrue(SerialPortInfo.is_espressif_usb_port(alias, wait_secs=5))

    def test_port_present_wait(self):
        results = iter([False, False, True])
        with mock.patch.object(SerialPortInfo, '_port_present_now', side_effect=lambda p: next(results)), \
                mock.patch.object(SerialPortInfo.time, 'sleep'):
            self.assertTrue(SerialPortInfo.port_present('COM10', wait_secs=5))
        with mock.patch.object(SerialPortInfo, '_port_present_now', return_value=False), \
                mock.patch.object(SerialPortInfo.time, 'sleep') as sleep_mock:
            self.assertFalse(SerialPortInfo.port_present('COM10'))  # (no wait by default)
            sleep_mock.assert_not_called()

    def test_comports_with_recheck(self):
        class FakePortInfo:
            def __init__(self, device, vid):
                self.device = device
                self.vid = vid
        esp = FakePortInfo('COM10', 0x303A)
        other = FakePortInfo('COM5', 0x10C4)
        polls = iter([[esp, other], [other], [other], [esp, other]])
        with mock.patch.dict(SerialPortInfo._recent_espressif_ports, clear=True), \
                mock.patch('serial.tools.list_ports.comports', side_effect=lambda: next(polls)), \
                mock.patch.object(SerialPortInfo, '_norm_key', side_effect=lambda p: str(p).upper()), \
                mock.patch.object(SerialPortInfo.time, 'sleep'):
            self.assertEqual(len(SerialPortInfo._comports_with_recheck()), 2)  # first poll; Espressif port now seen
            # Espressif port missing at the next poll: checked again until it appears
            self.assertEqual(sorted(p.device for p in SerialPortInfo._comports_with_recheck()), ['COM10', 'COM5'])

    def test_flash_package_retry(self):
        package = esp32flasher.parse_package(make_zip(make_manifest()))
        def run_results(results):
            results = iter(results)
            def fake_run(args, output_fn):
                lines, ret_val = next(results)
                for line in lines:
                    output_fn(line)
                return ret_val
            return fake_run
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value='5.7.0'), \
                mock.patch.object(esp32flasher, 'port_present_fn', return_value=True), \
                mock.patch.object(esp32flasher.time, 'sleep'):
            # failure before writing (e.g. port gone): retried
            with mock.patch.object(esp32flasher, '_run_cmd', side_effect=run_results(
                    [(['could not open port'], 2), (['Writing at 0x2000'], 0)])) as run_mock:
                self.assertTrue(esp32flasher.flash_package('COM10', package, lambda t: None))
                self.assertEqual(run_mock.call_count, 2)
            # failure after writing started: not retried
            with mock.patch.object(esp32flasher, '_run_cmd', side_effect=run_results(
                    [(['Writing at 0x2000', 'error'], 2)])) as run_mock:
                self.assertFalse(esp32flasher.flash_package('COM10', package, lambda t: None))
                self.assertEqual(run_mock.call_count, 1)
            # failures before writing: up to the attempts limit
            with mock.patch.object(esp32flasher, '_run_cmd', side_effect=run_results(
                    [(['Failed to connect'], 2)] * esp32flasher.ESPTOOL_ATTEMPTS)) as run_mock:
                self.assertFalse(esp32flasher.flash_package('COM10', package, lambda t: None))
                self.assertEqual(run_mock.call_count, esp32flasher.ESPTOOL_ATTEMPTS)

    def test_esptool_output_filter(self):
        shown = []
        output_filter = esp32flasher.EsptoolOutputFilter(shown.append, {'/tmp/x/2_firmware.bin': 'firmware.bin'})
        for line in ['esptool v5.7.0', 'Connecting...', 'ERROR: could not open port', 'Note: This error originates']:
            output_filter(line)
        self.assertEqual(shown, [])  # (held until connected)
        self.assertFalse(output_filter.connected)
        self.assertEqual(output_filter.error_summary(), 'ERROR: could not open port')
        output_filter = esp32flasher.EsptoolOutputFilter(shown.append, {'/tmp/x/2_firmware.bin': 'firmware.bin'})
        lines = ['Connecting....', 'Connected to ESP32-C5 on COM10:', "Writing '/tmp/x/2_firmware.bin' at 0x00010000..."] + \
                ['Writing at 0x{:08x} {:.1f}% x'.format(i, pct) for i, pct in enumerate([3.6, 21.9, 25.5, 49.0, 51.0, 98.5, 100.0])] + \
                ['Wrote 693072 bytes']
        for line in lines:
            output_filter(line)
        self.assertTrue(output_filter.connected)
        self.assertTrue(output_filter.write_started)
        self.assertEqual([line for line in shown if line.startswith('Writing at')],
                         ['Writing at 0x00000000 3.6% x', 'Writing at 0x00000002 25.5% x',
                          'Writing at 0x00000004 51.0% x', 'Writing at 0x00000005 98.5% x',
                          'Writing at 0x00000006 100.0% x'])
        self.assertIn("Writing 'firmware.bin' at 0x00010000...", shown)

    def test_build_esptool_args(self):
        package = esp32flasher.parse_package(make_zip(make_manifest()))
        files = ['b.bin', 'p.bin', 'f.bin']
        self.assertEqual(esp32flasher.build_esptool_args('COM10', package, files, '5.7.0'),
                         ['--chip', 'esp32c5', '--port', 'COM10', '--before', 'default-reset',
                          '--after', 'hard-reset', 'write-flash',
                          '0x2000', 'b.bin', '0x8000', 'p.bin', '0x10000', 'f.bin'])
        self.assertEqual(esp32flasher.build_esptool_args('/dev/ttyACM0', package, files, '4.14.0'),
                         ['--chip', 'esp32c5', '--port', '/dev/ttyACM0', '--before', 'default_reset',
                          '--after', 'hard_reset', 'write_flash',
                          '0x2000', 'b.bin', '0x8000', 'p.bin', '0x10000', 'f.bin'])

    def test_build_esptool_args_host_uart(self):
        package = esp32flasher.parse_package(make_zip(make_manifest()))
        files = ['b.bin', 'p.bin', 'f.bin']
        self.assertEqual(esp32flasher.build_esptool_args('/dev/serial0', package, files, '5.7.0', True)[:9],
                         ['--chip', 'esp32c5', '--port', '/dev/serial0', '--before', 'no-reset',
                          '--after', 'watchdog-reset', 'write-flash'])
        self.assertEqual(esp32flasher.build_esptool_args('/dev/serial0', package, files, '4.8.1', True)[:9],
                         ['--chip', 'esp32c5', '--port', '/dev/serial0', '--before', 'no_reset',
                          '--after', 'no_reset', 'write_flash'])

    def test_build_esptool_erase_args(self):
        self.assertEqual(esp32flasher.build_esptool_erase_args('COM10', '5.7.0'),
                         ['--chip', 'auto', '--port', 'COM10', '--before', 'default-reset',
                          '--after', 'hard-reset', 'erase-flash'])
        self.assertEqual(esp32flasher.build_esptool_erase_args('/dev/serial0', '4.8.1', True),
                         ['--chip', 'auto', '--port', '/dev/serial0', '--before', 'no_reset',
                          '--after', 'no_reset', 'erase_flash'])
        self.assertEqual(esp32flasher.build_esptool_erase_args('/dev/serial0', '5.7.0', True),
                         ['--chip', 'auto', '--port', '/dev/serial0', '--before', 'no-reset',
                          '--after', 'watchdog-reset', 'erase-flash'])

    def test_is_erase_src(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            def make_file(name, data):
                path = os.path.join(tmp_dir, name)
                with open(path, 'wb') as file_obj:
                    file_obj.write(data)
                return path
            self.assertTrue(esp32flasher.is_erase_src(make_file('empty.bin', b'\x00')))
            self.assertTrue(esp32flasher.is_erase_src(make_file('zero.BIN', b'')))
            self.assertFalse(esp32flasher.is_erase_src(make_file('node.bin', b'\x00\x01')))
            self.assertFalse(esp32flasher.is_erase_src(make_file('empty.zip', b'')))
            self.assertFalse(esp32flasher.is_erase_src(os.path.join(tmp_dir, 'missing.bin')))
            self.assertFalse(esp32flasher.is_erase_src(''))

    def test_erase_flash(self):
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value='5.7.0'), \
                mock.patch.object(esp32flasher, 'is_host_uart_port', return_value=True), \
                mock.patch.object(esp32flasher, 'enter_download_mode', return_value=True) as enter_mock, \
                mock.patch.object(esp32flasher, 'restart_node') as restart_mock, \
                mock.patch.object(esp32flasher.time, 'sleep'), \
                mock.patch.object(esp32flasher, '_run_cmd', side_effect=[2, 0]) as run_mock:
            self.assertTrue(esp32flasher.erase_flash('/dev/serial0', lambda t: None))
            self.assertEqual(enter_mock.call_count, 2)
            self.assertEqual(run_mock.call_args[0][0][-1], 'erase-flash')
            restart_mock.assert_not_called()
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value=None), \
                mock.patch.object(esp32flasher, '_run_cmd') as run_mock:
            self.assertFalse(esp32flasher.erase_flash('COM10', lambda t: None))
            run_mock.assert_not_called()

    def test_is_host_uart_port(self):
        links = {'/dev/serial0': '/dev/ttyS0', '/dev/serial1': '/dev/ttyAMA0'}
        with mock.patch.object(esp32flasher.sys, 'platform', 'linux'), \
                mock.patch.object(esp32flasher.os.path, 'realpath', side_effect=lambda p: links.get(p, p)):
            self.assertTrue(esp32flasher.is_host_uart_port('/dev/serial0'))
            self.assertTrue(esp32flasher.is_host_uart_port('/dev/serial1'))
            self.assertTrue(esp32flasher.is_host_uart_port('/dev/ttyAMA10'))
            self.assertFalse(esp32flasher.is_host_uart_port('/dev/ttyACM0'))
            self.assertFalse(esp32flasher.is_host_uart_port('/dev/ttyUSB0'))
            self.assertFalse(esp32flasher.is_host_uart_port(''))
        with mock.patch.object(esp32flasher.sys, 'platform', 'win32'):
            self.assertFalse(esp32flasher.is_host_uart_port('/dev/ttyS0'))

    def test_send_bootloader_command(self):
        class FakeSerial:
            def __init__(self, replies):
                self.replies = replies
                self.written = []
                self.pending = b''
                self.in_waiting = 0
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def reset_input_buffer(self):
                pass
            def flush(self):
                pass
            def write(self, data):
                self.written.append(data)
                self.pending += self.replies.get(data, b'')
            def read(self, count):
                data, self.pending = self.pending[:count], self.pending[count:]
                return data
        frames = b'\xa5\x5a\x01OK BOOT'  # (binary frames streamed in monitor mode)
        fake = FakeSerial({b'PROTOCOL MONITOR\n': frames + b'OK\n',
                           b'BOOTLOADER\n': frames + b'OK BOOTLOADER\n'})
        serial_mod = mock.MagicMock()
        serial_mod.Serial.return_value = fake
        with mock.patch.dict(sys.modules, {'serial': serial_mod}):
            self.assertTrue(esp32flasher.send_bootloader_command('/dev/serial0', lambda t: None))
        serial_mod.Serial.assert_called_with('/dev/serial0', 921600, timeout=0.05)
        self.assertEqual(fake.written, [b'PROTOCOL MONITOR\n', b'BOOTLOADER\n'])
        fake = FakeSerial({b'PROTOCOL MONITOR\n': b'OK\n', b'BOOTLOADER\n': b'ERR command\n'})
        serial_mod.Serial.return_value = fake
        shown = []
        with mock.patch.dict(sys.modules, {'serial': serial_mod}), \
                mock.patch.object(esp32flasher, 'FW_TEXT_REPLY_SECS', 0.05):
            self.assertFalse(esp32flasher.send_bootloader_command('/dev/serial0', shown.append))
        self.assertEqual(shown, ["No reply from node firmware to 'BOOTLOADER' command"])

    def test_gpio_reset(self):
        calls = []
        rh_gpio = mock.MagicMock(BCM=11, OUT=1, IN=0, LOW=0, HIGH=1, PUD_UP=22)
        rh_gpio.setup.side_effect = lambda pin, mode, **kw: calls.append(('setup', pin, mode))
        rh_gpio.output.side_effect = lambda pin, state: calls.append(('output', pin, state))
        with mock.patch.object(esp32flasher, '_get_rh_gpio', return_value=rh_gpio), \
                mock.patch.object(esp32flasher.time, 'sleep'):
            self.assertTrue(esp32flasher.gpio_reset(True, lambda t: None))
            self.assertEqual(calls, [('setup', 27, 1), ('output', 27, 0), ('setup', 17, 1), ('output', 17, 0),
                                     ('output', 17, 1), ('setup', 17, 0), ('setup', 27, 0)])
            calls.clear()
            self.assertTrue(esp32flasher.gpio_reset(False, lambda t: None))
            self.assertEqual(calls, [('setup', 17, 1), ('output', 17, 0), ('output', 17, 1), ('setup', 17, 0)])
        with mock.patch.object(esp32flasher, '_get_rh_gpio', return_value=None):
            self.assertFalse(esp32flasher.gpio_reset(True, lambda t: None))

    def test_enter_download_mode(self):
        with mock.patch.object(esp32flasher.time, 'sleep'):
            with mock.patch.object(esp32flasher, 'send_bootloader_command', return_value=True), \
                    mock.patch.object(esp32flasher, 'gpio_reset') as gpio_mock:
                self.assertTrue(esp32flasher.enter_download_mode('/dev/serial0', lambda t: None))
                gpio_mock.assert_not_called()
            with mock.patch.object(esp32flasher, 'send_bootloader_command', return_value=False), \
                    mock.patch.object(esp32flasher, 'gpio_reset', return_value=True) as gpio_mock:
                self.assertTrue(esp32flasher.enter_download_mode('/dev/serial0', lambda t: None))
                gpio_mock.assert_called_once_with(True, mock.ANY)
            with mock.patch.object(esp32flasher, 'send_bootloader_command', return_value=False), \
                    mock.patch.object(esp32flasher, 'gpio_reset', return_value=False):
                self.assertFalse(esp32flasher.enter_download_mode('/dev/serial0', lambda t: None))
            with mock.patch.object(esp32flasher, 'send_bootloader_command') as send_mock, \
                    mock.patch.object(esp32flasher, 'gpio_reset', return_value=True):
                self.assertTrue(esp32flasher.enter_download_mode('/dev/serial0', lambda t: None, False))
                send_mock.assert_not_called()

    def test_accepts_bootloader_cmd(self):
        self.assertTrue(esp32flasher.accepts_bootloader_cmd('Widscan58 ESP32-C5'))
        self.assertFalse(esp32flasher.accepts_bootloader_cmd('xiaoc5'))
        self.assertFalse(esp32flasher.accepts_bootloader_cmd(None))

    def test_flash_package_host_uart(self):
        package = esp32flasher.parse_package(make_zip(make_manifest()))
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value='5.7.0'), \
                mock.patch.object(esp32flasher, 'is_host_uart_port', return_value=True), \
                mock.patch.object(esp32flasher, 'port_present_fn') as present_mock, \
                mock.patch.object(esp32flasher, 'enter_download_mode', return_value=True) as enter_mock, \
                mock.patch.object(esp32flasher, 'restart_node', return_value=True) as restart_mock, \
                mock.patch.object(esp32flasher.time, 'sleep'), \
                mock.patch.object(esp32flasher, '_run_cmd', side_effect=[2, 0]) as run_mock:
            self.assertTrue(esp32flasher.flash_package('/dev/serial0', package, lambda t: None))
            self.assertEqual(enter_mock.call_count, 2)  # (before each attempt)
            self.assertEqual([c[0][2] for c in enter_mock.call_args_list], [False, False])
            self.assertEqual(run_mock.call_count, 2)
            present_mock.assert_not_called()
            restart_mock.assert_called_once_with('/dev/serial0', '5.7.0', mock.ANY)
            # firmware bootloader command before the first attempt only
            enter_mock.reset_mock()
            run_mock.side_effect = [2, 2, 0]
            self.assertTrue(esp32flasher.flash_package('/dev/serial0', package, lambda t: None, True))
            self.assertEqual([c[0][2] for c in enter_mock.call_args_list], [True, False, False])
        with mock.patch.object(esp32flasher, 'get_esptool_version', return_value='5.7.0'), \
                mock.patch.object(esp32flasher, 'is_host_uart_port', return_value=False), \
                mock.patch.object(esp32flasher, 'port_present_fn', return_value=True), \
                mock.patch.object(esp32flasher, 'restart_node') as restart_mock, \
                mock.patch.object(esp32flasher, '_run_cmd', return_value=0):
            self.assertTrue(esp32flasher.flash_package('/dev/ttyACM0', package, lambda t: None))
            restart_mock.assert_not_called()

    def test_has_esp32_rom_output(self):
        class FakeSerial:
            def __init__(self, data):
                self.pending = data
                self.in_waiting = 0
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def reset_input_buffer(self):
                pass
            def read(self, count):
                data, self.pending = self.pending[:count], self.pending[count:]
                return data
        rom_text = b'invalid header: 0xffffffff\r\nESP-ROM:esp32c5-eco2-20250121\r\nBuild:Jan 21 2025\r\n'
        serial_mod = mock.MagicMock()
        with mock.patch.dict(sys.modules, {'serial': serial_mod}):
            serial_mod.Serial.return_value = FakeSerial(rom_text)
            self.assertTrue(esp32flasher.has_esp32_rom_output('/dev/serial0', 1.0))
            serial_mod.Serial.assert_called_with('/dev/serial0', 115200, timeout=0.05)
            serial_mod.Serial.return_value = FakeSerial(b'\x80\x00' * 20)
            self.assertFalse(esp32flasher.has_esp32_rom_output('/dev/serial0', 0.05))
            serial_mod.Serial.side_effect = OSError('port busy')
            self.assertFalse(esp32flasher.has_esp32_rom_output('/dev/serial0', 0.05))

    def test_restart_node(self):
        for esptool_ver, answers, gpio_count, last_msg in (
                ('5.7.0', True, 0, 'Node firmware is running'),
                ('4.8.1', True, 1, 'Node firmware is running'),
                ('4.8.1', False, 1, 'Node firmware is not answering; press the reset button on the module ' \
                                    'or power-cycle the timer')):
            shown = []
            with mock.patch.object(esp32flasher, 'gpio_reset', return_value=True) as gpio_mock, \
                    mock.patch.object(esp32flasher, 'node_firmware_answers', return_value=answers):
                self.assertEqual(esp32flasher.restart_node('/dev/serial0', esptool_ver, shown.append), answers)
            self.assertEqual(gpio_mock.call_count, gpio_count)
            self.assertEqual(shown[-1], last_msg)

    def test_node_firmware_answers(self):
        class FakeSerial:
            def __init__(self, reply_after):
                self.reply_after = reply_after
                self.writes = 0
                self.pending = b''
                self.in_waiting = 0
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def flush(self):
                pass
            def write(self, data):
                self.writes += 1
                if self.writes > self.reply_after:
                    self.pending += b'PROTOCOL RH\n'
            def read(self, count):
                data, self.pending = self.pending[:count], self.pending[count:]
                return data
        serial_mod = mock.MagicMock()
        with mock.patch.dict(sys.modules, {'serial': serial_mod}), \
                mock.patch.object(esp32flasher, 'FW_START_QUERY_SECS', 0.01):
            serial_mod.Serial.return_value = FakeSerial(2)  # (answers after starting)
            self.assertTrue(esp32flasher.node_firmware_answers('/dev/serial0', 1.0))
            serial_mod.Serial.return_value = FakeSerial(1000)
            self.assertFalse(esp32flasher.node_firmware_answers('/dev/serial0', 0.05))
            serial_mod.Serial.side_effect = OSError('port busy')
            self.assertFalse(esp32flasher.node_firmware_answers('/dev/serial0', 0.05))

    def test_load_fw_defaults(self):
        self.assertTrue(esp32flasher.is_widscan58_package(esp32flasher.parse_package(make_zip(make_manifest()))))
        self.assertFalse(esp32flasher.is_widscan58_package(esp32flasher.parse_package(make_fpvgate_zip())))
        self.assertEqual(esp32flasher.fw_defaults_src('https://example.com/fw/widscan58_esp32c5.zip'),
                         'https://example.com/fw/widscan58_esp32c5_defaults.json')
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_src = os.path.join(tmp_dir, 'widscan58_esp32c5.zip')
            defaults_src = esp32flasher.fw_defaults_src(zip_src)
            self.assertEqual(defaults_src, os.path.join(tmp_dir, 'widscan58_esp32c5_defaults.json'))
            with self.assertRaises(esp32flasher.FwFileNotFoundError):
                esp32flasher.load_fw_defaults(defaults_src)
            for data, values in ((b'{"gain": 35, "metrics": "RSSI"}', {'gain': 35, 'metrics': 'RSSI'}),
                                 (b'{"gain": 35,', None), (b'[35]', None)):
                with open(defaults_src, 'wb') as file_obj:
                    file_obj.write(data)
                if values is None:
                    with self.assertRaises(RuntimeError):
                        esp32flasher.load_fw_defaults(defaults_src)
                else:
                    self.assertEqual(esp32flasher.load_fw_defaults(defaults_src), values)

    def test_apply_fw_settings(self):
        class FakeSerial:
            def __init__(self, replies):
                self.replies = replies
                self.written = []
                self.pending = b''
                self.in_waiting = 0
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def reset_input_buffer(self):
                self.pending = b''
            def flush(self):
                pass
            def write(self, data):
                self.written.append(data)
                self.pending += self.replies.get(data, b'')
            def read(self, count):
                data, self.pending = self.pending[:count], self.pending[count:]
                return data
        config_reply = b'CONFIG {"protocol": "RH", "gain_mode": "MANUAL", "gain": 45, "gain_max": 83}\r\n'
        serial_mod = mock.MagicMock()
        configs = []
        def commands_fn(config):
            configs.append(config)
            return ['GAIN MANUAL 35']
        with mock.patch.dict(sys.modules, {'serial': serial_mod}), \
                mock.patch.object(esp32flasher, 'FW_TEXT_REPLY_SECS', 0.05):
            with mock.patch.object(esp32flasher, 'wait_node_firmware_answers', return_value=True):
                fake = FakeSerial({b'CONFIG?\n': b'load:0x408556b0,len:0x668\r\n' + config_reply,  # (boot-log line skipped)
                                   b'GAIN MANUAL 35\n': b'OK\n', b'CONFIG SAVE\n': b'OK\n'})
                serial_mod.Serial.return_value = fake
                self.assertTrue(esp32flasher.apply_fw_settings('/dev/serial0', commands_fn, lambda t: None))
                self.assertEqual(fake.written, [b'CONFIG?\n', b'GAIN MANUAL 35\n', b'CONFIG SAVE\n'])
                self.assertEqual(configs[0]['gain'], 45)
                fake = FakeSerial({b'CONFIG?\n': config_reply, b'GAIN MANUAL 35\n': b'ERR gain\n'})
                serial_mod.Serial.return_value = fake
                shown = []
                self.assertFalse(esp32flasher.apply_fw_settings('/dev/serial0', commands_fn, shown.append))
                self.assertEqual(shown, ["Error from 'GAIN MANUAL 35' command: ERR gain"])
                self.assertEqual(fake.written, [b'CONFIG?\n', b'GAIN MANUAL 35\n'])
                shown = []
                self.assertFalse(esp32flasher.apply_fw_settings('/dev/serial0', lambda c: [][1], shown.append))
                self.assertTrue(shown[0].startswith("Error applying settings"))
            with mock.patch.object(esp32flasher, 'wait_node_firmware_answers', return_value=False):
                shown = []
                self.assertFalse(esp32flasher.apply_fw_settings('/dev/serial0', commands_fn, shown.append))
                self.assertEqual(shown, ["Node firmware is not answering"])

    def test_wait_node_firmware_answers(self):
        with mock.patch.object(esp32flasher, 'node_firmware_answers', side_effect=[False, False, True]) as ans_mock, \
                mock.patch.object(esp32flasher.time, 'sleep'):
            self.assertTrue(esp32flasher.wait_node_firmware_answers('/dev/ttyACM0', 5.0))
            self.assertEqual(ans_mock.call_count, 3)
        with mock.patch.object(esp32flasher, 'node_firmware_answers', return_value=False):
            self.assertFalse(esp32flasher.wait_node_firmware_answers('/dev/ttyACM0', 0.05))

    def test_run_cmd_output(self):
        lines = []
        ret_val = esp32flasher._run_cmd(  #pylint: disable=protected-access
            [sys.executable, '-c', "import sys; sys.stdout.write('one\\ntwo 10%\\rtwo 100%\\n'); sys.exit(3)"],
            lines.append)
        self.assertEqual(ret_val, 3)
        self.assertEqual(lines, ['one', 'two 100%'])


if __name__ == '__main__':
    unittest.main()

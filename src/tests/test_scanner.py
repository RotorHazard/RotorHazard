'''Tests for the band scanner, using simulated nodes.

python -m unittest discover
'''
import json
import math
import os
import struct
import threading
import time
import unittest
import zlib
from unittest import mock

import gevent
import gevent.lock

from test_server import server  # (sets up the server for testing)
import scan_frequencies
import scanner
import serial_node
import url_port
from RHInterface import RHInterface, RHFEAT_STM32_MODE
from RHRace import RaceStatus
from interface_mapper import InterfaceType
from test_socket_ports import FakeNode, SEATS, WRITE_LENGTHS, free_port, wait_for

SIGNAL_MHZ = 5800


def signal_rssi(freq):
    '''RSSI of the simulated nodes: a signal on 5800 MHz'''
    return int(40 + 80 * math.exp(-((freq - SIGNAL_MHZ) / 10.0) ** 2 / 2))


class FakeRadioNode(FakeNode):
    '''Node whose RSSI depends on its frequency'''

    def __init__(self, port):
        super().__init__(port)
        self.freq_writes = []

    def _reply(self, cmd):
        if cmd == 0x0D:
            return bytes([0, 0x03, 0xE8, signal_rssi(self.freq[self.cur]), 120, 0, 0x03, 0xE8])
        return super()._reply(cmd)


class FakeWidscan(FakeRadioNode):
    '''ESP32-C5 module with Widscan58 firmware'''

    MONITOR_CONFIG = {'gain_mode': 'MANUAL', 'gain': 30, 'nfft': 256, 'mode': 'GROUP', 'spec_every': 4, 'spec_bins': 256,
                      'spec_span_hz': 40000000, 'spec_detector': 1, 'throttle_hz': 1050}

    def __init__(self, port):
        super().__init__(port)
        self.monitor = False
        self.commands = []
        self.polled_in_monitor = False
        self.channels = []
        self.lose_every = 0  # if not zero then each reply of this number is lost
        self.mute = False  # True: no measurements are sent

    def _reply(self, cmd):
        return self._text('Widscan58 C5') if cmd == 0x40 else super()._reply(cmd)

    def _serve(self, conn):
        line = b''
        threading.Thread(target=self._send_frames, args=(conn,), daemon=True).start()
        try:
            while self.running:
                byte = self._recv_exact(conn, 1)
                if not line and not byte.isalpha() or byte[0] in WRITE_LENGTHS and not line and not self.monitor:
                    if self.monitor:
                        self.polled_in_monitor = True
                    self._binary_command(conn, byte[0])
                elif byte != b'\n':
                    line += byte
                else:
                    cmd_str, line = line.decode(), b''
                    self.commands.append(cmd_str)
                    old_frame = self._frame(self.channels) if self.channels else b''
                    reply = 'OK'
                    if cmd_str == 'CONFIG?':
                        reply = 'CONFIG ' + json.dumps({'gain_mode': 'MANUAL', 'gain': 45, 'nfft': 64})
                    elif cmd_str == 'STATUS?':
                        reply = 'STATUS ' + json.dumps(self.MONITOR_CONFIG)
                    elif cmd_str.startswith('PROTOCOL '):
                        self.monitor = cmd_str.endswith('MONITOR')
                    elif cmd_str == 'CHANNELS DEFAULT':
                        self.channels = []
                    elif cmd_str.startswith('CHANNELS '):
                        self.channels = [int(item.split('=')[1]) for item in cmd_str.split()[1:]]
                    # (a measurement of the previous channels may be sent after the reply)
                    if self.lose_every and len(self.commands) % self.lose_every == 0:
                        continue
                    conn.sendall((reply + '\n').encode() + (old_frame if self.monitor else b''))
        except OSError:
            pass

    def _send_frames(self, conn):
        try:
            while self.running:
                time.sleep(0.003)
                if self.monitor and self.channels and not self.mute:
                    conn.sendall(self._frame(self.channels))
        except OSError:
            pass

    def _binary_command(self, conn, cmd):
        if cmd in WRITE_LENGTHS:
            data = self._recv_exact(conn, WRITE_LENGTHS[cmd] + 1)[:-1]
            if cmd == 0x7A:
                self.cur = min(data[0], SEATS - 1)
            elif cmd == 0x51:
                self.freq[self.cur] = int.from_bytes(data, 'big')
            elif cmd == 0x71:
                self.enter_at[self.cur] = data[0]
            elif cmd == 0x72:
                self.exit_at[self.cur] = data[0]
            return
        reply = self._reply(cmd)
        if reply is not None:
            conn.sendall(reply + bytes([sum(reply) & 0xFF]))

    @staticmethod
    def _frame(channels):
        tuned_mhz = (min(channels) + max(channels)) // 2 if len(channels) > 1 else channels[0] - 8
        payload = struct.pack('<IIIIIIHBBBBBB', 1, 1, tuned_mhz * 1000, 0, 0, 0, 0, 45, 0, 1, 1, 0, len(channels))
        for idx, freq in enumerate(channels):
            payload += struct.pack('<BBBB', idx, 0, signal_rssi(freq), 0)
        data = struct.pack('<2sBBH', b'\xa5R', 6, 1, len(payload)) + payload
        return data + struct.pack('<I', zlib.crc32(data))


class FakeSocketIO:
    def __init__(self):
        self.values = {}

    def emit(self, event, data, to=None):
        if event == 'band_scan_data':
            self.values.update(dict(data['values']))


class ScannerTestBase(unittest.TestCase):
    FAKE_CLASS = FakeRadioNode

    def setUp(self):
        url_port._probe_results.clear()
        self.fake = self.FAKE_CLASS(free_port()).start()
        self.url = 'socket://127.0.0.1:{}'.format(self.fake.port)
        self.nodes = serial_node.discover(0, None, ports=[self.url])
        self.assertEqual(len(self.nodes), SEATS)
        with mock.patch.object(RHInterface, 'discover_nodes'):
            self.intf = RHInterface()
        self.intf.nodes = self.nodes
        self.intf.hardware_log_callback = lambda message: None
        for idx, node in enumerate(self.nodes):
            node.index = idx
            node.provider = self.intf
            node.provider_type = InterfaceType.RH
            node.frequency = [5658, 5917][idx]
            node.enter_at_level, node.exit_at_level = 90, 70
            node.api_valid_flag = True
        self.race = mock.Mock(race_status=RaceStatus.READY)
        self.socketio = FakeSocketIO()
        self.scanner = scanner.BandScanner(mock.Mock(race=self.race, interface=self.intf), self.socketio)

    def tearDown(self):
        self.scanner.stop()
        wait_for(lambda: not self.scanner._thread, 10.0)
        for node in self.nodes:
            node.serial.rh_removed = True
        self.nodes[0].serial.close()
        self.fake.stop()

    def peak(self):
        return max(self.socketio.values, key=self.socketio.values.get)

    def wait_stopped(self):
        self.assertTrue(wait_for(lambda: not self.scanner._thread, 10.0))
        self.assertFalse(any(node.scan_hold for node in self.nodes))
        self.assertTrue(wait_for(lambda: self.fake.freq == [node.frequency for node in self.nodes], 2.0), self.fake.freq)


class NodeScanTest(ScannerTestBase):
    def setUp(self):
        super().setUp()
        for node in self.nodes:  # (on an S32_BPill)
            node.rhfeature_flags = RHFEAT_STM32_MODE

    def test_frequencies(self):
        freqs = scanner.node_scan_frequencies()
        gaps = [after - before for before, after in zip(freqs, freqs[1:])]
        self.assertGreater(min(gaps), 0)
        self.assertLessEqual(max(gaps), 13)
        self.assertTrue(set(scanner.channel_frequencies(scanner.NODE_BANDS)) <= set(freqs))

    def test_labels(self):
        self.assertEqual(scanner.labeled_frequencies([5880, 5658, 5885, 5875]),
                         [[5880, 'R7', 'R', 'F8'], [5658, 'R1', 'LR', None], [5885, 'E5', 'R', None], [5875, None, 'R', None]])
        pairs = [item for item in scanner.labeled_frequencies(scanner.node_scan_frequencies()) if item[3]]
        self.assertEqual([item[0] for item in pairs], [5880])

    def test_config_script(self):
        with open(scan_frequencies.CONFIG_SCRIPT_PATH) as script_file:
            self.assertEqual(script_file.read(), scan_frequencies.config_script(),
                             "run 'python scan_frequencies.py' in src/server to update the file")

    def test_file_list(self):
        with open(os.path.join(scan_frequencies.PAGE_DIR, 'files.json')) as list_file:
            listed = json.load(list_file)
        self.assertEqual(sorted(listed + ['files.json', 'sw.js']), scan_frequencies.page_files())

    def test_build_number(self):
        self.assertEqual(scan_frequencies.read_build()[1], scan_frequencies.page_files_hash(),
                         "run 'python scan_frequencies.py' in src/server to increment the build number")

    def test_bands(self):
        self.assertEqual([scanner.view_bands(freq) for freq in (5362, 5621, 5640, 5658, 5917, 5982)],
                         ['L', 'LR', 'LR', 'LR', 'R', ''])
        with mock.patch.object(self.intf, 'scan_dwell_secs', return_value=0.001):
            self.scanner.open_viewer('a', bands='R')
            in_band = {freq for freq in scanner.node_scan_frequencies() if 'R' in scanner.view_bands(freq)}
            self.assertTrue(wait_for(lambda: set(self.socketio.values) == in_band, 20.0))
            gevent.sleep(0.5)
            self.assertEqual(set(self.socketio.values), in_band)
            self.scanner.set_bands('a', 'L')
            self.assertTrue(wait_for(lambda: 5362 in self.socketio.values, 10.0))

    def test_single_frequency(self):
        with mock.patch.object(self.intf, 'scan_dwell_secs', return_value=0.001):
            self.scanner.open_viewer('a', bands='freq', freq=5701)
            self.assertTrue(wait_for(lambda: self.socketio.values, 5.0))
            gevent.sleep(0.5)
            self.assertEqual(set(self.socketio.values), {5701})
            # along with a band shown on another page, on every pass
            self.scanner.open_viewer('b', bands='R')
            self.assertEqual(self.scanner._active_bands(), ({'R'}, {5701}))
            self.assertTrue(wait_for(lambda: {5658, 5701, 5917} <= set(self.socketio.values), 20.0))
            self.scanner.close_viewer('b')
            for freq in (None, 4999, 6002, '5800'):  # not valid
                self.scanner.set_bands('a', 'freq', freq)
                self.assertEqual(self.scanner._active_bands(), ({'L', 'R'}, set()))

    def test_scan(self):
        with mock.patch.object(self.intf, 'scan_dwell_secs', return_value=0.001):
            self.scanner.open_viewer('a')
            count = len([freq for freq in scanner.node_scan_frequencies() if scanner.view_bands(freq)])
            self.assertTrue(wait_for(lambda: len(self.socketio.values) == count, 20.0), len(self.socketio.values))
            self.assertLessEqual(abs(self.peak() - SIGNAL_MHZ), 6)
            self.assertEqual(self.scanner.get_status()['selected'], 1)
            self.assertFalse(self.scanner.get_status()['mock_only'])
            self.assertFalse(self.nodes[0].scan_hold)
            self.assertEqual(self.fake.freq[0], 5658)  # other node not changed
            # a frequency assigned meanwhile is set when scanning ends
            self.intf.set_frequency(1, 5880)
            self.scanner.close_viewer('a')
            self.wait_stopped()
            self.assertEqual(self.fake.freq[1], 5880)
            self.assertEqual(self.fake.exit_at[1], 70)

    def test_passes(self):
        sweeps = []
        def sweep(source, freqs):
            sweeps.append(freqs)
            gevent.sleep(0.01)
            yield {freqs[0]: 50}
        with mock.patch.object(scanner.NodeSource, 'sweep', sweep):
            self.scanner.open_viewer('a', bands='R')
            self.assertTrue(wait_for(lambda: len(sweeps) >= 7, 5.0))
            self.scanner.close_viewer('a')
            self.wait_stopped()
        in_band = [freq for freq in scanner.node_scan_frequencies() if 'R' in scanner.view_bands(freq)]
        channels = [freq for freq in in_band if freq in scanner.channel_frequencies(scanner.NODE_BANDS)]
        self.assertLess(len(channels), len(in_band))
        self.assertEqual(sweeps[:7], [in_band, channels, channels, in_band, channels, channels, in_band])

    def test_dwell(self):
        # a node sends 25 bits (0.9 ms each) to the RX5808, waits 2 and then 35 ms, and needs 128 readings of the new frequency
        self.nodes[0].loop_time = 1024
        self.assertGreater(self.intf.scan_dwell_secs(self.nodes[0]), (25 * 0.9 + 2 + 35 + 128 * 1.024) / 1000 + 0.005)

    def test_restore_retried(self):
        node, calls = self.nodes[1], []
        set_value_fn = self.intf.set_and_validate_value_16
        def set_value(*args):
            calls.append(args[3])
            return 5800 if len(calls) == 1 else set_value_fn(*args)  # (the first one is not confirmed)
        self.intf.scan_begin(node)
        self.intf.scan_tune(node, 5800)
        with mock.patch.object(self.intf, 'set_and_validate_value_16', set_value):
            self.intf.scan_end(node)
        self.assertEqual(calls, [5917, 5917])
        self.assertEqual(node.frequency, 5917)
        self.assertTrue(wait_for(lambda: self.fake.freq[1] == 5917, 1.0))

    def test_default_node(self):
        self.assertIs(self.scanner.default_node(), self.nodes[1])
        self.nodes[0].frequency = 0
        self.assertIs(self.scanner.default_node(), self.nodes[0])
        self.nodes[1].frequency = 0
        self.assertIs(self.scanner.default_node(), self.nodes[1])

    def test_race(self):
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: self.nodes[1].scan_hold, 3.0))
        self.scanner.prepare_race()
        # hardware is ready for the race when the function returns
        self.assertFalse(self.nodes[1].scan_hold)
        self.assertTrue(wait_for(lambda: self.fake.freq[1] == 5917, 1.0))
        self.race.race_status = RaceStatus.RACING
        self.scanner.emit_status()
        gevent.sleep(1.0)
        self.assertFalse(self.nodes[1].scan_hold)
        self.assertEqual(self.scanner.get_status()['state'], 'race')
        self.race.race_status = RaceStatus.DONE
        self.assertTrue(wait_for(lambda: self.nodes[1].scan_hold, 3.0))

    def test_race_node_without_frequency(self):
        self.nodes[1].frequency = 0
        self.race.race_status = RaceStatus.RACING
        # on a processor of its own
        with mock.patch.object(self.nodes[1], 'multi_node_index', -1):
            self.assertFalse(self.scanner.race_conflict(self.scanner._get_source()))
        # on an S32_BPill, even if none of its nodes are in the race
        self.assertTrue(self.scanner.race_conflict(self.scanner._get_source()))
        self.nodes[0].frequency = 0
        self.assertTrue(self.scanner.race_conflict(self.scanner._get_source()))
        # on an ESP32-C5
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        self.assertFalse(self.scanner.race_conflict(self.scanner._get_source()))
        self.nodes[0].frequency = 5658
        self.assertTrue(self.scanner.race_conflict(self.scanner._get_source()))

    def test_viewers(self):
        self.scanner.open_viewer('a')
        self.scanner.open_viewer('b')
        self.assertTrue(wait_for(lambda: self.nodes[1].scan_hold, 3.0))
        self.scanner.close_viewer('a')
        gevent.sleep(0.6)
        self.assertTrue(self.nodes[1].scan_hold)
        self.scanner.set_paused('b', True)
        self.wait_stopped()
        self.scanner.set_paused('b', False)
        self.assertTrue(wait_for(lambda: self.nodes[1].scan_hold, 3.0))
        self.scanner.stop()
        self.wait_stopped()
        self.scanner.start()
        self.assertTrue(wait_for(lambda: self.nodes[1].scan_hold, 3.0))


class WidscanScanTest(ScannerTestBase):
    FAKE_CLASS = FakeWidscan

    def test_frequencies(self):
        freqs = scanner.c5_scan_frequencies()
        node_freqs = [freq for freq in scanner.node_scan_frequencies() if 5345 <= freq <= 5945]
        channels = scanner.channel_frequencies(scanner.NODE_BANDS)
        self.assertEqual(freqs, sorted(set(freqs)))
        self.assertTrue(set(node_freqs) <= set(freqs))
        self.assertTrue(set(channels) <= set(freqs))
        for freq in set(freqs) - set(node_freqs):
            self.assertGreaterEqual(min(abs(freq - chan_freq) for chan_freq in channels), 5)

    def test_groups(self):
        source = scanner.Widscan58Source(self.intf, self.nodes)
        for bands in ('L', 'R', 'LR'):
            freqs = [freq for freq in source.freqs if set(bands) & set(scanner.view_bands(freq))]
            groups = source.groups(freqs)
            self.assertEqual(sorted(freq for group in groups for freq in group), freqs)
            for group, next_group in zip(groups, groups[1:] + groups[:1]):
                self.assertLessEqual(len(group), 8)
                self.assertLessEqual(group[-1] - group[0], 40)
                # measurements for a group can't be taken as being for the next one
                self.assertGreater(abs(next_group[0] - group[0]), 60)

    def test_scan(self):
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        start = time.monotonic()
        self.scanner.open_viewer('a')
        freqs = scanner.c5_scan_frequencies()
        self.assertTrue(wait_for(lambda: len(self.socketio.values) == len(freqs), 10.0), len(self.socketio.values))
        self.assertLess(time.monotonic() - start, 5.0)
        # (a wrong value here means a measurement was taken as being for other frequencies)
        self.assertEqual(self.socketio.values, {freq: signal_rssi(freq) for freq in freqs})
        self.assertEqual(self.scanner.get_status()['type'], 'esp32')
        self.assertIn('GAIN MANUAL 45', self.fake.commands)  # gain used as a node
        # normal node access is held off
        self.assertIsNone(self.nodes[0].read_block(self.intf, 0x0D, 8))
        self.intf.set_frequency(0, 5732)
        self.scanner.close_viewer('a')
        self.wait_stopped()
        self.assertFalse(self.fake.monitor)
        self.assertFalse(self.fake.polled_in_monitor)
        self.assertEqual(self.fake.commands[-7:], ['CHANNELS DEFAULT', 'GAIN MANUAL 30', 'FFT 256', 'MODE GROUP',
                                                   'SPEC 4 256 40000000 MAX', 'THROTTLE 1050', 'PROTOCOL RH'])
        self.assertFalse(any('SAVE' in cmd_str or 'RESET' in cmd_str for cmd_str in self.fake.commands))
        self.assertIsNotNone(self.nodes[0].read_block(self.intf, 0x0D, 8))

    def test_race(self):
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: self.socketio.values, 5.0))
        self.scanner.prepare_race()
        self.assertFalse(self.fake.monitor)
        self.assertFalse(self.nodes[0].scan_hold)
        self.assertIsNotNone(self.nodes[0].read_block(self.intf, 0x0D, 8))
        self.race.race_status = RaceStatus.RACING
        self.assertEqual(self.scanner.get_status()['state'], 'race')

    def test_single_frequency(self):
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        self.scanner.open_viewer('a', bands='freq', freq=5801)
        self.assertTrue(wait_for(lambda: self.socketio.values, 5.0))
        self.assertEqual(self.socketio.values, {5801: signal_rssi(5801)})
        # outside the range of the module: not scanned, and other greenlets still run
        self.scanner.set_bands('a', 'freq', 5300)
        gevent.sleep(0.3)
        self.socketio.values.clear()
        start = time.monotonic()
        gevent.sleep(0.3)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(self.socketio.values, {})
        self.assertEqual(self.scanner.get_status()['state'], 'scanning')
        self.scanner.set_bands('a', 'freq', 5732)
        self.assertTrue(wait_for(lambda: 5732 in self.socketio.values, 5.0))

    def test_lost_replies(self):
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        self.fake.lose_every = 5
        self.scanner.open_viewer('a')
        freqs = scanner.c5_scan_frequencies()
        with mock.patch.object(scanner.logger, 'warning') as warning_fn:
            self.assertTrue(wait_for(lambda: len(self.socketio.values) == len(freqs), 15.0), len(self.socketio.values))
            self.assertEqual(self.socketio.values, {freq: signal_rssi(freq) for freq in freqs})
            self.scanner.close_viewer('a')
            self.wait_stopped()
        warning_fn.assert_not_called()
        self.assertFalse(self.fake.monitor)

    def test_no_data(self):
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        self.fake.mute = True
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: self.scanner.get_status()['state'] == 'error', 5.0))
        self.assertFalse(self.nodes[0].scan_hold)
        self.assertTrue(wait_for(lambda: not self.fake.monitor, 1.0))

    def test_connection_lost(self):
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: self.socketio.values, 5.0))
        self.fake.stop()
        self.assertTrue(wait_for(lambda: not self.nodes[0].scan_hold, 5.0))
        self.assertTrue(self.nodes[0].serial.rh_reopen_pending)
        self.assertFalse(self.nodes[0].serial.rh_scan_hold)


class TimedList(list):
    '''List that has the time when each item was last set'''
    def __init__(self, items):
        super().__init__(items)
        self.set_times = [0] * len(items)

    def __setitem__(self, idx, value):
        super().__setitem__(idx, value)
        self.set_times[idx] = time.monotonic()


class FakeSeatsModule(FakeRadioNode):
    '''ESP32-C5 module with FPVGate firmware: the RSSI of a seat is 1 for a while after it is tuned'''
    SETTLE_SECS = 0.095

    def __init__(self, port):
        super().__init__(port)
        self.freq = TimedList(self.freq)

    def _reply(self, cmd):
        reply = super()._reply(cmd)
        if cmd == 0x0D and time.monotonic() < self.freq.set_times[self.cur] + self.SETTLE_SECS:
            reply = reply[:3] + bytes([1]) + reply[4:]
        return reply


class SeatsScanTest(ScannerTestBase):
    FAKE_CLASS = FakeSeatsModule

    def test_scan(self):
        self.nodes[0].firmware_proctype_str = 'c5mkaio'
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: len(self.socketio.values) >= 30, 10.0))
        self.assertIsInstance(self.scanner._source, scanner.C5SeatsSource)
        self.scanner.close_viewer('a')
        self.wait_stopped()
        self.assertGreater(min(self.socketio.values.values()), 1)
        self.assertTrue(all(rssi == signal_rssi(freq) for freq, rssi in self.socketio.values.items()))

    def test_single_unsupported_frequency(self):
        self.nodes[0].firmware_proctype_str = 'c5mkaio'
        with mock.patch.object(self.intf, 'scan_read_frequency', return_value=5658):  # (the seat stays on this one)
            self.scanner.open_viewer('a', bands='freq', freq=5925)
            gevent.sleep(1.0)
            self.assertIsInstance(self.scanner._source, scanner.C5SeatsSource)
            self.assertEqual(self.socketio.values, {})

    def test_no_reading(self):
        self.fake.SETTLE_SECS = 100
        source = scanner.C5SeatsSource(self.intf, self.nodes)
        start_time = time.monotonic()
        self.assertEqual(source.measure_nodes([(self.nodes[0], 5800)]), {})
        self.assertLess(time.monotonic() - start_time, 1.5)

    def test_passes(self):
        source = scanner.C5SeatsSource(self.intf, self.nodes)
        freqs = [freq for freq in source.freqs if 5640 <= freq <= 5700]
        self.assertEqual(source.pass_freqs(freqs, 0), freqs)
        self.assertEqual(source.pass_freqs(freqs, 1), [5645, 5658, 5665, 5685, 5695])
        self.assertEqual(source.pass_freqs(freqs, 2), [5645, 5658, 5665, 5685, 5695])
        self.assertEqual(source.pass_freqs(freqs, 3), freqs)


class FakeGateModule(FakeRadioNode):
    '''ESP32-C5 module with FPVGate firmware, with its scanner mode'''
    MIN_DB, MAX_DB = -10.0, 53.8
    MAX_SEAT_MHZ = 5917  # higher frequencies are not supported by the seats
    SCANNER_GAIN = 25

    def __init__(self, port):
        super().__init__(port)
        self.scanning = False
        self.scan_mode = 'fast'
        self.commands = []
        self.pilots = [5658, 5695]
        self.gain = self.SCANNER_GAIN
        self.lose_every = 0  # if not zero then each 'pilots' command of this number is lost
        self.mute = False  # True: no data is sent in scanner mode

    def _reply(self, cmd):
        return self._text('c5mkaio') if cmd == 0x40 else super()._reply(cmd)

    @staticmethod
    def frame(frame_type, payload):
        data = frame_type + struct.pack('<H', len(payload)) + payload
        return b'\xa5\x5a' + data + struct.pack('<H', scanner.FPVGateSource.crc16(data))

    def record(self, pilots):
        levels = b''.join(struct.pack('<IhhHBBBB', 0, round((self.MIN_DB + (signal_rssi(freq) * 4 + 2) * \
                          (self.MAX_DB - self.MIN_DB) / 1023) * 100), 0, freq, self.gain, 0, 0, 0) for freq in pilots)
        return self.frame(b'R', struct.pack('<HBBII', 0, len(pilots), 0, 0, 0) + levels)

    def _serve(self, conn):
        line = b''
        threading.Thread(target=self._send_records, args=(conn,), daemon=True).start()
        try:
            while self.running:
                byte = self._recv_exact(conn, 1)
                if byte == b'\x22' and self.scanning:  # (its seats are reset)
                    self.scanning = False
                    self.freq, self.enter_at, self.exit_at, self.cur = [5658, 5695], [90] * SEATS, [80] * SEATS, 0
                if byte[0] in WRITE_LENGTHS and not self.scanning:
                    data = self._recv_exact(conn, WRITE_LENGTHS[byte[0]] + 1)[:-1]
                    if byte[0] == 0x7A:
                        self.cur = min(data[0], SEATS - 1)
                    elif byte[0] == 0x51:
                        if int.from_bytes(data, 'big') <= self.MAX_SEAT_MHZ:
                            self.freq[self.cur] = int.from_bytes(data, 'big')
                    elif byte[0] == 0x71:
                        self.enter_at[self.cur] = data[0]
                    elif byte[0] == 0x72:
                        self.exit_at[self.cur] = data[0]
                elif byte == b'\n':
                    self._text_command(conn, line.decode('ascii', 'replace'))
                    line = b''
                elif self.scanning or byte.isalpha() or byte == b' ':
                    line += byte
                else:
                    line = b''
                    reply = self._reply(byte[0])
                    if reply is not None:
                        conn.sendall(reply + bytes([sum(reply) & 0xFF]))
        except OSError:
            pass

    def _text_command(self, conn, line):
        self.commands.append(line)
        cmd, _, arg = line.partition(' ')
        reply = line
        if line == 'scan on':
            self.scanning = True
        elif cmd == 'gain':
            self.gain = int(arg)
        elif cmd == 'pilots':
            if self.lose_every and len(self.commands) % self.lose_every == 0:
                return
            self.pilots = [int(freq) for freq in arg.split(',')]
        if cmd in ('status', 'pilots'):
            reply = 'pilots {}\ngain {} (max 89)  offset 10 MHz\nscanmode {}  tune pll\n'.format( \
                        ','.join(str(freq) for freq in self.pilots), self.gain, self.scan_mode)
        if self.scanning and not self.mute:
            conn.sendall(self.frame(b'T', reply.encode()))
            if cmd in ('status', 'pilots'):
                conn.sendall(self.frame(b'T', 'node idle: ERR_FREQ 0 MHz gain 30  map {}..{} dB  uart\n'.format( \
                                                  self.MIN_DB, self.MAX_DB).encode()))

    def _send_records(self, conn):
        try:
            while self.running:
                time.sleep(0.002)
                if self.scanning and not self.mute:
                    conn.sendall(self.record(self.pilots))
        except OSError:
            pass


class GateScanTest(ScannerTestBase):
    FAKE_CLASS = FakeGateModule

    def setUp(self):
        super().setUp()
        self.nodes[0].firmware_proctype_str = 'c5mkaio'

    def scan(self):
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: 5658 in self.socketio.values and 5917 in self.socketio.values, 10.0))
        self.assertIsInstance(self.scanner._source, scanner.FPVGateSource)
        self.scanner.close_viewer('a')
        self.wait_stopped()
        self.assertFalse(self.fake.scanning)
        self.assertEqual((self.fake.enter_at, self.fake.exit_at), ([90] * SEATS, [70] * SEATS))
        self.assertTrue(all(abs(rssi - signal_rssi(freq)) <= 1 for freq, rssi in self.socketio.values.items()))

    def test_scan(self):
        self.scan()
        self.assertEqual(self.fake.commands[:3], ['scan on', 'status', 'gain 30'])
        self.assertEqual(self.fake.commands[-2:], ['gain 25', 'pilots 5658,5695'])
        self.assertFalse(self.nodes[0].serial.rh_scan_hold)

    def test_lost_commands(self):
        self.fake.lose_every = 5
        self.scan()

    def test_no_fast_mode(self):
        self.fake.scan_mode = 'full'
        self.scan()  # (using its seats)
        self.assertFalse(any(cmd.startswith('pilots') for cmd in self.fake.commands[:-1]))

    def test_no_scanner_mode(self):
        self.fake.mute = True
        self.scan()

    def test_race(self):
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: self.socketio.values, 5.0))
        self.scanner.prepare_race()
        self.assertFalse(self.fake.scanning)
        self.assertTrue(wait_for(lambda: self.fake.freq == [5658, 5917], 1.0))

    def test_sample_mode(self):
        self.scanner.open_viewer('a', bands='R')
        self.assertTrue(wait_for(lambda: 5945 in self.socketio.values, 10.0))
        self.assertEqual(self.scanner.get_status()['sample_mode'], 'scanner')
        self.scanner.set_sample_mode('other')
        self.assertIsInstance(self.scanner._source, scanner.FPVGateSource)
        self.scanner.set_sample_mode('race')
        self.assertEqual(self.scanner.get_status()['sample_mode'], 'race')
        self.assertTrue(wait_for(lambda: type(self.scanner._source) is scanner.C5SeatsSource, 3.0))
        self.assertFalse(self.fake.scanning)
        self.socketio.values.clear()
        self.assertTrue(wait_for(lambda: 5917 in self.socketio.values, 15.0))
        source = self.scanner._source
        self.assertTrue(wait_for(lambda: 5945 in source.checked_freqs, 3.0))
        self.assertEqual({freq for freq, flag in source.checked_freqs.items() if not flag}, {5925, 5930, 5935, 5940, 5945})
        self.assertLessEqual(max(self.socketio.values), 5917)
        self.assertTrue(all(rssi == signal_rssi(freq) for freq, rssi in self.socketio.values.items()))
        self.scanner.set_sample_mode('scanner')
        self.assertTrue(wait_for(lambda: 5945 in self.socketio.values, 5.0))
        self.scanner.close_viewer('a')
        self.wait_stopped()

    def test_frames(self):
        source = scanner.FPVGateSource(self.intf, self.nodes)
        record = self.fake.record([5800, 5917])
        bad_record = record[:20] + bytes([record[20] ^ 1]) + record[21:]
        data = b'\x25\x24\xa5' + record + bad_record + b'\xa5\x5a' + record
        frames = []
        for pos in range(0, len(data), 7):
            with mock.patch.object(self.nodes[0], 'raw_read', return_value=data[pos:pos+7]):
                frames += source.read_frames()
        self.assertEqual([frame_type for frame_type, _ in frames], [b'R'] * 2)
        self.assertEqual([freq for freq, _ in source.parse_record(frames[1][1])], [5800, 5917])


class GenericScanBase(ScannerTestBase):
    '''ESP32-C5 module with firmware that is not recognized'''
    def setUp(self):
        super().setUp()
        self.nodes[0].firmware_proctype_str = 'c5_generic'

    def scan(self):
        self.socketio.values.clear()
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: 5658 in self.socketio.values and 5917 in self.socketio.values, 15.0))
        source = self.scanner._source
        self.assertIsInstance(source, scanner.GenericC5Source)
        status = self.scanner.get_status()
        self.assertEqual((status['type'], status['source']), ('esp32', 'c5_generic ({})'.format(self.url)))
        self.scanner.close_viewer('a')
        self.wait_stopped()
        self.assertEqual((self.fake.enter_at, self.fake.exit_at), ([90] * SEATS, [70] * SEATS))
        self.assertFalse(self.nodes[0].serial.rh_scan_hold)
        self.assertTrue(all(abs(rssi - signal_rssi(freq)) <= 1 for freq, rssi in self.socketio.values.items()))
        return source


class GenericSeatsScanTest(GenericScanBase):
    FAKE_CLASS = FakeSeatsModule

    def test_scan(self):
        self.assertFalse(self.scanner.get_status()['scanner_mode'])  # (not known yet)
        self.assertIsNone(self.scan().mode_source)
        self.assertFalse(self.scanner.get_status()['scanner_mode'])
        # not checked again
        with mock.patch.object(scanner.C5ScannerSource, 'open') as open_fn:
            self.scan()
            open_fn.assert_not_called()
        # checked again after a reconnect
        self.nodes[0].serial.rh_reopen_count = 1
        self.assertEqual(scanner.C5ScannerSource.checked_modes(self.nodes[0]), {})

    def test_race_sample_mode(self):
        self.scanner.set_sample_mode('race')
        self.assertTrue(self.scanner.get_status()['scanner_mode'])  # (so that the other mode can be selected)
        self.scanner.set_sample_mode('scanner')
        self.scan()
        self.scanner.set_sample_mode('race')
        self.assertFalse(self.scanner.get_status()['scanner_mode'])

    def test_race(self):
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: self.socketio.values, 10.0))
        self.scanner.prepare_race()
        self.assertFalse(self.nodes[0].scan_hold)
        self.assertTrue(wait_for(lambda: self.fake.freq == [5658, 5917], 1.0))

    def test_modules(self):
        interface = self.intf
        def make_module(proctype, flags=0):
            nodes = [mock.Mock(provider=interface, api_level=36, firmware_proctype_str=proctype if idx == 0 else None,
                               multi_node_index=idx, rhfeature_flags=flags, serial=None) for idx in range(2)]
            nodes[0].serial = nodes[1].serial = mock.Mock(port='COM1', rh_reopen_pending=False)
            return nodes
        generic, bpill = make_module('c5_generic'), make_module(None, RHFEAT_STM32_MODE)
        widscan, gate = make_module('Widscan58 c5'), make_module('xiaoc5')
        def found(*modules):
            with mock.patch.object(self.scanner._racecontext, 'interface', mock.Mock(nodes=sum(modules, []))):
                return [nodes for _, nodes in self.scanner._c5_modules()]
        self.assertEqual(found(generic, bpill, widscan, gate), [widscan, gate, generic])
        self.assertEqual(found(bpill), [])


class GenericGateScanTest(GenericScanBase):
    FAKE_CLASS = FakeGateModule

    def test_scan(self):
        self.assertIsInstance(self.scan().mode_source, scanner.FPVGateSource)
        self.assertTrue(self.scanner.get_status()['scanner_mode'])
        self.assertFalse(self.fake.scanning)


class GenericWidscanScanTest(GenericScanBase):
    FAKE_CLASS = FakeWidscan

    def test_scan(self):
        self.assertIsInstance(self.scan().mode_source, scanner.Widscan58Source)
        self.assertTrue(self.scanner.get_status()['scanner_mode'])
        self.assertFalse(self.fake.monitor)
        # goes directly to the mode that was found
        self.fake.commands.clear()
        self.scan()
        self.assertNotIn('scan on', self.fake.commands)


class WidscanNoMonitorTest(ScannerTestBase):
    '''Module with Widscan58 firmware that does not answer text commands'''
    FAKE_CLASS = FakeSeatsModule

    def test_scan(self):
        self.nodes[0].firmware_proctype_str = 'Widscan58 C5'
        self.assertTrue(self.scanner.get_status()['scanner_mode'])
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: len(self.socketio.values) >= 10, 10.0))
        self.assertIsInstance(self.scanner._source, scanner.Widscan58Source)
        self.assertFalse(self.scanner.get_status()['scanner_mode'])
        self.scanner.close_viewer('a')
        self.wait_stopped()
        self.assertTrue(all(rssi == signal_rssi(freq) for freq, rssi in self.socketio.values.items()))


class FakeBPill(FakeRadioNode):
    '''S32_BPill with firmware that does not report its type'''
    def _reply(self, cmd):
        return bytes([0, RHFEAT_STM32_MODE]) if cmd == 0x11 else super()._reply(cmd)


class AddedPortTest(ScannerTestBase):
    '''Scanning with a node on a port that is not one of the timer's'''
    FAKE_CLASS = FakeBPill

    def setUp(self):
        super().setUp()
        for node in self.nodes:
            node.rhfeature_flags = RHFEAT_STM32_MODE
        self.added = FakeBPill(free_port()).start()
        self.added_url = 'socket://127.0.0.1:{}'.format(self.added.port)
        self.added_freq = list(self.added.freq)

    def tearDown(self):
        self.scanner.set_port(None)
        super().tearDown()
        self.added.stop()

    def is_open(self):
        return bool(self.scanner._scan_port and self.scanner._scan_port.is_usable())

    def test_scan(self):
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(lambda: self.socketio.values, 5.0))
        self.scanner.set_port(self.added_url)
        self.assertTrue(wait_for(lambda: self.added.freq_writes or self.added.freq != self.added_freq, 5.0))
        self.assertTrue(wait_for(lambda: self.fake.freq == [node.frequency for node in self.nodes], 2.0))
        status = self.scanner.get_status()
        self.assertEqual((status['state'], status['type'], status['port']), ('scanning', 'node', self.added_url))
        self.assertIn(self.added_url, status['source'])
        self.assertEqual(status['nodes'], [])
        self.assertEqual(self.intf.nodes, self.nodes)
        self.socketio.values.clear()
        self.assertTrue(wait_for(lambda: self.socketio.values, 5.0))
        self.assertTrue(all(rssi == signal_rssi(freq) for freq, rssi in self.socketio.values.items()))
        self.race.race_status = RaceStatus.RACING  # (not used by the race)
        self.assertEqual(self.scanner.get_status()['state'], 'scanning')
        # the port is closed when the page is closed, with the frequency of the node restored
        self.scanner.close_viewer('a')
        self.assertTrue(wait_for(lambda: not self.scanner._thread, 10.0))
        self.assertFalse(self.is_open())
        self.assertTrue(wait_for(lambda: self.added.freq == self.added_freq, 2.0), self.added.freq)
        # and opened again with it
        self.scanner.open_viewer('a')
        self.assertTrue(wait_for(self.is_open, 10.0))

    def test_no_node(self):
        self.scanner.open_viewer('a')
        bad_url = 'socket://127.0.0.1:{}'.format(free_port())
        with mock.patch.object(serial_node, 'discover', wraps=serial_node.discover) as discover_fn:
            with self.assertRaises(IOError):
                self.scanner.set_port(bad_url)
            gevent.sleep(0.5)
        self.assertEqual(discover_fn.call_count, 1)
        self.assertIsNone(self.scanner.get_status()['port'])
        self.scanner.set_port(self.added_url)
        with self.assertRaises(IOError):
            self.scanner.set_port(bad_url)
        self.assertEqual(self.scanner.get_status()['port'], self.added_url)
        self.assertTrue(wait_for(self.is_open, 10.0))

    def test_released(self):
        self.scanner.open_viewer('a')
        self.scanner.set_port(self.added_url)
        scan_port = self.scanner._scan_port
        self.scanner.release_ports([self.url])
        self.assertTrue(self.is_open())
        self.scanner.release_ports([self.added_url])
        self.assertFalse(scan_port.nodes)
        self.assertIsNone(self.scanner.get_status()['port'])
        self.assertTrue(wait_for(lambda: self.scanner._source and self.scanner._source.scan_port is None, 5.0))

    def test_connection_lost(self):
        self.scanner.open_viewer('a')
        self.scanner.set_port(self.added_url)
        self.assertTrue(wait_for(lambda: self.scanner._source and self.scanner._source.scan_port, 5.0))
        node = self.scanner._scan_port.nodes[0]
        node.handle_port_error(self.scanner._scan_port.interface, 'test')
        self.added.monitor = False  # (as after the module is unplugged)
        self.assertTrue(wait_for(lambda: self.is_open() and self.scanner._scan_port.nodes[0] is not node, 15.0))
        self.assertTrue(wait_for(lambda: self.scanner.get_status()['state'] == 'scanning', 5.0))


class AddedC5PortTest(AddedPortTest):
    '''The same with an ESP32-C5 module'''
    test_scan = test_no_node = test_released = None

    def setUp(self):
        super().setUp()
        self.added.stop()
        self.added = FakeWidscan(free_port()).start()
        self.added_url = 'socket://127.0.0.1:{}'.format(self.added.port)

    def test_module(self):
        self.scanner.open_viewer('a')
        self.scanner.set_port(self.added_url)
        self.assertTrue(wait_for(lambda: isinstance(self.scanner._source, scanner.Widscan58Source), 5.0))
        self.socketio.values.clear()
        self.assertTrue(wait_for(lambda: len(self.socketio.values) >= 30, 10.0))
        self.scanner.set_sample_mode('race')
        self.assertTrue(wait_for(lambda: isinstance(self.scanner._source, scanner.C5SeatsSource), 5.0))
        self.assertEqual(self.scanner.get_status()['type'], 'esp32')


class AddedGenericPortTest(AddedPortTest):
    '''The same with an ESP32-C5 module with firmware that is not recognized'''
    test_scan = test_no_node = test_released = None

    def setUp(self):
        super().setUp()
        self.added.stop()
        self.added = FakeSeatsModule(free_port()).start()
        self.added_url = 'socket://127.0.0.1:{}'.format(self.added.port)

    def test_module(self):
        self.scanner.open_viewer('a')
        self.scanner.set_port(self.added_url)
        self.assertTrue(wait_for(lambda: isinstance(self.scanner._source, scanner.GenericC5Source), 5.0))
        self.socketio.values.clear()
        self.assertTrue(wait_for(lambda: len(self.socketio.values) >= 10, 15.0))
        self.assertTrue(all(rssi == signal_rssi(freq) for freq, rssi in self.socketio.values.items()))
        status = self.scanner.get_status()
        self.assertEqual((status['type'], status['port'], status['scanner_mode']), ('esp32', self.added_url, False))


class ServerScanTest(unittest.TestCase):
    '''Scanning via the server's socket messages, with mock nodes'''

    def setUp(self):
        server.rh_program_initialize(reg_endpoints_flag=False)
        self.client = server.SOCKET_IO.test_client(server.APP)

    def tearDown(self):
        if self.client.is_connected():
            self.client.disconnect()

    def test_page_open_and_closed(self):
        nodes = server.RaceContext.interface.nodes
        for node in nodes:
            node.frequency = 5800 if node.index else 5658
        nodes[5].frequency = 0
        status = self.client.emit('band_scan_open', {}, callback=True)
        self.assertEqual(status['selected'], 5)
        self.assertEqual(len(status['nodes']), 8)
        self.assertTrue(status['mock_only'])
        self.assertTrue(wait_for(lambda: nodes[5].scan_hold, 3.0))
        self.client.emit('band_scan_node', {'node': 2})
        self.assertTrue(wait_for(lambda: nodes[2].scan_hold and not nodes[5].scan_hold, 3.0))
        gevent.sleep(0.5)
        self.assertIn('band_scan_data', [msg['name'] for msg in self.client.get_received()])
        self.client.disconnect()
        self.assertTrue(wait_for(lambda: not any(node.scan_hold for node in nodes), 3.0))
        self.assertTrue(wait_for(lambda: not server.RaceContext.band_scanner._thread, 3.0))

    def test_mock_levels(self):
        nodes = server.RaceContext.interface.nodes
        with mock.patch.object(nodes[0].provider, 'update'):  # (keeps the levels set below)
            gevent.sleep(0.1)
            for node in nodes:
                node.frequency = [5658, 5732, 5732, 5880][node.index % 4]
                node.current_rssi = 60 + node.index
            self.client.emit('band_scan_open', {'bands': 'R'}, callback=True)
            def latest():
                msgs = [msg for msg in self.client.get_received() if msg['name'] == 'band_scan_data']
                return dict(msgs[-1]['args'][0]['values']) if msgs else {}
            gevent.sleep(0.5)
            values = latest()
            self.assertEqual({freq: rssi for freq, rssi in values.items() if rssi}, {5658: 60, 5732: 61, 5880: 63})
            self.assertEqual(values[5800], 0)
            nodes[0].current_rssi = 150
            gevent.sleep(0.5)
            self.assertEqual(latest()[5658], 150)

    def test_port(self):
        self.client.emit('band_scan_open', {}, callback=True)
        url = 'socket://127.0.0.1:{}'.format(free_port())
        self.assertIn(url, self.client.emit('band_scan_port', {'port': url}, callback=True)['error'])
        with mock.patch.dict(server.RaceContext.serverconfig.config['GENERAL'], {'SERIAL_PORTS': [url]}):
            self.assertIn('in use', self.client.emit('band_scan_port', {'port': url}, callback=True)['error'])
        fake = FakeRadioNode(free_port()).start()
        try:
            url = 'socket://127.0.0.1:{}'.format(fake.port)
            num_nodes = len(server.RaceContext.interface.nodes)
            self.assertIsNone(self.client.emit('band_scan_port', {'port': url}, callback=True)['error'])
            self.assertEqual(server.RaceContext.band_scanner.get_status()['port'], url)
            self.assertEqual(len(server.RaceContext.interface.nodes), num_nodes)
            self.assertIsNone(self.client.emit('band_scan_port', {'port': None}, callback=True)['error'])
            self.assertIsNone(server.RaceContext.band_scanner.get_status()['port'])
        finally:
            fake.stop()

    def test_page(self):
        # (not done via a request, as 'test_ui_api' needs to run before the first one)
        with server.APP.test_request_context('/scanner'):
            self.assertIn(b'scan_graph', server.APP.make_response(server.render_scanner()).data)


if __name__ == '__main__':
    unittest.main()

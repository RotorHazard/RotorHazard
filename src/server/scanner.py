'''Band scanner: measures signal levels across the FPV band with a node, for the Band Scanner page'''

import json
import logging
import re
import statistics
import struct
import zlib
from itertools import zip_longest
from time import monotonic

import gevent
import gevent.lock

from RHRace import RaceStatus
from interface_mapper import InterfaceType
from url_port import is_revision_reply
from scan_frequencies import FILL_PASS_INTERVAL, C5_ROTATION_HZ, C5_READINGS, C5_MAX_OFFSET_MHZ, C5_BLOCK_MHZ, \
    C5_CHANNEL_NAMES, C5_FRAME_LEVELS, C5_SEAT_WAIT_MS, C5_SEAT_MAX_WAIT_MS, C5_SEAT_NO_RSSI, GATE_READINGS, GATE_GROUP_SIZE, NODE_BANDS, LABEL_BANDS, NODE_EDGE_MHZ, C5_MIN_MHZ, C5_MAX_MHZ, C5_FILL_MIN_MHZ, C5_FILL_CHANNEL_MHZ, VIEW_BANDS, SINGLE_FREQ_VIEW, SINGLE_FREQ_RANGES, \
    channel_frequencies, node_scan_frequencies, c5_scan_frequencies, band_range, view_bands, labeled_frequencies, local_scan_frequencies
import util.SerialPortInfo as SerialPortInfo
from util.esp32flasher import is_esp32_proctype, fpvgate_board_name
from util.node_modules import is_generic_c5_node

logger = logging.getLogger(__name__)

SOCKET_ROOM = 'band_scanner'
EMIT_INTERVAL_SECS = 0.1  # minimum time between updates sent to the page
RETRY_SECS = 0.5  # time between checks while scanning is not possible
ERROR_RETRY_SECS = 5.0  # time before trying again after an error
SAMPLE_MODES = ('scanner', 'race')  # an ESP32-C5 is scanned using its scanner mode, or as it is sampled for race timing
RACE_HOLD_SECS = 15.0  # limit for a race start to go from 'prepare_race()' to the staging state


def is_c5_node(node):
    '''Returns True if the node is (the first one) on an ESP32-C5 module with known firmware'''
    proctype_str = node.firmware_proctype_str
    return bool(proctype_str) and is_esp32_proctype(proctype_str) and 'c5' in proctype_str.lower()


class ScanSource:
    '''Hardware used for scanning'''
    type_name = None  # for the page
    scan_port = None  # set if the nodes are those of a port used only for scanning

    def __init__(self, interface, nodes, freqs):
        self.interface = interface
        self.nodes = nodes  # nodes not available for other use while scanning
        self.freqs = freqs
        self.lock = gevent.lock.RLock()  # held during hardware access, as 'close()' may be called by another greenlet
        self.closed_flag = False

    def label(self):
        return None

    # returns those of the given frequencies to scan on the given pass (counted from zero)
    def pass_freqs(self, freqs, pass_num):
        return freqs

    # takes the hardware into use
    def open(self):
        for node in self.nodes:
            self.interface.scan_begin(node)

    # does one scan of the given frequencies (until closed), as a generator of {frequency: RSSI} results
    def sweep(self, freqs):
        raise NotImplementedError

    # returns the hardware to normal use
    def close(self):
        with self.lock:
            self.closed_flag = True
            for node in self.nodes:
                self.interface.scan_end(node)

    # tunes the given nodes and returns {frequency: RSSI}; returns None if closed
    def measure_nodes(self, tuned):
        with self.lock:
            if self.closed_flag:
                return None
            for node, freq in tuned:
                self.interface.scan_tune(node, freq)
        gevent.sleep(self.interface.scan_dwell_secs(tuned[0][0]))
        with self.lock:
            if self.closed_flag:
                return None
            return {freq: self.interface.scan_read_rssi(node) for node, freq in tuned}


class NodeSource(ScanSource):
    '''Scans with one node'''
    type_name = 'node'

    def __init__(self, interface, node):
        super().__init__(interface, [node], node_scan_frequencies())

    def label(self):
        return self.scan_port.label if self.scan_port else str(self.nodes[0].index + 1)

    def pass_freqs(self, freqs, pass_num):
        if pass_num % FILL_PASS_INTERVAL == 0:
            return freqs
        channels = channel_frequencies(NODE_BANDS)
        return [freq for freq in freqs if freq in channels]

    def sweep(self, freqs):
        for freq in freqs:
            result = self.measure_nodes([(self.nodes[0], freq)])
            if result is None:
                return
            yield result


class MockSource(NodeSource):
    '''Shows the RSSI of each mock node on its frequency (or the nearest one scanned), and zero for all others; there is
       no tuning to wait for, so each update has all the frequencies'''
    MAX_OFFSET_MHZ = 5

    def pass_freqs(self, freqs, pass_num):
        return freqs

    def sweep(self, freqs):
        gevent.sleep(EMIT_INTERVAL_SECS)
        result = {}
        for node_freq, rssi in self.interface.get_scan_levels().items():
            nearest = min(freqs, key=lambda freq: abs(freq - node_freq))
            if abs(nearest - node_freq) <= self.MAX_OFFSET_MHZ:
                result.setdefault(nearest, rssi)
        yield {freq: result.get(freq, 0) for freq in freqs}


class C5Source(ScanSource):
    '''Scans with an ESP32-C5 module'''
    type_name = 'esp32'

    def __init__(self, interface, nodes):
        super().__init__(interface, nodes, c5_scan_frequencies())

    def label(self):
        return '{} ({})'.format(self.nodes[0].firmware_proctype_str or 'ESP32-C5', self.nodes[0].serial.port)


class C5SeatsSource(C5Source):
    '''Scans with all the seats of an ESP32-C5 module at once, giving the (filtered) RSSI values used for race timing'''
    POLL_SECS = 0.002  # time between checks for readings

    def __init__(self, interface, nodes):
        super().__init__(interface, nodes)
        self.checked_freqs = {}  # frequency -> True if supported by the seats

    def pass_freqs(self, freqs, pass_num):
        if pass_num % FILL_PASS_INTERVAL == 0:
            return freqs
        channels = channel_frequencies(LABEL_BANDS)
        return [freq for freq in freqs if freq in channels]

    # tunes a node; returns False if the module does not support the frequency (its seat then stays on the one before)
    def tune_node(self, node, freq):
        self.interface.scan_tune(node, freq)
        if freq not in self.checked_freqs:
            if self.interface.scan_read_frequency(node) != freq:
                self.interface.scan_tune(node, freq)  # (in case the command was lost)
                self.checked_freqs[freq] = self.interface.scan_read_frequency(node) == freq
            else:
                self.checked_freqs[freq] = True
        return self.checked_freqs[freq]

    # tunes the given nodes and returns {frequency: RSSI} as soon as they have readings (without any that had none in
    #  time); returns None if closed
    def measure_nodes(self, tuned):
        with self.lock:
            if self.closed_flag:
                return None
            tuned = [(node, freq) for node, freq in tuned if self.tune_node(node, freq)]
        deadline = monotonic() + C5_SEAT_MAX_WAIT_MS / 1000
        gevent.sleep(C5_SEAT_WAIT_MS / 1000)
        result = {}
        for node, freq in tuned:
            while True:
                with self.lock:
                    if self.closed_flag:
                        return None
                    rssi = self.interface.scan_read_rssi(node)
                if (rssi or 0) > C5_SEAT_NO_RSSI:
                    result[freq] = rssi
                    break
                if monotonic() >= deadline:
                    break
                gevent.sleep(self.POLL_SECS)
        return result

    def sweep(self, freqs):
        freqs = [freq for freq in freqs if self.checked_freqs.get(freq, True)]
        for pos in range(0, len(freqs), len(self.nodes)):
            result = self.measure_nodes(list(zip(self.nodes, freqs[pos:pos+len(self.nodes)])))
            if result is None:
                return
            yield result


class C5ScannerSource(C5SeatsSource):
    '''Scans with the scanner mode of an ESP32-C5 module; if the mode can't be used then the module is scanned with its
       seats'''
    REPLY_TIMEOUT_SECS = 0.4
    MAX_ATTEMPTS = 3  # a command is sent again if there is no reply (serial data is occasionally lost)
    NODE_MODE_ATTEMPTS = 20
    NODE_MODE_WAIT_SECS = 0.05
    REVISION_REQUEST = b'\x22'

    def __init__(self, interface, nodes):
        super().__init__(interface, nodes)
        self.node = nodes[0]
        self.held_flag = False
        self.scanning_flag = False  # True while the module is in its scanner mode

    # returns {source class: True if the module has its scanner mode} for those checked since the module was connected
    @staticmethod
    def checked_modes(node):
        reopen_count = getattr(node.serial, 'rh_reopen_count', 0)
        checked = getattr(node.serial, 'rh_scan_modes', None)
        if not checked or checked[0] != reopen_count:
            checked = node.serial.rh_scan_modes = (reopen_count, {})
        return checked[1]

    # puts the module into its scanner mode; raises IOError if it can't be used
    def start_scanner(self):
        raise NotImplementedError

    # returns the module to node mode (also if the scanner mode was not started)
    def end_scanner(self):
        raise NotImplementedError

    # waits until the module answers as a node; raises IOError if it does not
    def wait_node_mode(self):
        for _ in range(self.NODE_MODE_ATTEMPTS):
            self.node.raw_read(self.interface)
            self.node.raw_write(self.interface, self.REVISION_REQUEST)
            gevent.sleep(self.NODE_MODE_WAIT_SECS)
            if is_revision_reply(self.node.raw_read(self.interface)):
                return
        raise IOError("Unable to return band-scanner module to node mode")

    def open(self):
        super().open()
        self.node.hold_port(True)
        self.held_flag = self.scanning_flag = True
        try:
            self.start_scanner()
        except IOError as ex:
            logger.info("Scanner mode not used with module on port '{}': {}".format(self.node.serial.port, ex))
            self.end_scanner()
            self.scanning_flag = False
            self.node.hold_port(False)
            self.held_flag = False
        modes = self.checked_modes(self.node)
        modes[type(self)] = self.scanning_flag or modes.get(type(self), False)

    def pass_freqs(self, freqs, pass_num):
        return freqs if self.scanning_flag else super().pass_freqs(freqs, pass_num)

    # returns the groups of frequencies measured together
    def groups(self, freqs):
        raise NotImplementedError

    # returns {frequency: RSSI} for the given group of frequencies
    def measure(self, freqs):
        raise NotImplementedError

    def sweep(self, freqs):
        if not self.scanning_flag:
            yield from super().sweep(freqs)
            return
        for group in self.groups(freqs):
            with self.lock:
                if self.closed_flag:
                    return
                result = self.measure(group)
            yield result

    def close(self):
        with self.lock:
            if self.held_flag:
                try:
                    if self.scanning_flag and not getattr(self.node.serial, 'rh_reopen_pending', False):
                        self.end_scanner()
                except Exception as ex:
                    logger.warning("Error ending band scan on port '{}': {}".format(self.node.serial.port, ex))
                finally:
                    self.node.hold_port(False)
                    self.held_flag = self.scanning_flag = False
            super().close()


class FPVGateSource(C5ScannerSource):
    '''Scans with an ESP32-C5 module running FPVGate firmware, using its (USB) scanner mode: the module measures eight
       frequencies at a time and continuously sends their levels, in dB; these are converted to the RSSI values that it
       gives as a node'''
    READ_SLEEP_SECS = 0.002
    FRAME_SYNC = b'\xa5\x5a'
    FRAME_HEADER = struct.Struct('<2scH')
    FRAME_CRC = struct.Struct('<H')
    MAX_FRAME_LEN = 2048
    RECORD_HEADER_LEN = 12
    RECORD_COUNT_POS = 2
    RECORD_LEVEL = struct.Struct('<IhhHBBBB')
    FAILED_FLAG = 1
    CRC_TABLE = []

    def __init__(self, interface, nodes):
        super().__init__(interface, nodes)
        self.buffer = b''
        self.status = {}

    @classmethod
    def crc16(cls, data):
        if not cls.CRC_TABLE:
            for val in range(256):
                for _ in range(8):
                    val = (val >> 1) ^ (0x8408 if val & 1 else 0)
                cls.CRC_TABLE.append(val)
        crc = 0xFFFF
        for val in data:
            crc = (crc >> 8) ^ cls.CRC_TABLE[(crc ^ val) & 0xFF]
        return crc ^ 0xFFFF

    # reads the received data and returns the frames in it, as (type, payload)
    def read_frames(self):
        data = self.buffer + self.node.raw_read(self.interface)
        frames, pos = [], 0
        while True:
            pos = data.find(self.FRAME_SYNC, pos)
            if pos < 0:
                pos = max(len(data) - 1, 0)
                break
            if len(data) < pos + self.FRAME_HEADER.size:
                break
            _, frame_type, length = self.FRAME_HEADER.unpack_from(data, pos)
            start = pos + self.FRAME_HEADER.size
            end = start + length
            if length <= self.MAX_FRAME_LEN:
                if len(data) < end + self.FRAME_CRC.size:
                    break
                if self.crc16(data[pos+len(self.FRAME_SYNC):end]) == self.FRAME_CRC.unpack_from(data, end)[0]:
                    frames.append((frame_type, data[start:end]))
                    pos = end + self.FRAME_CRC.size
                    continue
            pos += 1  # not a valid frame
        self.buffer = data[pos:]
        return frames

    # returns the [(frequency, level in dB), ...] in a record, or None if not complete
    def parse_record(self, payload):
        count = payload[self.RECORD_COUNT_POS] if len(payload) >= self.RECORD_HEADER_LEN else 0
        if not count or len(payload) != self.RECORD_HEADER_LEN + count * self.RECORD_LEVEL.size:
            return None
        levels = list(self.RECORD_LEVEL.iter_unpack(payload[self.RECORD_HEADER_LEN:]))
        return None if any(level[6] & self.FAILED_FLAG for level in levels) else [(level[3], level[1] / 100) for level in levels]

    # sends a command until 'check_fn(frame type, payload)' returns a result for a received frame, and returns that
    def command(self, cmd_str, check_fn):
        for _ in range(self.MAX_ATTEMPTS):
            self.node.raw_write(self.interface, (cmd_str + '\n').encode('ascii'))
            deadline = monotonic() + self.REPLY_TIMEOUT_SECS
            while monotonic() < deadline:
                for frame_type, payload in self.read_frames():
                    result = check_fn(frame_type, payload)
                    if result:
                        return result
                gevent.sleep(self.READ_SLEEP_SECS)
        raise IOError("No reply from band-scanner module to command '{}'".format(cmd_str))

    # returns the values needed from the text sent for the 'status' command (in more than one part), or None if not complete
    @staticmethod
    def parse_status(text):
        found = [re.search(pattern, text, re.M) for pattern in (r'^pilots ([\d,]+)$', r'^gain (\d+) ', r'^scanmode (\w+)', \
                        r'^node .* gain (\d+) +map (-?[\d.]+)\.\.(-?[\d.]+) dB')]
        if not all(found[idx] for idx in (0, 1, 3)):
            return None
        return {'pilots': found[0].group(1), 'gain': int(found[1].group(1)), 'mode': found[2] and found[2].group(1), \
                'node_gain': int(found[3].group(1)), 'min_db': float(found[3].group(2)), 'max_db': float(found[3].group(3))}

    def start_scanner(self):
        self.buffer = b''
        self.command('scan on', lambda frame_type, payload: frame_type == b'R')
        text_parts = []
        def check_status(frame_type, payload):
            if frame_type == b'T':
                text_parts.append(payload.decode('ascii', 'replace'))
            return self.parse_status(''.join(text_parts))
        status = self.command('status', check_status)
        if status['mode'] != 'fast' or status['max_db'] <= status['min_db']:
            raise IOError("Band-scanner module does not have a fast scanner mode")
        self.status = status
        if status['node_gain'] != status['gain']:  # so that the RSSI values are the same
            self.command('gain {}'.format(status['node_gain']), lambda frame_type, payload: frame_type == b'T')

    # (this resets the seats of the module)
    def end_scanner(self):
        if self.status:
            if self.status['node_gain'] != self.status['gain']:
                self.node.raw_write(self.interface, 'gain {}\n'.format(self.status['gain']).encode('ascii'))
            self.node.raw_write(self.interface, 'pilots {}\n'.format(self.status['pilots']).encode('ascii'))
            gevent.sleep(self.NODE_MODE_WAIT_SECS)
        self.wait_node_mode()

    def to_rssi(self, level_db):
        min_db, max_db = self.status['min_db'], self.status['max_db']
        return max(1, min(254, int((level_db - min_db) * 1023 / (max_db - min_db) + 0.5) // 4))

    def groups(self, freqs):
        return [freqs[pos:pos+GATE_GROUP_SIZE] for pos in range(0, len(freqs), GATE_GROUP_SIZE)]

    def measure(self, freqs):
        readings = []
        def check_record(frame_type, payload):
            record = self.parse_record(payload) if frame_type == b'R' else None
            if record and [freq for freq, _ in record] == freqs:
                readings.append([level_db for _, level_db in record])
            return len(readings) >= GATE_READINGS
        self.command('pilots ' + ','.join(str(freq) for freq in freqs), check_record)
        return {freq: self.to_rssi(statistics.median(levels)) for freq, levels in zip(freqs, zip(*readings))}


class Widscan58Source(C5ScannerSource):
    '''Scans with an ESP32-C5 module running Widscan58 firmware, using its monitor mode: the module measures up to
       eight frequencies at a time and reports the same RSSI values that it does as a node'''
    ROTATION_HZ = C5_ROTATION_HZ
    READINGS = C5_READINGS
    READ_SLEEP_SECS = 0.004
    MAX_OFFSET_MHZ = C5_MAX_OFFSET_MHZ
    FRAME_SYNC = b'\xa5R'
    FRAME_HEADER = struct.Struct('<2sBBH')
    FRAME_LEVELS = C5_FRAME_LEVELS
    LEVELS_HEADER = struct.Struct('<IIIIIIHBBBBBB')
    LEVELS_CHANNEL = struct.Struct('<BBBB')
    MAX_FRAME_LEN = 8192
    NAMES = C5_CHANNEL_NAMES
    BLOCK_MHZ = C5_BLOCK_MHZ

    def __init__(self, interface, nodes):
        super().__init__(interface, nodes)
        self.buffer = bytearray()
        self.monitor_status = {}

    # returns the groups of frequencies measured together: some on each side of the receiver's tuning, not near it
    #  (where a receiver hears itself); groups after each other are far apart, so that a late measurement of the
    #  previous group can be recognized
    def groups(self, freqs):
        groups = []
        for start in range(freqs[0], freqs[-1] + 1, 4 * self.BLOCK_MHZ):
            for first in (start, start + self.BLOCK_MHZ):
                group = [freq for freq in freqs if freq - first in range(self.BLOCK_MHZ) or \
                         freq - first - 2 * self.BLOCK_MHZ in range(self.BLOCK_MHZ)]
                parts = -(-len(group) // len(self.NAMES))
                groups.extend(group[part::parts] for part in range(parts))
        half = (len(groups) + 1) // 2
        return [group for pair in zip_longest(groups[:half], groups[half:]) for group in pair if group]

    # reads the received data and returns the (lines, frames) in it, with frames as (type, payload)
    def read_items(self):
        self.buffer.extend(self.node.raw_read(self.interface))
        lines, frames = [], []
        while self.buffer:
            if self.buffer[0] == self.FRAME_SYNC[0]:
                if len(self.buffer) < self.FRAME_HEADER.size:
                    break
                sync, frame_type, _, length = self.FRAME_HEADER.unpack_from(self.buffer)
                end = self.FRAME_HEADER.size + length
                if sync == self.FRAME_SYNC and length <= self.MAX_FRAME_LEN:
                    if len(self.buffer) < end + 4:
                        break
                    if zlib.crc32(self.buffer[:end]) == struct.unpack_from('<I', self.buffer, end)[0]:
                        frames.append((frame_type, bytes(self.buffer[self.FRAME_HEADER.size:end])))
                        del self.buffer[:end + 4]
                        continue
                del self.buffer[0]  # not a valid frame
            else:
                line_end = self.buffer.find(b'\n')
                sync_pos = self.buffer.find(self.FRAME_SYNC[:1])
                if line_end >= 0 and (sync_pos < 0 or line_end < sync_pos):
                    lines.append(self.buffer[:line_end].decode('ascii', 'replace').rstrip('\r'))
                    del self.buffer[:line_end + 1]
                elif sync_pos >= 0:  # partial line before a frame
                    del self.buffer[:sync_pos]
                else:
                    if len(self.buffer) > self.MAX_FRAME_LEN:
                        self.buffer.clear()
                    break
        return lines, frames

    # sends a command and returns its reply line; raises IOError if there is none or it is not as expected
    def command(self, cmd_str, reply_start='OK'):
        error_str = ""
        for attempt in range(self.MAX_ATTEMPTS):
            if attempt > 0:
                logger.debug("Resending band-scanner module command '{}': {}".format(cmd_str, error_str))
            self.node.raw_write(self.interface, (cmd_str + '\n').encode('ascii'))
            error_str = "no reply"
            deadline = monotonic() + self.REPLY_TIMEOUT_SECS
            while monotonic() < deadline and error_str == "no reply":
                for line in self.read_items()[0]:
                    if line.startswith(reply_start):
                        return line
                    if line.startswith('ERR'):
                        error_str = line
                gevent.sleep(self.READ_SLEEP_SECS)
        raise IOError("Band-scanner module command '{}' failed: {}".format(cmd_str, error_str))

    def start_scanner(self):
        self.buffer.clear()
        node_config = self.read_json('CONFIG?', self.command('CONFIG?', 'CONFIG '))
        self.command('PROTOCOL MONITOR')
        self.monitor_status = self.read_json('STATUS?', self.command('STATUS?', 'STATUS '))
        # uses the gain the module has as a node, so that the RSSI values are the same
        for cmd_str in self.receiver_commands(node_config) + ['METRICS RSSI', 'SPEC 0 256 40000000 MAX', 'MODE GROUP',
                        'THROTTLE {}'.format(self.ROTATION_HZ), 'SCAN START']:
            self.command(cmd_str)

    # returns the commands for the receiver settings in the given configuration (of either mode)
    @staticmethod
    def receiver_commands(config):
        cmds = []
        if config.get('gain_mode') == 'HARDWARE':
            cmds.append('GAIN HARDWARE')
        elif config.get('gain') is not None:
            cmds.append('GAIN MANUAL {}'.format(config['gain']))
        if config.get('nfft'):
            cmds.append('FFT {}'.format(config['nfft']))
        return cmds

    @staticmethod
    def read_json(cmd_str, reply_str):
        try:
            return json.loads(reply_str[reply_str.index('{'):])
        except Exception:
            raise IOError("Unexpected reply from band-scanner module for '{}': {}".format(cmd_str, reply_str))

    # returns the RSSI values in a levels frame if it is for the given frequencies, else None
    def parse_levels(self, payload, freqs):
        if len(payload) < self.LEVELS_HEADER.size:
            return None
        header = self.LEVELS_HEADER.unpack_from(payload)
        tuned_mhz, count = header[2] / 1000.0, header[12]
        # a frame for the previous frequencies has a different count or tuning
        if count != len(freqs) or len(payload) < self.LEVELS_HEADER.size + count * self.LEVELS_CHANNEL.size or \
                any(abs(freq - tuned_mhz) > self.MAX_OFFSET_MHZ for freq in freqs):
            return None
        values = [None] * count
        for idx in range(count):
            channel, _, rssi, _ = self.LEVELS_CHANNEL.unpack_from(
                payload, self.LEVELS_HEADER.size + idx * self.LEVELS_CHANNEL.size)
            if channel >= count:
                return None
            values[channel] = rssi
        return values if None not in values else None

    def measure(self, freqs):
        cmd_str = 'CHANNELS ' + ' '.join('{}={}'.format(name, freq) for name, freq in zip(self.NAMES, freqs))
        for _ in range(self.MAX_ATTEMPTS):
            self.command(cmd_str)
            readings = []
            deadline = monotonic() + self.REPLY_TIMEOUT_SECS
            while monotonic() < deadline:
                for frame_type, payload in self.read_items()[1]:
                    values = self.parse_levels(payload, freqs) if frame_type == self.FRAME_LEVELS else None
                    if values:
                        readings.append(values)
                if len(readings) >= self.READINGS:
                    return {freq: round(sum(values) / len(values)) for freq, values in zip(freqs, zip(*readings))}
                gevent.sleep(self.READ_SLEEP_SECS)
        raise IOError("No data from band-scanner module")

    # puts back the monitor-mode settings (for other programs using the module), then the node mode
    def end_scanner(self):
        status = self.monitor_status
        if not status:  # monitor mode not started, or not known if it was
            self.node.raw_write(self.interface, b'PROTOCOL RH\n')
            gevent.sleep(self.NODE_MODE_WAIT_SECS)
            self.wait_node_mode()
            return
        cmds = ['CHANNELS DEFAULT'] + self.receiver_commands(status)
        if 'mode' in status:
            cmds.append('MODE {}'.format(status['mode']))
        if 'spec_every' in status:
            cmds.append('SPEC {} {} {} {}'.format(status['spec_every'], status['spec_bins'], status['spec_span_hz'],
                                                  'MAX' if status['spec_detector'] else 'MEAN'))
        if 'throttle_hz' in status:
            cmds.append('THROTTLE {}'.format(status['throttle_hz']))
        try:
            for cmd_str in cmds:
                self.command(cmd_str)
        finally:
            self.command('PROTOCOL RH')


class GenericC5Source(C5SeatsSource):
    '''Scans with an ESP32-C5 module with firmware that is not recognized: with the scanner mode of one of the known types
       if the module has it (checked once after the module is connected), else with its seats'''
    MODE_SOURCES = (FPVGateSource, Widscan58Source)

    def __init__(self, interface, nodes):
        super().__init__(interface, nodes)
        self.mode_source = None  # source for the scanner mode in use, if any

    def open(self):
        super().open()
        modes = C5ScannerSource.checked_modes(self.nodes[0])
        for source_class in [item for item in self.MODE_SOURCES if modes.get(item)] or \
                            [item for item in self.MODE_SOURCES if item not in modes]:
            self.mode_source = source_class(self.interface, self.nodes)
            self.mode_source.open()
            if self.mode_source.scanning_flag:
                return
            self.mode_source = None

    def pass_freqs(self, freqs, pass_num):
        return (self.mode_source or super()).pass_freqs(freqs, pass_num)

    def sweep(self, freqs):
        return (self.mode_source or super()).sweep(freqs)

    def close(self):
        with self.lock:
            self.closed_flag = True
            if self.mode_source:
                self.mode_source.close()
            else:
                super().close()


class BandScanner:
    '''Scans while there is a viewer (an open Band Scanner page that is not paused) and the hardware is not in
       use by a race; all viewers see the same scan'''

    def __init__(self, racecontext, socketio):
        self._racecontext = racecontext
        self._socketio = socketio
        self._viewers = {}  # session ID of open page -> {'paused': True if paused, 'bands': bands shown, 'freq': single frequency shown (or None)}
        self._selected_node = None  # node chosen on the page (None for default)
        self._sample_mode = SAMPLE_MODES[0]
        self._scan_port = None  # port added on the page, to use instead of the nodes of the timer
        self._thread = None
        self._source = None  # source in use
        self._source_lock = gevent.lock.RLock()
        self._race_hold_until = None  # set while a race is being started
        self._stopped_flag = False  # set while server background threads are stopped
        self._last_status = None
        self._error_str = None
        self._logged_error_str = None

    #
    # Hardware selection
    #

    def _scan_nodes(self):
        '''Returns the (interface, node) pairs that can be used for scanning now, in seat order'''
        return [(node.provider, node) for node in self._racecontext.interface.nodes if \
                getattr(node.provider, 'scan_supported', None) and node.provider.scan_supported(node) and \
                not self._port_lost(node)]

    @staticmethod
    def _port_lost(node):
        return getattr(getattr(node, 'serial', None), 'rh_reopen_pending', False)

    def _c5_modules(self):
        '''Returns the nodes of each connected ESP32-C5 module, as (interface, nodes); those with firmware that is not
           recognized are last'''
        modules = {}
        for interface, node in self._scan_nodes():
            serial_obj = getattr(node, 'serial', None)
            if serial_obj is not None:  # (only the first node of a module has its type)
                modules.setdefault(id(serial_obj), (interface, []))[1].append(node)
        known = [item for item in modules.values() if is_c5_node(item[1][0])]
        return known + [item for item in modules.values() if is_generic_c5_node(item[1][0])]

    def default_node(self):
        '''Returns the highest node with no frequency assigned, or the highest node if all have one'''
        nodes = [node for _, node in self._scan_nodes()]
        return next((node for node in reversed(nodes) if not node.frequency), nodes[-1] if nodes else None)

    def _get_source(self):
        '''Returns the source to use now, or None if there are no usable nodes'''
        if self._scan_port:
            return self._get_port_source(self._scan_port)
        modules = self._c5_modules()
        if modules:
            sources = [self._c5_source_class(nodes[0])(interface, nodes) for interface, nodes in modules]
            return next((source for source in sources if not self.race_conflict(source)), sources[0])
        use_node = self._selected_node if self._selection_available() else self.default_node()
        if not use_node:
            return None
        return (MockSource if use_node.provider_type == InterfaceType.MOCK else NodeSource)(use_node.provider, use_node)

    def _get_port_source(self, scan_port):
        if not scan_port.is_usable():
            return None
        nodes = scan_port.nodes
        if is_c5_node(nodes[0]) or is_generic_c5_node(nodes[0]):
            source = self._c5_source_class(nodes[0])(scan_port.interface, nodes)
        else:
            source = NodeSource(scan_port.interface, nodes[0])
        source.scan_port = scan_port
        scan_port.type_name = source.type_name
        return source

    def _c5_source_class(self, node):
        return C5SeatsSource if self._sample_mode == 'race' else self._c5_scanner_class(node)

    @staticmethod
    def _c5_scanner_class(node):
        if fpvgate_board_name(node.firmware_proctype_str):
            return FPVGateSource
        return Widscan58Source if is_esp32_proctype(node.firmware_proctype_str) else GenericC5Source

    def _has_scanner_mode(self, source):
        '''Returns True if the sample mode can be selected for the source; until the module was checked this is True
           for known firmware, or if 'race' is selected (as the module is not checked then)'''
        if source.type_name != 'esp32':
            return False
        modes = C5ScannerSource.checked_modes(source.nodes[0])
        source_class = self._c5_scanner_class(source.nodes[0])
        if source_class is GenericC5Source:
            return any(modes.values()) or (self._sample_mode == 'race' and not modes)
        return modes.get(source_class, True)

    def _selection_available(self):
        return self._selected_node is not None and any(node is self._selected_node for _, node in self._scan_nodes())

    def race_conflict(self, source):
        '''Returns True if the source can't be used because of a race in progress (or being started): it has a node
           with a frequency assigned, or is on an S32_BPill (where tuning one receiver holds up the others)'''
        if source.scan_port:
            return False
        race_status = self._racecontext.race.race_status
        if race_status not in (RaceStatus.STAGING, RaceStatus.RACING):
            if self._race_hold_until is None:
                return False
            if race_status != RaceStatus.READY or monotonic() > self._race_hold_until:
                self._race_hold_until = None
                return False
        else:
            self._race_hold_until = None
        if source.type_name == 'node' and source.nodes[0].multi_node_index >= 0:  # S32_BPill
            return True
        return any(node.frequency for node in source.nodes)

    #
    # Viewers
    #

    def open_viewer(self, sid, paused=False, bands=VIEW_BANDS, freq=None):
        self._viewers[sid] = {'paused': bool(paused)}
        self.set_bands(sid, bands, freq)
        self._check_start()

    def set_paused(self, sid, paused):
        if sid in self._viewers:
            self._viewers[sid]['paused'] = bool(paused)
            self._check_start()

    def set_bands(self, sid, bands, freq=None):
        '''Sets the band(s) shown on a page: 'L', 'R' or 'LR', or 'freq' for only the given frequency'''
        if sid in self._viewers:
            min_freq, max_freq = SINGLE_FREQ_RANGES['node']
            single_flag = bands == SINGLE_FREQ_VIEW and isinstance(freq, int) and min_freq <= freq <= max_freq
            self._viewers[sid].update({'bands': '' if single_flag else self._check_bands(bands), 'freq': freq if single_flag else None})

    @staticmethod
    def _check_bands(bands):
        return ''.join(band for band in VIEW_BANDS if band in str(bands)) or VIEW_BANDS

    def _active_bands(self):
        '''Returns the (bands, single frequencies) to scan: those shown on any page that is not paused'''
        viewers = [viewer for viewer in self._viewers.values() if not viewer['paused']]
        return {band for viewer in viewers for band in viewer['bands']}, {viewer['freq'] for viewer in viewers if viewer['freq']}

    def close_viewer(self, sid):
        self._viewers.pop(sid, None)  # (scanning ends if it was the last one)
        if not self._thread:
            self._close_unused_port()

    def select_node(self, node_index):
        '''Selects the node to scan with (None for the default)'''
        nodes = self._racecontext.interface.nodes
        self._selected_node = nodes[node_index] if isinstance(node_index, int) and 0 <= node_index < len(nodes) else None
        self._error_str = None
        self.emit_status()

    def set_port(self, port):
        '''Selects a serial port to scan with, whose node is then used only for this (None for the nodes of the timer);
           raises IOError if there is no node on it, and then goes back to what was used before'''
        from scan_port import ScanPort
        previous = self._scan_port
        if port and previous and previous.is_usable() and SerialPortInfo._norm_key(previous.port) == SerialPortInfo._norm_key(port):
            return
        if not port:
            self._change_port(None)
            return
        scan_port = ScanPort(port)
        with scan_port.lock:  # (so that the scanning thread doesn't try to open it too)
            self._change_port(scan_port)
            try:
                self._open_port(scan_port)
            except IOError:
                if self._scan_port is scan_port:
                    self._change_port(ScanPort(previous.port) if previous else None)
                raise

    def _change_port(self, scan_port):
        previous, self._scan_port = self._scan_port, scan_port
        self._error_str = None
        if previous:
            if self._source and self._source.scan_port is previous:
                self._release()
        self.emit_status()
        if previous:
            with previous.lock:  # (waits if the port is being opened)
                previous.close()

    def _open_port(self, scan_port):
        '''Opens the port if needed (after waiting if that is being done already)'''
        with scan_port.lock:
            if scan_port is self._scan_port and not scan_port.is_usable():
                scan_port.open()
                if scan_port is not self._scan_port:
                    scan_port.close()  # another one was selected meanwhile
        self._close_unused_port()

    def _close_unused_port(self):
        '''Closes the added port if no page is open; it stays selected'''
        if self._scan_port and (self._stopped_flag or not self._viewers):
            self._scan_port.close()

    def release_ports(self, ports):
        '''To be called when the given serial ports are about to be opened for another use'''
        if self._scan_port and SerialPortInfo._norm_key(self._scan_port.port) in [SerialPortInfo._norm_key(port) for port in ports]:
            logger.info("Serial port '{}' is no longer used by band scanner".format(self._scan_port.port))
            self._change_port(None)

    def set_sample_mode(self, mode):
        '''Sets how an ESP32-C5 is scanned: one of SAMPLE_MODES'''
        if mode in SAMPLE_MODES:
            self._sample_mode = mode
            self._error_str = None
            self.emit_status()

    def _active(self):
        return not self._stopped_flag and any(not viewer['paused'] for viewer in self._viewers.values())

    #
    # Status and data for the page
    #

    def get_status(self):
        source = self._source if self._source and self._is_selected(self._source) else self._get_source()
        status = {'state': 'scanning', 'type': None, 'source': None, 'nodes': [], 'mock_only': False, 'selected': None, 'freqs': [], 'error': None,
                  'sample_mode': self._sample_mode, 'port': self._scan_port.port if self._scan_port else None,
                  'scanner_mode': False}
        if not source and self._scan_port:  # not open (yet), or its connection was lost
            status['type'] = self._scan_port.type_name
            status['source'] = self._scan_port.label
            status['scanner_mode'] = self._scan_port.scanner_mode
            status['freqs'] = local_scan_frequencies()[status['type']]
            status['state'] = 'error' if self._error_str else 'connecting' if self._active() else 'paused'
            status['error'] = self._error_str
            return status
        if not source:
            status['state'] = 'no_nodes'
            return status
        status['type'] = source.type_name
        status['source'] = source.label()
        status['scanner_mode'] = self._has_scanner_mode(source)
        if source.scan_port:
            source.scan_port.scanner_mode = status['scanner_mode']
        status['freqs'] = labeled_frequencies(source.freqs)
        if source.type_name == 'node' and not source.scan_port:
            status['selected'] = source.nodes[0].index
            status['nodes'] = [[node.index, node.frequency or 0] for _, node in self._scan_nodes()]
            status['mock_only'] = all(node.provider_type == InterfaceType.MOCK for node in self._racecontext.interface.nodes)
        if self.race_conflict(source):
            status['state'] = 'race'
        elif self._error_str:
            status['state'] = 'error'
            status['error'] = self._error_str
        elif not self._active():
            status['state'] = 'paused'
        return status

    def emit_status(self):
        '''Sends the status to the open pages if it changed'''
        status = self.get_status()
        if status != self._last_status:
            self._last_status = status
            self._socketio.emit('band_scan_status', status, to=SOCKET_ROOM)

    #
    # Scanning
    #

    def _check_start(self):
        if self._active() and not self._thread:
            self._thread = gevent.spawn(self._run)

    def _is_selected(self, source):
        '''Returns False if other hardware (or sample mode) is to be used: a different node or mode was selected on the
           page, or an ESP32-C5 was connected'''
        if self._scan_port or source.scan_port:
            return source.scan_port is self._scan_port and \
                   (source.type_name != 'esp32' or type(source) is self._c5_source_class(source.nodes[0]))
        if source.type_name == 'esp32':
            return type(source) is self._c5_source_class(source.nodes[0])
        return (not self._c5_modules() and \
               (source.nodes[0] is self._selected_node or not self._selection_available()))

    def _usable(self, source):
        '''Returns True if scanning with the source is to go on'''
        nodes = source.scan_port.nodes if source.scan_port else self._racecontext.interface.nodes
        return self._active() and source is self._source and \
               all(any(node is other for other in nodes) and not self._port_lost(node) for node in source.nodes) and \
               self._is_selected(source) and not self.race_conflict(source)

    def _run(self):
        logger.info("Band scanner started")
        try:
            while self._active():
                source = None
                try:
                    if self._scan_port and not self._scan_port.is_usable():
                        self._reopen_port(self._scan_port)
                    with self._source_lock:
                        source = self._get_source()
                        if source and self._active() and not self.race_conflict(source):
                            self._source = source
                            source.open()
                        else:
                            source = None
                    self.emit_status()
                    if source:
                        self._scan(source)
                    else:
                        gevent.sleep(RETRY_SECS)
                except Exception as ex:
                    if isinstance(ex, IOError):
                        if str(ex) != self._logged_error_str:  # (not again on each retry)
                            logger.warning("Error in band scanner: {}".format(ex))
                            self._logged_error_str = str(ex)
                    else:
                        logger.exception("Error in band scanner")
                    self._release()
                    self._error_str = str(ex)
                    self.emit_status()
                    gevent.sleep(ERROR_RETRY_SECS)
                    self._error_str = None
                finally:
                    self._release()
        finally:
            self._thread = None
            logger.info("Band scanner stopped")
            self._close_unused_port()
            self.emit_status()
            self._check_start()  # (in case a page was opened meanwhile)

    def _reopen_port(self, scan_port):
        if not SerialPortInfo.is_url_port(scan_port.port) and not SerialPortInfo.port_present(scan_port.port):
            raise IOError("Port '{}' cannot be accessed and may need to be reconnected".format(scan_port.port))
        self._open_port(scan_port)

    def _scan(self, source):
        logger.info("Band scanner using {} {}".format("ESP32-C5 module" if source.type_name == 'esp32' else "node", source.label()))
        values, last_emit_time = {}, 0
        active, pass_num = None, 0
        min_freq, max_freq = SINGLE_FREQ_RANGES[source.type_name]
        while self._usable(source):
            if active != self._active_bands():
                active, pass_num = self._active_bands(), 0
            bands, single_freqs = active
            freqs = source.pass_freqs([freq for freq in source.freqs if bands.intersection(view_bands(freq))], pass_num)
            freqs = sorted({*freqs, *(freq for freq in single_freqs if min_freq <= freq <= max_freq)})
            pass_num += 1
            idle_flag = True  # (there may be no frequencies that the source can use)
            for result in source.sweep(freqs) if freqs else ():
                idle_flag = False
                self._logged_error_str = None
                values.update({freq: rssi for freq, rssi in result.items() if rssi is not None})
                if not self._usable(source):
                    return
                now = monotonic()
                if now - last_emit_time >= EMIT_INTERVAL_SECS:
                    last_emit_time = now
                    self._socketio.emit('band_scan_data', {'values': list(values.items())}, to=SOCKET_ROOM)
                    values = {}
                    self.emit_status()  # (frequencies assigned to nodes may have changed)
                if active != self._active_bands():
                    break
            if idle_flag:
                gevent.sleep(EMIT_INTERVAL_SECS)
                self.emit_status()

    def _release(self):
        '''Returns the hardware in use (if any) to normal use'''
        with self._source_lock:
            source, self._source = self._source, None
            if source:
                try:
                    source.close()
                except Exception:
                    logger.exception("Error ending use of hardware by band scanner")

    def prepare_race(self):
        '''To be called when a race is about to start; stops scanning with any hardware used by the race, before returning'''
        self._race_hold_until = monotonic() + RACE_HOLD_SECS
        source = self._source
        if source and self.race_conflict(source):
            logger.info("Band scanner stopped for race")
            self._release()

    def stop(self):
        '''Stops scanning until 'start()' is called (as for a server shutdown or node firmware update)'''
        self._stopped_flag = True
        self._release()
        self._close_unused_port()

    def start(self):
        '''Allows scanning (again) after 'stop()' '''
        self._stopped_flag = False
        self._check_start()

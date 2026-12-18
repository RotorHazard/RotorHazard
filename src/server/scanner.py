'''Band scanner: measures signal levels across the FPV band with a node, for the Band Scanner page'''

import json
import logging
import struct
import zlib
from itertools import zip_longest
from time import monotonic

import gevent
import gevent.lock

from RHRace import RaceStatus
from interface_mapper import InterfaceType
from scan_frequencies import FILL_PASS_INTERVAL, C5_ROTATION_HZ, C5_READINGS, C5_MAX_OFFSET_MHZ, C5_BLOCK_MHZ, \
    C5_CHANNEL_NAMES, C5_FRAME_LEVELS, NODE_BANDS, LABEL_BANDS, NODE_EDGE_MHZ, C5_MIN_MHZ, C5_MAX_MHZ, C5_FILL_MIN_MHZ, C5_FILL_CHANNEL_MHZ, VIEW_BANDS, \
    channel_frequencies, node_scan_frequencies, c5_scan_frequencies, band_range, view_bands, labeled_frequencies, local_scan_frequencies
from util.esp32flasher import is_esp32_proctype

logger = logging.getLogger(__name__)

SOCKET_ROOM = 'band_scanner'
EMIT_INTERVAL_SECS = 0.1  # minimum time between updates sent to the page
RETRY_SECS = 0.5  # time between checks while scanning is not possible
ERROR_RETRY_SECS = 5.0  # time before trying again after an error
RACE_HOLD_SECS = 15.0  # limit for a race start to go from 'prepare_race()' to the staging state


class ScanSource:
    '''Hardware used for scanning'''
    type_name = None  # for the page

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
        return str(self.nodes[0].index + 1)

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
        return '{} ({})'.format(self.nodes[0].firmware_proctype_str, self.nodes[0].serial.port)


class C5SeatsSource(C5Source):
    '''Scans with all the seats of an ESP32-C5 module at once, for firmware with no scan mode the server can use'''

    def sweep(self, freqs):
        for pos in range(0, len(freqs), len(self.nodes)):
            result = self.measure_nodes(list(zip(self.nodes, freqs[pos:pos+len(self.nodes)])))
            if result is None:
                return
            yield result


class Widscan58Source(C5Source):
    '''Scans with an ESP32-C5 module running Widscan58 firmware, using its monitor mode: the module measures up to
       eight frequencies at a time and reports the same RSSI values that it does as a node'''
    REPLY_TIMEOUT_SECS = 0.4
    MAX_ATTEMPTS = 3  # a command is sent again if there is no reply (serial data is occasionally lost)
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
        self.node = nodes[0]
        self.buffer = bytearray()
        self.held_flag = False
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

    def open(self):
        super().open()
        node_config = self.read_json('CONFIG?', self.node.send_text_command(self.interface, 'CONFIG?'))
        self.node.hold_port(True)
        self.held_flag = True
        self.buffer.clear()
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

    def sweep(self, freqs):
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
                    if not getattr(self.node.serial, 'rh_reopen_pending', False):
                        self.end_monitor_mode()
                except Exception as ex:
                    # (the module also goes back to node mode by itself when the server reads from it)
                    logger.warning("Error ending band scan on port '{}': {}".format(self.node.serial.port, ex))
                finally:
                    self.node.hold_port(False)
                    self.held_flag = False
            super().close()

    # puts back the monitor-mode settings (for other programs using the module), then the node mode
    def end_monitor_mode(self):
        status = self.monitor_status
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


class BandScanner:
    '''Scans while there is a viewer (an open Band Scanner page that is not paused) and the hardware is not in
       use by a race; all viewers see the same scan'''

    def __init__(self, racecontext, socketio):
        self._racecontext = racecontext
        self._socketio = socketio
        self._viewers = {}  # session ID of open page -> {'paused': True if paused, 'bands': bands shown}
        self._selected_node = None  # node chosen on the page (None for default)
        self._thread = None
        self._source = None  # source in use
        self._source_lock = gevent.lock.RLock()
        self._race_hold_until = None  # set while a race is being started
        self._stopped_flag = False  # set while server background threads are stopped
        self._last_status = None
        self._error_str = None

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
        '''Returns the nodes of each connected ESP32-C5 module, as (interface, nodes)'''
        modules = {}
        for interface, node in self._scan_nodes():
            serial_obj = getattr(node, 'serial', None)
            proctype_str = node.firmware_proctype_str
            if serial_obj is not None:
                if id(serial_obj) in modules:  # (only the first node of a module has its type)
                    modules[id(serial_obj)][1].append(node)
                elif proctype_str and is_esp32_proctype(proctype_str) and 'c5' in proctype_str.lower():
                    modules[id(serial_obj)] = (interface, [node])
        return list(modules.values())

    def default_node(self):
        '''Returns the highest node with no frequency assigned, or the highest node if all have one'''
        nodes = [node for _, node in self._scan_nodes()]
        return next((node for node in reversed(nodes) if not node.frequency), nodes[-1] if nodes else None)

    def _get_source(self):
        '''Returns the source to use now, or None if there are no usable nodes'''
        modules = self._c5_modules()
        if modules:
            sources = [(Widscan58Source if nodes[0].firmware_proctype_str.startswith('Widscan58') else \
                        C5SeatsSource)(interface, nodes) for interface, nodes in modules]
            return next((source for source in sources if not self.race_conflict(source)), sources[0])
        use_node = self._selected_node if self._selection_available() else self.default_node()
        if not use_node:
            return None
        return (MockSource if use_node.provider_type == InterfaceType.MOCK else NodeSource)(use_node.provider, use_node)

    def _selection_available(self):
        return self._selected_node is not None and any(node is self._selected_node for _, node in self._scan_nodes())

    def race_conflict(self, source):
        '''Returns True if the source can't be used because of a race in progress (or being started): it has a node
           with a frequency assigned, or is on an S32_BPill (where tuning one receiver holds up the others)'''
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

    def open_viewer(self, sid, paused=False, bands=VIEW_BANDS):
        self._viewers[sid] = {'paused': bool(paused), 'bands': self._check_bands(bands)}
        self._check_start()

    def set_paused(self, sid, paused):
        if sid in self._viewers:
            self._viewers[sid]['paused'] = bool(paused)
            self._check_start()

    def set_bands(self, sid, bands):
        '''Sets the band(s) shown on a page: 'L', 'R' or 'LR' '''
        if sid in self._viewers:
            self._viewers[sid]['bands'] = self._check_bands(bands)

    @staticmethod
    def _check_bands(bands):
        return ''.join(band for band in VIEW_BANDS if band in str(bands)) or VIEW_BANDS

    def _active_bands(self):
        '''Returns the bands to scan: those shown on any page that is not paused'''
        return {band for viewer in self._viewers.values() if not viewer['paused'] for band in viewer['bands']}

    def close_viewer(self, sid):
        self._viewers.pop(sid, None)  # (scanning ends if it was the last one)

    def select_node(self, node_index):
        '''Selects the node to scan with (None for the default)'''
        nodes = self._racecontext.interface.nodes
        self._selected_node = nodes[node_index] if isinstance(node_index, int) and 0 <= node_index < len(nodes) else None
        self._error_str = None
        self.emit_status()

    def _active(self):
        return not self._stopped_flag and any(not viewer['paused'] for viewer in self._viewers.values())

    #
    # Status and data for the page
    #

    def get_status(self):
        source = self._source if self._source and self._is_selected(self._source) else self._get_source()
        status = {'state': 'scanning', 'type': None, 'source': None, 'nodes': [], 'mock_only': False, 'selected': None, 'freqs': [], 'error': None}
        if not source:
            status['state'] = 'no_nodes'
            return status
        status['type'] = source.type_name
        status['source'] = source.label()
        status['freqs'] = labeled_frequencies(source.freqs)
        if source.type_name == 'node':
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
        '''Returns False if other hardware is to be used: a different node was selected on the page, or an ESP32-C5
           was connected'''
        return source.type_name != 'node' or (not self._c5_modules() and \
               (source.nodes[0] is self._selected_node or not self._selection_available()))

    def _usable(self, source):
        '''Returns True if scanning with the source is to go on'''
        nodes = self._racecontext.interface.nodes
        return self._active() and source is self._source and \
               all(any(node is other for other in nodes) and not self._port_lost(node) for node in source.nodes) and \
               self._is_selected(source) and not self.race_conflict(source)

    def _run(self):
        logger.info("Band scanner started")
        try:
            while self._active():
                source = None
                try:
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
                        logger.warning("Error in band scanner: {}".format(ex))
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
            self.emit_status()
            self._check_start()  # (in case a page was opened meanwhile)

    def _scan(self, source):
        logger.info("Band scanner using {} {}".format("ESP32-C5 module" if source.type_name == 'esp32' else "node", source.label()))
        values, last_emit_time = {}, 0
        bands, pass_num = None, 0
        while self._usable(source):
            if bands != self._active_bands():
                bands, pass_num = self._active_bands(), 0
            freqs = [freq for freq in source.freqs if bands.intersection(view_bands(freq))]
            pass_num += 1
            for result in source.sweep(source.pass_freqs(freqs, pass_num - 1)):
                values.update({freq: rssi for freq, rssi in result.items() if rssi is not None})
                if not self._usable(source):
                    return
                now = monotonic()
                if now - last_emit_time >= EMIT_INTERVAL_SECS:
                    last_emit_time = now
                    self._socketio.emit('band_scan_data', {'values': list(values.items())}, to=SOCKET_ROOM)
                    values = {}
                    self.emit_status()  # (frequencies assigned to nodes may have changed)
                if bands != self._active_bands():
                    break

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

    def start(self):
        '''Allows scanning (again) after 'stop()' '''
        self._stopped_flag = False
        self._check_start()

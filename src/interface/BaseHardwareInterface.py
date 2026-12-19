import gevent
import logging
from time import monotonic

ENTER_AT_PEAK_MARGIN = 5 # closest that captured enter-at level can be to node peak RSSI
CAP_ENTER_EXIT_AT_MILLIS = 3000  # number of ms for capture of enter/exit-at levels

logger = logging.getLogger(__name__)

class MarshalType():
    FULL_RSSI = 0
    HYBRID_PASS_PEAK_RSSI = 1
    PASS_PEAK_ONLY = 2

class BaseHardwareInterface(object):

    LAP_SOURCE_REALTIME = 0
    LAP_SOURCE_MANUAL = 1
    LAP_SOURCE_RECALC = 2
    LAP_SOURCE_AUTOMATIC = 3
    LAP_SOURCE_API = 4
    LAP_SOURCE_LABEL_STRS = ["realtime", "manual", "recalc", "automatic", "API"]

    RACE_STATUS_READY = 0
    RACE_STATUS_STAGING = 3
    RACE_STATUS_RACING = 1
    RACE_STATUS_DONE = 2

    def __init__(self):
        self.calibration_threshold = 20
        self.calibration_offset = 10
        self.trigger_threshold = 20
        self.start_time = 1000*monotonic() # millis
        self.environmental_data_update_tracker = 0
        self.race_status = BaseHardwareInterface.RACE_STATUS_READY
        self.pass_record_callback = None # Function added in server.py
        self.new_enter_or_exit_at_callback = None # Function added in server.py
        self.node_crossing_callback = None # Function added in server.py
        self.nodes = []
        self.marshal_type = None
        self.ready_failure_msg = None

    @property
    def ready(self):
        return True

    # returns the elapsed milliseconds since the start of the program
    def milliseconds(self):
        return 1000*monotonic() - self.start_time

    def log(self, message):
        # prefix with class name to distinguish multiple active interfaces
        logger.info('{0}: {1}'.format(type(self).__name__, message))

    def get_lap_source_str(self, source_idx):
        return BaseHardwareInterface.LAP_SOURCE_LABEL_STRS[source_idx] \
            if source_idx >= 0 and source_idx < len(BaseHardwareInterface.LAP_SOURCE_LABEL_STRS) \
            else "unknown ({})".format(source_idx)

    def process_lap_stats(self, node, readtime, lap_id, ms_val, cross_flag, pn_history, cross_list, upd_list):
        if node.scan_interval == 0:
            if cross_flag is not None and cross_flag != node.crossing_flag:  # if 'crossing' status changed
                node.crossing_flag = cross_flag
                if cross_flag:
                    node.pass_crossing_flag = True  # will be cleared when lap-pass is processed
                    node.enter_at_timestamp = monotonic()
                else:
                    node.exit_at_timestamp = monotonic()
                if callable(self.node_crossing_callback):
                    cross_list.append(node)

            # calc lap timestamp
            if ms_val < 0 or ms_val > 9999999:
                ms_val = 0  # don't allow negative or too-large value
                node.lap_timestamp = 0
            else:
                node.lap_timestamp = readtime - (ms_val / 1000.0)

            # if new lap detected for node then append item to updates list
            if lap_id != node.node_lap_id:
                upd_list.append((node, lap_id, node.lap_timestamp))

            # check if capturing enter-at level for node
            if node.cap_enter_at_flag:
                node.cap_enter_at_total += node.current_rssi
                node.cap_enter_at_count += 1
                if self.milliseconds() >= node.cap_enter_at_millis:
                    node.enter_at_level = int(round(node.cap_enter_at_total / node.cap_enter_at_count))
                    node.cap_enter_at_flag = False
                    # if too close node peak then set a bit below node-peak RSSI value:
                    if node.node_peak_rssi > 0 and node.node_peak_rssi - node.enter_at_level < ENTER_AT_PEAK_MARGIN:
                        node.enter_at_level = node.node_peak_rssi - ENTER_AT_PEAK_MARGIN
                    if callable(self.new_enter_or_exit_at_callback):
                        gevent.spawn(self.new_enter_or_exit_at_callback, node, True)

            # check if capturing exit-at level for node
            if node.cap_exit_at_flag:
                node.cap_exit_at_total += node.current_rssi
                node.cap_exit_at_count += 1
                if self.milliseconds() >= node.cap_exit_at_millis:
                    node.exit_at_level = int(round(node.cap_exit_at_total / node.cap_exit_at_count))
                    node.cap_exit_at_flag = False
                    if callable(self.new_enter_or_exit_at_callback):
                        gevent.spawn(self.new_enter_or_exit_at_callback, node, False)

        self.process_history(node, readtime, pn_history)

    def process_history(self, node, readtime, pn_history):
        # prune history data if race is not running (keep last 60s)
        if self.race_status is BaseHardwareInterface.RACE_STATUS_READY:
            hist_len = len(node.history_times)
            if hist_len:
                # cutoff is fixed before the loop; recomputing it each iteration lets it
                # advance as the loop runs, which can keep the loop alive indefinitely
                cutoff = monotonic() - 60
                prune_count = 0
                # entry times are derived from node-reported offsets and are not
                # guaranteed to be ordered, so stop at the first entry within the
                # window rather than assuming everything after it is newer
                while prune_count < hist_len and node.history_times[prune_count] < cutoff:
                    prune_count += 1
                if prune_count:
                    del node.history_values[:prune_count]
                    del node.history_times[:prune_count]

        if pn_history and self.race_status != BaseHardwareInterface.RACE_STATUS_DONE:
            # get and process history data (except when race is over)
            pn_history.addTo(readtime, node.history_values, node.history_times, self)

        if getattr(node, 'history_gap_flag', False):  # waiting for data after the node's connection was lost
            settle_time = getattr(node, 'history_gap_settle_time', None)  # set when node settings are restored
            if settle_time is not None and readtime >= settle_time:
                node.history_gap_flag = False
                self.add_history_gap_entry(node, node.current_rssi, readtime)

    def add_history_gap_entry(self, node, rssi_val, entry_time):
        '''Adds an RSSI history entry at one end of a time with no data from the node (connection lost),
           so that the history does not join the readings on either side of it'''
        if self.race_status != BaseHardwareInterface.RACE_STATUS_DONE and \
                (not node.history_times or entry_time > node.history_times[-1]):
            node.history_values.append(rssi_val)
            node.history_times.append(entry_time)

    def process_crossings(self, cross_list):
        if len(cross_list) > 0:
            for node in cross_list:
                gevent.spawn(self.node_crossing_callback, node)

    def process_updates(self, upd_list):
        if len(upd_list) > 0:
            if len(upd_list) == 1:  # list contains single item
                item = upd_list[0]
                node = item[0]
                if node.node_lap_id != -1 and callable(self.pass_record_callback):    # (node, lap_time_absolute)
                    self.pass_record_callback(node, item[2], BaseHardwareInterface.LAP_SOURCE_REALTIME, peak=node.pass_peak_rssi)  #pylint: disable=not-callable
                node.node_lap_id = item[1]  # new_lap_id

            else:  # list contains multiple items; sort so processed in order by lap time
                upd_list.sort(key = lambda i: i[0].lap_timestamp)
                for item in upd_list:
                    node = item[0]
                    if node.node_lap_id != -1 and callable(self.pass_record_callback):    # (node, lap_time_absolute)
                        self.pass_record_callback(node, item[2], BaseHardwareInterface.LAP_SOURCE_REALTIME, peak=node.pass_peak_rssi)  #pylint: disable=not-callable
                    node.node_lap_id = item[1]  # new_lap_id

    #
    # External functions for setting data
    #

    def intf_simulate_lap(self, node_index, ms_val):
        node = self.nodes[node_index]
        node.lap_timestamp = monotonic() - (ms_val / 1000.0)
        node.enter_at_timestamp = node.exit_at_timestamp = 0
        self.pass_record_callback(node, node.lap_timestamp, BaseHardwareInterface.LAP_SOURCE_MANUAL)  #pylint: disable=not-callable

    #
    # Band-scanner functions; an interface whose nodes can be used for scanning overrides these
    #

    def scan_supported(self, node):
        '''Returns True if the node can be used by the band scanner'''
        return False

    def scan_begin(self, node):
        '''Reserves the node for the band scanner (its wanted frequency stays in 'node.frequency')'''
        node.scan_hold = True

    def scan_tune(self, node, frequency):
        '''Tunes the node's receiver for the band scanner'''

    def scan_dwell_secs(self, node):
        '''Returns the time from tuning until the RSSI belongs to the new frequency'''
        return 0.035

    def scan_read_rssi(self, node):
        '''Returns the node's RSSI for the band scanner, or None if not available'''
        return None

    def scan_end(self, node):
        '''Returns the node from the band scanner to normal use, restoring its settings'''
        node.scan_hold = False

    def set_race_status(self, race_status):
        self.race_status = race_status

    def set_calibration_threshold_global(self, threshold):
        return threshold  # dummy function; no longer supported

    def enable_calibration_mode(self):
        pass  # dummy function; no longer supported

    def set_calibration_offset_global(self, offset):
        return offset  # dummy function; no longer supported

    def set_trigger_threshold_global(self, threshold):
        return threshold  # dummy function; no longer supported

    def start_capture_enter_at_level(self, node_index):
        node = self.nodes[node_index]
        if node.cap_enter_at_flag is False and node.api_valid_flag:
            node.cap_enter_at_total = 0
            node.cap_enter_at_count = 0
            # set end time for capture of RSSI level:
            node.cap_enter_at_millis = self.milliseconds() + CAP_ENTER_EXIT_AT_MILLIS
            node.cap_enter_at_flag = True
            return True
        return False

    def start_capture_exit_at_level(self, node_index):
        node = self.nodes[node_index]
        if node.cap_exit_at_flag is False and node.api_valid_flag:
            node.cap_exit_at_total = 0
            node.cap_exit_at_count = 0
            # set end time for capture of RSSI level:
            node.cap_exit_at_millis = self.milliseconds() + CAP_ENTER_EXIT_AT_MILLIS
            node.cap_exit_at_flag = True
            return True
        return False

    #
    # Get Json Node Data Functions
    #

    def get_settings_json(self):
        return {
            'nodes': [node.get_settings_json() for node in self.nodes],
            'calibration_threshold': self.calibration_threshold,
            'calibration_offset': self.calibration_offset,
            'trigger_threshold': self.trigger_threshold
        }

    def get_heartbeat_json(self):
        json = {
            'current_rssi': [node.current_rssi for node in self.nodes],
            'frequency': [node.frequency for node in self.nodes],
            'loop_time': [node.loop_time for node in self.nodes],
            'crossing_flag': [node.crossing_flag for node in self.nodes]
        }
        for i, node in enumerate(self.nodes):
            if node.scan_enabled:
                new_freq = node.frequency + node.scan_interval
                if new_freq < node.min_scan_frequency or new_freq > node.max_scan_frequency:
                    new_freq = node.min_scan_frequency
                    node.scan_interval //= node.scan_zoom
                    if node.scan_interval < node.min_scan_interval:
                        node.scan_interval = node.max_scan_interval
                self.set_frequency(i, int(new_freq))
        return json

    def get_calibration_threshold_json(self):
        return {
            'calibration_threshold': self.calibration_threshold
        }

    def get_calibration_offset_json(self):
        return {
            'calibration_offset': self.calibration_offset
        }

    def get_trigger_threshold_json(self):
        return {
            'trigger_threshold': self.trigger_threshold
        }

    def get_frequency_json(self, node_index):
        node = self.nodes[node_index]
        return {
            'node': node.index,
            'frequency': node.frequency
        }

    def set_frequency(self, node_index, frequency):
        pass


class PeakNadirHistory:
    def __init__(self, node_index=-1):
        self.nodeIndex = node_index
        self.peakRssi = 0
        self.peakFirstTime = 0
        self.peakLastTime = 0
        self.nadirRssi = 0
        self.nadirFirstTime = 0
        self.nadirLastTime = 0

    def addTo(self, readtime, history_values, history_times, interface):
        if self.peakRssi > 0:
            if self.nadirRssi > 0:
                # both
                if self.peakLastTime > self.nadirFirstTime:
                    # process peak first
                    if self.peakFirstTime > self.peakLastTime:
                        self._addEntry(self.peakRssi, readtime - (self.peakFirstTime / 1000.0), history_values, history_times)
                        self._addEntry(self.peakRssi, readtime - (self.peakLastTime / 1000.0), history_values, history_times)
                    elif self.peakFirstTime == self.peakLastTime:
                        self._addEntry(self.peakRssi, readtime - (self.peakLastTime / 1000.0), history_values, history_times)
                    else:
                        interface.log('Ignoring corrupted peak history times ({0} < {1}) on node {2}'.format(self.peakFirstTime, self.peakLastTime, self.nodeIndex+1))

                    if self.nadirFirstTime > self.nadirLastTime:
                        self._addEntry(self.nadirRssi, readtime - (self.nadirFirstTime / 1000.0), history_values, history_times)
                        self._addEntry(self.nadirRssi, readtime - (self.nadirLastTime / 1000.0), history_values, history_times)
                    elif self.nadirFirstTime == self.nadirLastTime:
                        self._addEntry(self.nadirRssi, readtime - (self.nadirLastTime / 1000.0), history_values, history_times)
                    else:
                        interface.log('Ignoring corrupted nadir history times ({0} < {1}) on node {2}'.format(self.nadirFirstTime, self.nadirLastTime, self.nodeIndex+1))

                else:
                    # process nadir first
                    if self.nadirFirstTime > self.nadirLastTime:
                        self._addEntry(self.nadirRssi, readtime - (self.nadirFirstTime / 1000.0), history_values, history_times)
                        self._addEntry(self.nadirRssi, readtime - (self.nadirLastTime / 1000.0), history_values, history_times)
                    elif self.nadirFirstTime == self.nadirLastTime:
                        self._addEntry(self.nadirRssi, readtime - (self.nadirLastTime / 1000.0), history_values, history_times)
                    else:
                        interface.log('Ignoring corrupted nadir history times ({0} < {1}) on node {2}'.format(self.nadirFirstTime, self.nadirLastTime, self.nodeIndex+1))

                    if self.peakFirstTime > self.peakLastTime:
                        self._addEntry(self.peakRssi, readtime - (self.peakFirstTime / 1000.0), history_values, history_times)
                        self._addEntry(self.peakRssi, readtime - (self.peakLastTime / 1000.0), history_values, history_times)
                    elif self.peakFirstTime == self.peakLastTime:
                        self._addEntry(self.peakRssi, readtime - (self.peakLastTime / 1000.0), history_values, history_times)
                    else:
                        interface.log('Ignoring corrupted peak history times ({0} < {1}) on node {2}'.format(self.peakFirstTime, self.peakLastTime, self.nodeIndex+1))

            else:
                # peak, no nadir
                # process peak only
                if self.peakFirstTime > self.peakLastTime:
                    self._addEntry(self.peakRssi, readtime - (self.peakFirstTime / 1000.0), history_values, history_times)
                    self._addEntry(self.peakRssi, readtime - (self.peakLastTime / 1000.0), history_values, history_times)
                elif self.peakFirstTime == self.peakLastTime:
                    self._addEntry(self.peakRssi, readtime - (self.peakLastTime / 1000.0), history_values, history_times)
                else:
                    interface.log('Ignoring corrupted peak history times ({0} < {1}) on node {2}'.format(self.peakFirstTime, self.peakLastTime, self.nodeIndex+1))

        elif self.nadirRssi > 0:
            # no peak, nadir
            # process nadir only
            if self.nadirFirstTime > self.nadirLastTime:
                self._addEntry(self.nadirRssi, readtime - (self.nadirFirstTime / 1000.0), history_values, history_times)
                self._addEntry(self.nadirRssi, readtime - (self.nadirLastTime / 1000.0), history_values, history_times)
            elif self.nadirFirstTime == self.nadirLastTime:
                self._addEntry(self.nadirRssi, readtime - (self.nadirLastTime / 1000.0), history_values, history_times)
            else:
                interface.log('Ignoring corrupted nadir history times ({0} < {1}) on node {2}'.format(self.nadirFirstTime, self.nadirLastTime, self.nodeIndex+1))

    def _addEntry(self, entry_value, entry_time, history_values, history_times):
        hist_len = len(history_values)
        # if previous two entries have same value then just extend time on last entry
        if hist_len >= 2 and history_values[hist_len-1] == entry_value and history_values[hist_len-2] == entry_value:
            history_times[hist_len-1] = entry_time
        else:
            history_values.append(entry_value)
            history_times.append(entry_time)

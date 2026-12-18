'''RotorHazard hardware interface layer.'''
import logging
import os
import select
import serial # For serial comms
import gevent
import time
from time import monotonic

from Node import Node
import url_port
from url_port import is_url_port
from RHInterface import READ_REVISION_CODE, READ_MULTINODE_COUNT, MAX_RETRY_COUNT, \
                        validate_checksum, calculate_checksum, pack_8, pack_16, unpack_8, unpack_16, \
                        WRITE_CURNODE_INDEX, READ_CURNODE_INDEX, READ_NODE_SLOTIDX, \
                        READ_FW_VERSION, READ_FW_BUILDDATE, READ_FW_BUILDTIME, FW_TEXT_BLOCK_SIZE, \
                        JUMP_TO_BOOTLOADER, READ_FW_PROCTYPE, SEND_STATUS_MESSAGE

try:
    from util.SerialPortInfo import is_espressif_usb_port, is_onboard_uart_port, port_present
except ImportError:
    def is_espressif_usb_port(port):
        return False
    def is_onboard_uart_port(port):
        return False
    def port_present(port):
        return True

BOOTLOADER_CHILL_TIME = 2 # Delay for USB to switch from bootloader to serial mode
SERIAL_BAUD_RATES = [921600, 115200]
SYS_DEV_DIR_PATH = "/dev/"
DEF_S32BPILL_SERIAL_PORTS = ["ttyAMA0", "serial0"]
REOPEN_INTERVAL_SECS = 2.0  # time between attempts to reopen a serial port lost due to an I/O error
REOPEN_S32_DELAY_SECS = 0.25  # delay after reopening an S32_BPill port before communicating with the node
SERIAL_WRITE_TIMEOUT_SECS = 1.0  # limit for a blocked write while probing for a node (e.g. Bluetooth serial port with no remote device)
TEXT_COMMAND_TIMEOUT_SECS = 1.0  # limit for the reply to a text command sent to a node module
TEXT_REPLY_MAX_BYTES = 8192  # limit for the length of a text-command reply
try:
    import termios
    SERIAL_PORT_ERRORS = (IOError, termios.error)  # termios.error: tcflush on a vanished device (Linux)
except ImportError:
    SERIAL_PORT_ERRORS = (IOError,)

#
# Network nodes: a SERIAL_PORTS entry may be a URL such as "socket://192.168.1.51:2217"
# (a node behind a TCP-to-serial bridge) instead of a device path.
#
NET_NO_DATA_LIMIT = 8  # consecutive reads with no reply after which a network port counts as lost,
NET_NO_DATA_SECS = 2.0  #  once it has also sent nothing for this long
NET_STABLE_SECS = 30.0  # a network port lost again sooner than this after a reopen is retried less often
NET_READ_TIMEOUT_SECS = 0.1  # read timeout for a network port

#
# Probing of a port added at runtime: the blocking calls are done on a worker thread and are limited in time,
# so that a device that is not a node (or is in a bad state) can't stall the server.
#
PROBE_TIME_LIMIT_SECS = 30.0  # limit for finding a node on a port
PROBE_OPEN_LIMIT_SECS = 20.0  # limit for opening the port (slow if Bluetooth)
PROBE_IO_LIMIT_SECS = 5.0  # limit for closing the port, or for one transfer
PROBE_MIN_LIMIT_SECS = 1.0  # a call is given at least this time
PROBE_THREAD_IO = (os.name == 'nt')  # reads and writes block the server only on Windows

class ProbeSerial(serial.Serial):
    '''Serial port that is being checked for a node (a normal serial port after 'end_probe()')'''
    rh_probe_deadline = None  # time when the probing is to end
    rh_stuck = False  # True if a call did not return in time; the port is not used any more
    rh_in_worker = False

    def end_probe(self):
        self.rh_probe_deadline = None

    def _run(self, limit_secs, func, *args):
        if self.rh_probe_deadline is None or self.rh_in_worker:
            return func(self, *args)
        if self.rh_stuck:
            raise serial.SerialException("Port {} is not responding".format(self.port))
        def do_call():
            self.rh_in_worker = True
            try:
                return func(self, *args), None
            except Exception as ex:  # returned instead of raised, as gevent prints exceptions raised in worker threads
                return None, ex
            finally:
                self.rh_in_worker = False
                if self.rh_stuck:  # returned too late
                    try:
                        serial.Serial.close(self)
                    except Exception:
                        pass
        limit_secs = max(PROBE_MIN_LIMIT_SECS, min(limit_secs, self.rh_probe_deadline - monotonic()))
        try:
            result, err = gevent.get_hub().threadpool.spawn(do_call).get(timeout=limit_secs)
        except gevent.Timeout:
            self.rh_stuck = True
            raise serial.SerialException("Port {} is not responding".format(self.port))
        if err is not None:
            raise err
        return result

    def _discard_and_close(self):
        try:
            self.reset_output_buffer()  # unsent data can delay the close
        except Exception:
            pass
        serial.Serial.close(self)

    def open(self):
        return self._run(PROBE_OPEN_LIMIT_SECS, serial.Serial.open)

    def close(self):
        if self.rh_stuck:
            return None  # (the worker thread closes it)
        if self.rh_probe_deadline is None or not self.is_open:
            return serial.Serial.close(self)
        return self._run(PROBE_IO_LIMIT_SECS, ProbeSerial._discard_and_close)

    def read(self, size=1):
        if not PROBE_THREAD_IO:
            return serial.Serial.read(self, size)
        return self._run(PROBE_IO_LIMIT_SECS, serial.Serial.read, size)

    def write(self, data):  #pylint: disable=arguments-renamed
        if not PROBE_THREAD_IO:
            return serial.Serial.write(self, data)
        return self._run(PROBE_IO_LIMIT_SECS, serial.Serial.write, data)

    def reset_input_buffer(self):
        if not PROBE_THREAD_IO:
            return serial.Serial.reset_input_buffer(self)
        return self._run(PROBE_IO_LIMIT_SECS, serial.Serial.reset_input_buffer)

def new_port_obj(comm, baudrate, probe_deadline=None):
    '''Returns an unopened serial object for the given device path or URL port; if 'probe_deadline' is given then
       the calls on a device do not block the server, until 'end_probe()' '''
    if is_url_port(comm):
        return serial.serial_for_url(comm, do_not_open=True, baudrate=baudrate, timeout=NET_READ_TIMEOUT_SECS, \
                                     write_timeout=SERIAL_WRITE_TIMEOUT_SECS)
    ser_class = ProbeSerial if probe_deadline is not None else serial.Serial
    ser = ser_class(port=None, baudrate=baudrate, timeout=0.25, write_timeout=SERIAL_WRITE_TIMEOUT_SECS)
    if probe_deadline is not None:
        ser.rh_probe_deadline = probe_deadline
    ser.setDTR(0)  # clear in case line is tied to node-processor reset
    ser.setRTS(0)
    ser.setPort(comm)
    return ser

def open_serial_port(ser):
    '''Opens the serial port on a worker thread so that a slow open (e.g. Bluetooth serial port) does not block the server'''
    if is_url_port(ser.port):
        # a network port is opened here: its gevent socket must belong to this thread's hub, and the
        # connect is cooperative anyway (the timeout needs gevent's monkey patching, as in the server)
        try:
            with gevent.Timeout(url_port.CONNECT_TIMEOUT_SECS):
                ser.open()
        except gevent.Timeout:
            ser.close()
            raise serial.SerialException("Could not open port {}: timeout".format(ser.port))
        url_port.tune_socket(ser._socket)
        return
    if getattr(ser, 'rh_probe_deadline', None) is not None:
        ser.open()  # (uses a worker thread)
        return
    def do_open():
        try:
            ser.open()
            return None
        except Exception as ex:  # returned instead of raised, as gevent prints exceptions raised in worker threads
            return ex
    err = gevent.get_hub().threadpool.apply(do_open)
    if err is not None:
        raise err

logger = logging.getLogger(__name__)

node_io_rlock_obj = gevent.lock.RLock()  # semaphore lock for node I/O access


class SerialNode(Node):
    def __init__(self, index, node_serial_obj):
        Node.__init__(self)
        self.index = index
        self.serial = node_serial_obj
        self.io_lock = node_io_rlock_obj
        self.last_read_ok_time = None  # monotonic time of last successful read

    def node_log(self, interface, message):
        if interface:
            interface.log(message)
        else:
            logger.info(message)

    #
    # Serial port loss / reconnect (e.g. USB node unplugged and plugged in again)
    #

    def port_available(self, interface):
        '''Returns True if the serial port is usable; if it was lost due to an I/O error then
           tries (at most every REOPEN_INTERVAL_SECS) to reopen it'''
        ser = self.serial
        if getattr(ser, 'rh_removed', False):  # port removed from configuration and closed
            return False
        if getattr(ser, 'rh_scan_hold', False):  # port in use by band scanner (see 'hold_port()')
            return False
        now = monotonic()
        if not getattr(ser, 'rh_reopen_pending', False):
            return now >= getattr(ser, 'rh_ready_time', 0)  # wait after reopen until node has booted
        if now < getattr(ser, 'rh_next_reopen_time', 0):
            return False
        ser.rh_next_reopen_time = now + REOPEN_INTERVAL_SECS
        if is_url_port(ser.port):
            self._start_url_port_reopen(interface)
            return False
        try:
            open_serial_port(ser)
        except (IOError, ValueError):
            return False
        ser.rh_reopen_pending = False
        ser.rh_reopen_count = getattr(ser, 'rh_reopen_count', 0) + 1  # tells interface to restore node settings
        ser.rh_ready_time = now + getattr(ser, 'rh_reopen_delay_secs', BOOTLOADER_CHILL_TIME)
        if self.multi_curnode_index_holder:
            self.multi_curnode_index_holder[0] = -1  # current multi-node index on processor is unknown
        self.node_log(interface, "Reopened serial port '{}'".format(ser.port))
        return False

    def _start_url_port_reopen(self, interface):
        '''Starts trying to reopen a lost network port, on its own greenlet because this is called with
           the node I/O lock held, and an absent node would stall every node for the length of a timeout'''
        ser = self.serial
        reopen = getattr(ser, 'rh_reopen_greenlet', None)
        if reopen is None or reopen.dead:
            ser.rh_reopen_greenlet = gevent.spawn(self._url_port_reopen, interface)

    def _url_port_reopen(self, interface):
        '''Reopens a lost network port if a node answers on it (a bridge may accept connections with no
           node behind it). No other I/O is done on the port while its reopen is pending.'''
        ser = self.serial
        answered = False
        try:
            open_serial_port(ser)
            gevent.sleep(getattr(ser, 'rh_reopen_delay_secs', REOPEN_S32_DELAY_SECS))
            answered = url_port.open_port_answers(ser)
        except Exception as ex:  # (any kind, if the port is removed and closed meanwhile)
            logger.debug("Unable to reopen '{}': {}".format(ser.port, ex))
        if not answered or getattr(ser, 'rh_removed', False):
            try:
                ser.close()
            except Exception:
                pass
            ser.rh_reopen_wait = url_port.next_retry_delay(getattr(ser, 'rh_reopen_wait', url_port.RETRY_MIN_SECS))
            ser.rh_next_reopen_time = monotonic() + ser.rh_reopen_wait
            return
        now = monotonic()
        ser.rh_no_data_count = 0
        ser.rh_last_data_time = now
        ser.rh_reopened_time = now
        ser.rh_reopen_count = getattr(ser, 'rh_reopen_count', 0) + 1  # tells interface to restore node settings
        if self.multi_curnode_index_holder:
            self.multi_curnode_index_holder[0] = -1  # current multi-node index on processor is unknown
        ser.rh_reopen_pending = False
        self.node_log(interface, "Reopened serial port '{}'".format(ser.port))

    def _url_port_silent(self, interface, data):
        '''Counts consecutive reads with no reply on a network port. A connection whose far end is gone
           without closing it (cable pulled, bridge powered off) gives no I/O error, only timeouts, so
           after NET_NO_DATA_LIMIT of them, with nothing received for NET_NO_DATA_SECS, the port is
           closed as lost (and reopened later); returns True then.'''
        ser = self.serial
        now = monotonic()
        if data:
            ser.rh_no_data_count = 0
            ser.rh_last_data_time = now
            return False
        ser.rh_no_data_count = getattr(ser, 'rh_no_data_count', 0) + 1
        # both a run of empty reads and a quiet time, so that a node that just doesn't answer
        # one command (its retries) is not taken for a lost connection
        if ser.rh_no_data_count < NET_NO_DATA_LIMIT or \
                now - getattr(ser, 'rh_last_data_time', 0) < NET_NO_DATA_SECS:
            return False
        ser.rh_no_data_count = 0
        self.handle_port_error(interface, 'no response from network node')
        return True

    def handle_port_error(self, interface, err):
        '''Closes the serial port after an I/O error (logged once) so that it gets reopened later'''
        ser = self.serial
        if getattr(ser, 'rh_reopen_pending', False):
            return
        if interface:
            self.node_log(interface, "Lost connection to serial port '{}' ({}); will try to reopen it".format(ser.port, err))
        else:  # port probed by discover(), which closes it if no node responds
            logger.debug("Error communicating with serial port '{}': {}".format(ser.port, err))
        try:
            ser.close()
        except Exception:
            pass
        now = monotonic()
        wait_secs = REOPEN_INTERVAL_SECS
        if is_url_port(ser.port):
            if now - getattr(ser, 'rh_reopened_time', -NET_STABLE_SECS) < NET_STABLE_SECS:
                wait_secs = url_port.next_retry_delay(ser.rh_reopen_wait)  # keeps getting lost
            ser.rh_reopen_wait = wait_secs
        ser.rh_next_reopen_time = now + wait_secs
        ser.rh_reopen_pending = True

    #
    # Serial Common Functions
    #

    def read_block(self, interface, command, size, max_retries=MAX_RETRY_COUNT, check_multi_flag=True):
        '''
        Read serial data given command, and data size.
        '''
        with self.io_lock:  # only allow one greenlet at a time
            self.inc_read_block_count(interface)
            success = False
            retry_count = 0
            data = None
            while success is False and retry_count <= max_retries:
                if not self.port_available(interface):
                    break
                if check_multi_flag:
                    if self.multi_node_index >= 0:
                        if not self.check_set_multi_node_index(interface):
                            break
                try:
                    self.io_request = monotonic()
                    self.serial.flushInput()
                    self.serial.write(bytearray([command]))
                    data = bytearray(self.serial.read(size + 1))
                    self.io_response = monotonic()
                    if interface and is_url_port(self.serial.port) and self._url_port_silent(interface, data):
                        break  # network port closed as lost; it is reopened once the node answers again
                    if validate_checksum(data):
                        if len(data) == size + 1:
                            success = True
                            data = data[:-1]
                            self.last_read_ok_time = self.io_response
                        else:
                            retry_count = retry_count + 1
                            if check_multi_flag:  # log and count if regular query
                                if retry_count <= max_retries:
                                    self.node_log(interface, 'Retry (bad length) in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                                else:
                                    self.node_log(interface, 'Retry (bad length) limit reached in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                                self.inc_read_error_count(interface)
                                gevent.sleep(0.025)
                    else:
                        # self.log('Invalid Checksum ({0}): {1}'.format(retry_count, data))
                        retry_count = retry_count + 1
                        if check_multi_flag:  # log and count if regular query
                            if data and len(data) > 0:
                                if retry_count <= max_retries:
                                    self.node_log(interface, 'Retry (checksum) in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                                else:
                                    self.node_log(interface, 'Retry (checksum) limit reached in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                            else:
                                if retry_count <= max_retries:
                                    self.node_log(interface, 'Retry (no data) in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                                else:
                                    self.node_log(interface, 'Retry (no data) limit reached in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                            self.inc_read_error_count(interface)
                            gevent.sleep(0.025)
                except SERIAL_PORT_ERRORS as err:
                    if not interface:  # port probed by discover(); give up on it
                        self.handle_port_error(interface, err)
                        break
                    self.node_log(interface, 'Read Error: ' + str(err))
                    retry_count = retry_count + 1
                    if check_multi_flag:  # log and count if regular query
                        if retry_count <= max_retries:
                            self.node_log(interface, 'Retry (IOError) in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                        else:
                            self.node_log(interface, 'Retry (IOError) limit reached in read_block:  port={0} cmd={1} size={2} retry={3}'.format(self.serial.port, command, size, retry_count))
                        self.inc_read_error_count(interface)
                        gevent.sleep(0.025)
                    if retry_count > max_retries:  # error persists (e.g. USB node unplugged); close port and reopen later
                        self.handle_port_error(interface, err)
            return data if success else None

    def write_block(self, interface, command, data, check_multi_flag=True):
        '''
        Write serial data given command, and data.
        '''
        with self.io_lock:  # only allow one greenlet at a time
            if interface:
                interface.inc_intf_write_block_count()
            success = False
            retry_count = 0
            data_with_checksum = bytearray()
            data_with_checksum.append(command)
            data_with_checksum.extend(data)
            data_with_checksum.append(calculate_checksum(data_with_checksum[1:]))
            while success is False and retry_count <= MAX_RETRY_COUNT:
                if not self.port_available(interface):
                    break
                if check_multi_flag:
                    if self.multi_node_index >= 0:
                        if not self.check_set_multi_node_index(interface):
                            break
                try:
                    self.serial.write(data_with_checksum)
                    success = True
                except SERIAL_PORT_ERRORS as err:
                    if not interface:  # port probed by discover(); give up on it
                        self.handle_port_error(interface, err)
                        break
                    self.node_log(interface, 'Write Error: ' + str(err))
                    retry_count = retry_count + 1
                    if retry_count <= MAX_RETRY_COUNT:
                        self.node_log(interface, 'Retry (IOError) in write_block:  port={0} cmd={1} data={2} retry={3}'.format(self.serial.port, command, data, retry_count))
                    else:
                        self.node_log(interface, 'Retry (IOError) limit reached in write_block:  port={0} cmd={1} data={2} retry={3}'.format(self.serial.port, command, data, retry_count))
                    interface.inc_intf_write_error_count()
                    gevent.sleep(0.025)
                    if retry_count > MAX_RETRY_COUNT:  # error persists (e.g. USB node unplugged); close port and reopen later
                        self.handle_port_error(interface, err)
            return success

    def send_text_command(self, interface, line_str, timeout_secs=TEXT_COMMAND_TIMEOUT_SECS, reply_match=None):
        '''Sends a text command line (as accepted between binary commands by node modules such as Widscan58)
           and returns the reply line (without its line ending), or None if no reply was received; if
           'reply_match' is given, returns it once it is found anywhere in the received data (as among binary
           data streamed by the module), or None if not found'''
        with self.io_lock:  # only allow one greenlet at a time
            if not self.port_available(interface):
                return None
            try:
                self.serial.flushInput()
                self.serial.write((line_str + '\n').encode('ascii'))
                reply_data = bytearray()
                deadline = monotonic() + timeout_secs
                while monotonic() < deadline and (reply_match or len(reply_data) < TEXT_REPLY_MAX_BYTES):
                    reply_data.extend(self.serial.read(max(self.serial.in_waiting, 1)))
                    if reply_match:
                        if reply_match.encode('ascii') in reply_data:
                            return reply_match
                        del reply_data[:-len(reply_match)]  # (keep only what may start a match)
                        continue
                    end_pos = reply_data.find(b'\n')
                    if end_pos >= 0:
                        return reply_data[:end_pos].decode('utf-8', 'replace').rstrip('\r')
                self.node_log(interface, "No reply to text command '{}' on port {}".format(line_str, self.serial.port))
            except SERIAL_PORT_ERRORS as err:
                self.node_log(interface, "Error sending text command '{}' on port {}: {}".format(line_str, self.serial.port, err))
            return None

    def hold_port(self, hold_flag):
        '''Reserves the serial port for 'raw_write()' and 'raw_read()' (no node I/O is done on it), or ends that'''
        with self.io_lock:
            self.serial.rh_scan_hold = hold_flag
            if self.multi_curnode_index_holder:
                self.multi_curnode_index_holder[0] = -1  # current multi-node index on processor is unknown

    def raw_write(self, interface, data):
        '''Writes to the reserved serial port; raises IOError if the port is lost'''
        self._raw_io(interface, lambda: self.serial.write(data))

    def raw_read(self, interface):
        '''Returns the data received on the reserved serial port so far, without waiting (b'' if none);
           raises IOError if the port is lost'''
        def read_fn():
            if is_url_port(self.serial.port):
                sock = self.serial._socket
                if not select.select([sock], [], [], 0)[0]:
                    return b''
                data = sock.recv(4096)
                if not data:
                    raise IOError("connection closed")
                return data
            count = self.serial.in_waiting
            return self.serial.read(count) if count else b''
        return self._raw_io(interface, read_fn)

    def _raw_io(self, interface, io_fn):
        with self.io_lock:
            ser = self.serial
            if getattr(ser, 'rh_removed', False) or getattr(ser, 'rh_reopen_pending', False):
                raise IOError("Serial port '{}' is not available".format(ser.port))
            try:
                return io_fn()
            except SERIAL_PORT_ERRORS as err:
                self.handle_port_error(interface, err)
                raise IOError(str(err))

    def set_restarted(self, ready_secs=BOOTLOADER_CHILL_TIME):
        '''Marks the node processor on the serial port as restarted (as by a reboot command): the port is not used
           for the given time, and then the node settings are restored (as after a reconnect)'''
        with self.io_lock:
            ser = self.serial
            ser.rh_ready_time = monotonic() + ready_secs
            ser.rh_reopen_count = getattr(ser, 'rh_reopen_count', 0) + 1  # tells interface to restore node settings
            if self.multi_curnode_index_holder:
                self.multi_curnode_index_holder[0] = -1  # current multi-node index on processor is unknown

    def check_set_multi_node_index(self, interface):
        # check if need to set different node index on multi-node processor and set if needed
        if self.multi_node_index == self.multi_curnode_index_holder[0]:
            return True
        if not self.port_available(interface):
            return False
        success = False
        chk_retry_count = 0
        out_value = None
        while success is False:
            if self.write_block(interface, WRITE_CURNODE_INDEX, pack_8(self.multi_node_index), False):
                data = self.read_block(interface, READ_CURNODE_INDEX, 1, 0, False)
                out_value = unpack_8(data) if data != None else None
            if out_value == self.multi_node_index:
                success = True
            else:
                if getattr(self.serial, 'rh_reopen_pending', False):
                    break  # port was lost (already logged)
                chk_retry_count = chk_retry_count + 1
                self.inc_read_error_count(interface)
                if chk_retry_count <= MAX_RETRY_COUNT*5:
                    self.node_log(interface, 'Error setting WRITE_CURNODE_INDEX, old={0}, new={1}, idx={2}, retry={3}'.\
                                  format(self.multi_curnode_index_holder[0], self.multi_node_index, self.index, chk_retry_count))
                    gevent.sleep(0.025)
                else:
                    self.node_log(interface, 'Error setting WRITE_CURNODE_INDEX, retry limit reached, old={0}, new={1}, idx={2}, retry={3}'.\
                                  format(self.multi_curnode_index_holder[0], self.multi_node_index, self.index, chk_retry_count))
                    break
        if success:
            self.multi_curnode_index_holder[0] = self.multi_node_index
        return success

    def jump_to_bootloader(self, interface):
        try:
            if self.api_level >= 32:
                self.node_log(interface, 'Sending JUMP_TO_BOOTLOADER message to serial node {0}'.format(self.index+1))
                self.write_block(interface, JUMP_TO_BOOTLOADER, pack_8(0), False)
                self.serial.flushInput()
                time.sleep(0.1)
                self.serial.flushInput()
                self.serial.flushOutput()
                self.serial.close()
                self.serial.rh_removed = True  # port now used by bootloader; not reopened
        except Exception as ex:
            self.node_log(interface, 'Error sending JUMP_TO_BOOTLOADER message to serial node {0}: {1}'.format(self.index+1, ex))

    def send_status_message(self, interface, msgTypeVal, msgDataVal):
        # send status message to node
        try:
            if self.api_level >= 35:
                data = ((msgTypeVal & 0xFF) << 8) | (msgDataVal & 0xFF)
#                self.node_log(interface, 'Sending status message to serial node {}: 0x{:04X}'.format(self.index+1, data))
                self.write_block(interface, SEND_STATUS_MESSAGE, pack_16(data), False)
                return True
        except Exception as ex:
            self.node_log(interface, 'Error sending status message to serial node {}: {}'.format(self.index+1, ex))
        return False

    def read_node_slot_index(self):
        # read node slot index (physical slot position of node on S32_BPill PCB)
        try:
            data = self.read_block(None, READ_NODE_SLOTIDX, 1, 1)
            self.multi_node_slot_index = unpack_8(data) if data else -1
        except Exception:
            self.multi_node_slot_index = -1

    def read_firmware_version(self, log_level=logging.ERROR):
        # read firmware version string
        try:
            data = self.read_block(None, READ_FW_VERSION, FW_TEXT_BLOCK_SIZE, 2, False)
            self.firmware_version_str = bytearray(data).decode("utf-8").rstrip('\0') \
                                          if data != None else None
        except Exception:
            logger.log(log_level, 'Error fetching READ_FW_VERSION for serial node', exc_info=True)

    def read_firmware_proctype(self, log_level=logging.ERROR):
        # read firmware processor-type string
        try:
            data = self.read_block(None, READ_FW_PROCTYPE, FW_TEXT_BLOCK_SIZE, 2, False)
            self.firmware_proctype_str = bytearray(data).decode("utf-8").rstrip('\0') \
                                         if data != None else None
        except Exception:
            logger.log(log_level, 'Error fetching READ_FW_PROCTYPE for serial node', exc_info=True)

    def read_firmware_timestamp(self, log_level=logging.ERROR):
        # read firmware build date/time strings
        try:
            data = self.read_block(None, READ_FW_BUILDDATE, FW_TEXT_BLOCK_SIZE, 2, False)
            if data != None:
                self.firmware_timestamp_str = bytearray(data).decode("utf-8").rstrip('\0')
                data = self.read_block(None, READ_FW_BUILDTIME, FW_TEXT_BLOCK_SIZE, 2, False)
                if data != None:
                    self.firmware_timestamp_str += " " + bytearray(data).decode("utf-8").rstrip('\0')
            else:
                self.firmware_timestamp_str = None
        except Exception:
            logger.log(log_level, 'Error fetching READ_FW_DATE/TIME for serial node', exc_info=True)


def discover(idxOffset, config, isS32BPillFlag=False, *args, ports=None, **kwargs):
    '''Opens the given serial ports (or the configured SERIAL_PORTS if none given) and returns the nodes found.'''
    nodes = []
    # ports given at runtime have their failure reported to the user, so it is not logged as an error
    fail_log_level = logging.WARNING if ports is not None else logging.ERROR
    config_ser_ports = ports if ports is not None else config.get_item('GENERAL', 'SERIAL_PORTS')
    if ports is None and isS32BPillFlag and len(config_ser_ports) == 0:
        try:    # if "/dev/ttyAMA0" exist then use it, otherwise use "/dev/serial0"
            def_port = SYS_DEV_DIR_PATH + (DEF_S32BPILL_SERIAL_PORTS[0] \
                                if DEF_S32BPILL_SERIAL_PORTS[0] in os.listdir(SYS_DEV_DIR_PATH) \
                                else DEF_S32BPILL_SERIAL_PORTS[1])
            config_ser_ports.append(def_port)
            logger.debug("Using default serial port ('{}') for S32_BPill board".format(def_port))
        except:
            pass
    if config_ser_ports:
        node_serial_obj = None
        for index, comm in enumerate(config_ser_ports):
            try:
                # network node ("socket://host:port"): nothing resets it on connect, and the baud rate means nothing
                url_flag = is_url_port(comm)
                if url_flag and not url_port.url_port_address(comm):
                    logger.log(fail_log_level, "Unsupported port URL '{}' (use 'socket://host:port')".format(comm))
                    continue
                # if serial port is USB type then don't treat as S32_BPill (may need bootloader chill-time delay)
                s32_port_flag = isS32BPillFlag if not (isinstance(comm, str) and "USB" in comm.upper()) else False
                no_chill_flag = s32_port_flag or url_flag
                # if not S32_BPill then reverse list (try 115200 baud first as that is likely the baud rate to use)
                if url_flag:
                    baud_rates_list = SERIAL_BAUD_RATES[-1:]
                else:
                    baud_rates_list = SERIAL_BAUD_RATES if s32_port_flag else SERIAL_BAUD_RATES[::-1]
                # native USB port of ESP32 ignores baud rate; try twice, so an ESP32 without timer firmware fails quickly
                esp32_usb_flag = (not s32_port_flag) and (not url_flag) and is_espressif_usb_port(comm)
                if esp32_usb_flag:
                    baud_rates_list = baud_rates_list[:1]
                elif not no_chill_flag:
                    baud_rates_list = baud_rates_list * 2  # alternates baud rates, two attempts per pass
                rev_val = None
                baud_idx = 0
                probe_deadline = (monotonic() + PROBE_TIME_LIMIT_SECS) if (ports is not None and not url_flag) else None
                while (not rev_val) and baud_idx < len(baud_rates_list):
                    attempt_delay_secs = 0.0625 if (s32_port_flag and not url_flag) else 0.25  # (0.25 gives two attempts)
                    # if opening port fails then do retries; with exponential delay, but less than 1 second
                    while (not rev_val) and attempt_delay_secs < 0.9:
                        if probe_deadline is not None and monotonic() >= probe_deadline:
                            raise serial.SerialException("no node found within {:.0f} seconds".format(PROBE_TIME_LIMIT_SECS))
                        attempt_delay_secs *= 2
                        logger.debug("Attempting connection to serial node at {}, {} baud".\
                                     format(comm, baud_rates_list[baud_idx]))
                        node_serial_obj = new_port_obj(comm, baud_rates_list[baud_idx], probe_deadline)
                        if ports is not None or url_flag:  # port added at runtime; open without blocking the server
                            open_serial_port(node_serial_obj)  # open port (now that DTR is configured for no change)
                        else:
                            node_serial_obj.open()  # open port (now that DTR is configured for no change)
                        node_serial_obj.rh_reopen_delay_secs = REOPEN_S32_DELAY_SECS if no_chill_flag else BOOTLOADER_CHILL_TIME
                        if (not no_chill_flag) and attempt_delay_secs < BOOTLOADER_CHILL_TIME:
                            logger.debug("Delaying {} secs before attempting connection to serial node (bootloader)".format(BOOTLOADER_CHILL_TIME))
                            gevent.sleep(BOOTLOADER_CHILL_TIME)  # delay needed for ESP32/Arduino boot
                        else:
                            logger.debug("Delaying {} secs before attempting connection to serial node".format(attempt_delay_secs))
                            gevent.sleep(attempt_delay_secs)
                        node = SerialNode(index+idxOffset, node_serial_obj)
                        if probe_deadline is not None:
                            node.io_lock = gevent.lock.RLock()  # (doesn't hold up the other nodes)
                        node_serial_obj.flushInput()  # clear any messages that came in during delay
                        # for a network port check first (without the node I/O lock) that a node answers
                        if url_flag and not url_port.open_port_answers(node_serial_obj):
                            node_serial_obj.close()
                            node_serial_obj = None
                            continue
                        multi_count = 1
                        try:               # handle serial multi-node processor
                            # read NODE_API_LEVEL and verification value:
                            data = node.read_block(None, READ_REVISION_CODE, 2, 2, False)
                            rev_val = unpack_16(data) if data != None else None
                            if rev_val and (rev_val >> 8) == 0x25:
                                if (rev_val & 0xFF) >= 32:  # check node API level
                                    data = node.read_block(None, READ_MULTINODE_COUNT, 1, 2, False)
                                    multi_count = unpack_8(data) if data != None else None
                                if multi_count is None or multi_count < 0 or multi_count > 32:
                                    logger.log(fail_log_level, 'Bad READ_MULTINODE_COUNT value fetched from serial node:  ' + str(multi_count))
                                    multi_count = 1
                                elif multi_count == 0:
                                    logger.debug('Fetched READ_MULTINODE_COUNT value of zero from serial node (no modules detected)')
                                    multi_count = 0
                        except Exception:
                            multi_count = 1
                            logger.log(fail_log_level, 'Error fetching READ_MULTINODE_COUNT for serial node', exc_info=True)
                        if getattr(node_serial_obj, 'rh_stuck', False):
                            raise serial.SerialException("port is not responding")
                        # a response must have the verification value, and at API level 34 or later also a readable firmware version
                        if rev_val and (rev_val >> 8) != 0x25:
                            logger.debug("Response at {}, {} baud is not from a node (revision code 0x{:04X})".\
                                         format(comm, baud_rates_list[baud_idx], rev_val))
                            rev_val = None
                        if rev_val and (rev_val & 0xFF) >= 34:
                            node.read_firmware_version(logging.DEBUG)
                            if not node.firmware_version_str:
                                logger.debug("Response at {}, {} baud is not from a node (no readable firmware version)".\
                                             format(comm, baud_rates_list[baud_idx]))
                                rev_val = None
                        if (not rev_val) and node_serial_obj:
                            node_serial_obj.close()
                            node_serial_obj = None
                    if (not rev_val):  # if connection attempt failed then retry with alternate baud rate
                        baud_idx += 1
                if rev_val:
                    if probe_deadline is not None:
                        node_serial_obj.end_probe()
                        node.io_lock = node_io_rlock_obj
                    node_serial_obj.write_timeout = None  # write timeout only while probing for a node
                    api_level = rev_val & 0xFF
                    node.api_level = api_level
                    node_version_str = None
                    node_timestamp_str = None
                    fver_log_str = ''
                    ftyp_log_str = ''
                    ftim_log_str = ''
                    if api_level >= 34:  # read firmware version and build timestamp strings
                        if not node.firmware_version_str:
                            node.read_firmware_version(fail_log_level)
                        if node.firmware_version_str:
                            node_version_str = node.firmware_version_str
                            fver_log_str = ", fw_version=" + node.firmware_version_str
                            if node.api_level >= 35:
                                node.read_firmware_proctype(fail_log_level)
                                if node.firmware_proctype_str:
                                    ftyp_log_str = ", fw_type=" + node.firmware_proctype_str
                        node.read_firmware_timestamp(fail_log_level)
                        if node.firmware_timestamp_str:
                            node_timestamp_str = node.firmware_timestamp_str
                            ftim_log_str = ", fw_timestamp: " + node.firmware_timestamp_str
                    if multi_count <= 1:
                        if multi_count > 0:
                            logger.info("Serial node {} found at port '{}', API_level={}, baudrate={}{}{}{}".format(\
                                        index+idxOffset+1, node.serial.name, api_level, node.serial.baudrate, \
                                        fver_log_str, ftyp_log_str, ftim_log_str))
                            nodes.append(node)
                        else:
                            if 'set_info_node_obj_fn' in kwargs:
                                kwargs['set_info_node_obj_fn'](node)  # set 'info_node_obj' in RHInterface
                            logger.info("Serial node (with zero modules) found at port '{}', API_level={}, baudrate={}{}{}{}".format(\
                                        node.serial.name, api_level, node.serial.baudrate, \
                                        fver_log_str, ftyp_log_str, ftim_log_str))
                    else:
                        logger.info("Serial multi-node found at port '{}', count={}, API_level={}, baudrate={}{}{}{}".\
                                    format(node.serial.name, multi_count, api_level, node.serial.baudrate, \
                                    fver_log_str, ftyp_log_str, ftim_log_str))
                        node.multi_node_index = 0
                        curnode_index_holder = [-1]  # tracker for index of current node for processor
                        node.multi_curnode_index_holder = curnode_index_holder
                        node.read_node_slot_index()
                        logger.debug("Serial (multi) node {} (slot={}) added for port '{}'".format(\
                                     index+idxOffset+1, node.multi_node_slot_index+1, node.serial.name))
                        nodes.append(node)
                        slots_str = str(node.multi_node_slot_index+1)
                        for nIdx in range(1, multi_count):
                            idxOffset += 1
                            node = SerialNode(index+idxOffset, node_serial_obj)
                            node.multi_node_index = nIdx
                            node.multi_curnode_index_holder = curnode_index_holder
                            node.api_level = api_level
                            node.firmware_version_str = node_version_str
                            node.firmware_timestamp_str = node_timestamp_str
                            node.read_node_slot_index()
                            logger.debug("Serial (multi) node {} (slot={}) added for port '{}'".format(\
                                         index+idxOffset+1, node.multi_node_slot_index+1, node.serial.name))
                            nodes.append(node)
                            slots_str += ' ' + str(node.multi_node_slot_index+1)
                        logger.info("Receiver modules found at slot positions: " + slots_str)
                else:
                    logger.warning('Unable to fetch revision code for serial node at "{0}"'.format(comm))
            except SERIAL_PORT_ERRORS + (ValueError,) as ex:  # (includes termios.error, as when a USB device goes away while probed)
                # a missing port is logged as a warning, unless it is the port of the S32_BPill
                missing_flag = is_url_port(comm) or not ((isS32BPillFlag and is_onboard_uart_port(comm)) or port_present(comm))
                logger.log((logging.WARNING if missing_flag else fail_log_level), \
                           "Error initializing configured serial node '{}':  {}".format(comm, ex))
                if node_serial_obj and not any(getattr(node, 'serial', None) is node_serial_obj for node in nodes):
                    try:
                        node_serial_obj.close()
                    except Exception:
                        pass
                    node_serial_obj = None
    return nodes

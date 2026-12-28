'''Tests for network serial nodes ("socket://host:port" in SERIAL_PORTS).

python -m unittest discover
'''
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

import gevent
import gevent.lock  # (serial_node uses it without importing it; the server imports it first)

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.append(os.path.join(_SRC_DIR, 'interface'))
sys.path.append(os.path.join(_SRC_DIR, 'server', 'util'))

import serial  # noqa: E402
import serial_node  # noqa: E402
import url_port  # noqa: E402
from RHInterface import RHInterface  # noqa: E402
import SerialPortInfo  # noqa: E402

API_LEVEL = 36
SEATS = 2

# write commands and their data lengths (each followed by a checksum byte)
WRITE_LENGTHS = {0x7A: 1, 0x51: 2, 0x71: 1, 0x72: 1, 0x75: 2, 0x78: 1}


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class FakeNode:
    '''A multi-node processor behind a TCP server, answering the RotorHazard node protocol.'''

    def __init__(self, port):
        self.port = port
        self.silent = False  # True: read commands get no reply (as a far end that is gone)
        self.ignore = set()  # read commands that get no reply (not supported by this node)
        self.cur = 0
        self.freq = [5658] * SEATS
        self.enter_at = [96] * SEATS
        self.exit_at = [80] * SEATS
        self.conns = []
        self.listener = None
        self.running = False

    def start(self):
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(('127.0.0.1', self.port))
        self.listener.listen(4)
        self.running = True
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self

    def stop(self):
        self.running = False
        for sock in [self.listener] + self.conns:
            try:
                sock.shutdown(socket.SHUT_RDWR)  # (on Linux 'close()' does not end a call waiting in another thread)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self.conns = []

    def _accept_loop(self):
        while self.running:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            self.conns.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _recv_exact(conn, n):
        data = b''
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise OSError('closed')
            data += chunk
        return data

    @staticmethod
    def _text(text):
        return text.encode().ljust(16, b'\0')[:16]

    def _reply(self, cmd):
        c = self.cur
        replies = {
            0x22: bytes([0x25, API_LEVEL]),
            0x39: bytes([SEATS]),
            0x3A: bytes([c]),
            0x3C: bytes([c]),
            0x3D: self._text('1.2.3'),
            0x3E: self._text('Nov 26 2026'),
            0x3F: self._text('12:00:00'),
            0x40: self._text('FAKE'),
            0x11: bytes([0, 0]),
            0x03: self.freq[c].to_bytes(2, 'big'),
            0x04: bytes([1]),  # TEST_RX_REGISTER: receiver module present
            0x31: bytes([self.enter_at[c]]),
            0x32: bytes([self.exit_at[c]]),
            0x23: bytes([120]),
            0x24: bytes([40]),
            # lap 0, 1000 ms since pass, level 50, node peak 120, pass peak 0, loop 2000 us
            0x0D: bytes([0, 0x03, 0xE8, 50, 120, 0, 0x07, 0xD0]),
            # no crossing, pass nadir 0, node nadir 40, no queued extremum
            0x0E: bytes([0, 0, 40, 0, 0, 0, 0, 0]),
        }
        return replies.get(cmd)

    def _serve(self, conn):
        try:
            while self.running:
                cmd = self._recv_exact(conn, 1)[0]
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
                    continue
                reply = self._reply(cmd)
                if reply is None or self.silent or cmd in self.ignore:
                    continue
                conn.sendall(reply + bytes([sum(reply) & 0xFF]))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


class FakeInterface:
    '''The parts of RHInterface that SerialNode uses.'''

    def __init__(self):
        self.messages = []

    def log(self, message):
        self.messages.append(message)

    def inc_intf_read_block_count(self):
        pass

    def inc_intf_read_error_count(self):
        pass

    def inc_intf_write_block_count(self):
        pass

    def inc_intf_write_error_count(self):
        pass


def wait_for(cond, timeout_secs):
    '''Runs the gevent loop (for background probes) until cond() or the timeout; returns cond()'''
    end = time.monotonic() + timeout_secs
    while time.monotonic() < end:
        if cond():
            return True
        gevent.sleep(0.05)
    return cond()


class SocketNodeTest(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.url = 'socket://127.0.0.1:{}'.format(self.port)
        self.fake = FakeNode(self.port).start()
        self.nodes = []
        url_port._probe_results.clear()

    def tearDown(self):
        for ser in set(node.serial for node in self.nodes):
            ser.rh_removed = True
            try:
                ser.close()
            except Exception:
                pass
        self.fake.stop()

    def discover(self):
        self.nodes = serial_node.discover(0, None, ports=[self.url])
        return self.nodes

    def test_url_helpers(self):
        self.assertTrue(url_port.is_url_port('socket://gate1.local:2217'))
        self.assertFalse(url_port.is_url_port('/dev/ttyACM0'))
        self.assertFalse(url_port.is_url_port('COM3'))
        self.assertEqual(url_port.url_port_address('socket://gate1.local:2217'), ('gate1.local', 2217))
        self.assertIsNone(url_port.url_port_address('rfc2217://10.0.0.5:4000'))  # not supported
        self.assertIsNone(url_port.url_port_address('socket://nohostport'))
        self.assertIsNone(url_port.url_port_address(' socket://gate1.local:2217'))
        self.assertIsNone(url_port.url_port_address('loop://'))

    def test_discover(self):
        nodes = self.discover()
        self.assertEqual(len(nodes), SEATS)
        self.assertEqual(nodes[0].api_level, API_LEVEL)
        self.assertEqual(nodes[0].firmware_version_str, '1.2.3')
        self.assertEqual([node.multi_node_index for node in nodes], list(range(SEATS)))
        self.assertIs(nodes[0].serial, nodes[1].serial)  # one connection for the processor

    def test_nodelay_and_reopen_delay(self):
        nodes = self.discover()
        sock = nodes[0].serial._socket
        self.assertNotEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 0)
        self.assertNotEqual(sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)
        self.assertEqual(nodes[0].serial.rh_reopen_delay_secs, serial_node.REOPEN_S32_DELAY_SECS)

    def test_polling(self):
        nodes = self.discover()
        intf = FakeInterface()
        data = nodes[1].read_block(intf, 0x0D, 8)
        self.assertEqual(list(data), [0, 0x03, 0xE8, 50, 120, 0, 0x07, 0xD0])
        self.assertEqual(self.fake.cur, 1)  # the seat was selected first
        self.assertTrue(nodes[0].write_block(intf, 0x51, serial_node.pack_16(5917)))
        self.assertEqual(serial_node.unpack_16(nodes[0].read_block(intf, 0x03, 2)), 5917)
        self.assertEqual(self.fake.freq[0], 5917)

    def test_unreachable(self):
        self.fake.stop()
        start = time.monotonic()
        self.assertEqual(self.discover(), [])
        self.assertLess(time.monotonic() - start, 3.0)

    def test_silent_far_end(self):
        '''A far end that stops answering without closing the connection (cable pulled)'''
        nodes = self.discover()
        intf = FakeInterface()
        ser = nodes[0].serial
        self.fake.silent = True
        reads = 0
        while not getattr(ser, 'rh_reopen_pending', False) and reads < 20:
            nodes[0].read_block(intf, 0x0D, 8)
            reads += 1
        self.assertTrue(ser.rh_reopen_pending, 'port not marked lost')
        self.assertFalse(ser.is_open)
        self.assertTrue(any('no response from network node' in m for m in intf.messages))
        # answering again: reopened by the next I/O attempts
        self.fake.silent = False
        self.assertTrue(wait_for(lambda: nodes[0].port_available(intf) or
                                 getattr(ser, 'rh_reopen_count', 0) > 0, 8.0), 'port not reopened')
        self.assertEqual(ser.rh_reopen_count, 1)
        self.assertTrue(wait_for(lambda: nodes[0].read_block(intf, 0x0D, 8) is not None, 3.0))

    def test_unanswered_command(self):
        '''A node that doesn't answer one command is not taken for a lost connection'''
        nodes = self.discover()
        intf = FakeInterface()
        self.fake.ignore = {0x23}
        for _ in range(4):
            self.assertIsNone(nodes[0].read_block(intf, 0x23, 1))  # 5 tries each, ~1.25 s
            self.assertIsNotNone(nodes[0].read_block(intf, 0x0D, 8))
        self.assertFalse(getattr(nodes[0].serial, 'rh_reopen_pending', False))

    def test_far_end_restart(self):
        '''The node's server goes away (bridge rebooted) and comes back'''
        nodes = self.discover()
        intf = FakeInterface()
        ser = nodes[0].serial
        self.fake.stop()
        reads = 0
        while not getattr(ser, 'rh_reopen_pending', False) and reads < 20:
            nodes[0].read_block(intf, 0x0D, 8)
            reads += 1
        self.assertTrue(ser.rh_reopen_pending, 'port not marked lost')
        # while it is away, reopen attempts fail without stalling
        start = time.monotonic()
        nodes[0].port_available(intf)
        self.assertLess(time.monotonic() - start, 0.2)
        self.fake = FakeNode(self.port).start()
        self.assertTrue(wait_for(lambda: nodes[0].port_available(intf) or
                                 getattr(ser, 'rh_reopen_count', 0) > 0, 8.0), 'port not reopened')
        self.assertTrue(wait_for(lambda: nodes[0].read_block(intf, 0x0D, 8) is not None, 3.0))
        self.assertNotEqual(ser._socket.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 0)

    def other_node(self):
        '''Returns a node on a second port, to check that it isn't held up by the first one'''
        other = FakeNode(free_port()).start()
        self.addCleanup(other.stop)
        nodes = serial_node.discover(0, None, ports=['socket://127.0.0.1:{}'.format(other.port)])
        self.addCleanup(nodes[0].serial.close)
        return nodes[0]

    def idle_interface(self, nodes):
        '''Returns an interface with the given nodes, all disabled (so not polled)'''
        intf = RHInterface.__new__(RHInterface)
        intf.nodes = nodes
        intf.info_node_obj = None
        intf.update_thread = None
        intf.log = lambda message: None
        for node in nodes:
            node.frequency = 0
        return intf

    def lose_port(self, node, intf):
        for _ in range(20):
            node.read_block(intf, 0x0D, 8)
            if getattr(node.serial, 'rh_reopen_pending', False):
                return
        self.fail('port not marked lost')

    def test_heartbeat_lost_port(self):
        '''A node on a port reported as lost is displayed with zero RSSI; until then the last value is held'''
        nodes = self.discover()
        intf = self.idle_interface(nodes)
        intf.lost_ports = set()
        for node in nodes:
            node.current_rssi = 50
            node.crossing_flag = True
        def shown():
            data = intf.get_heartbeat_json()
            return data['current_rssi'], data['crossing_flag']
        nodes[0].handle_port_error(intf, 'test')
        self.assertEqual(shown(), ([50] * SEATS, [True] * SEATS))
        self.assertFalse(intf.is_port_restored(self.url))
        intf.set_lost_ports([self.url])
        self.assertEqual(shown(), ([0] * SEATS, [False] * SEATS))
        self.assertEqual([node.current_rssi for node in nodes], [50] * SEATS)
        # reopened, then settings restored
        nodes[0].serial.rh_reopen_pending = False
        nodes[0].serial.rh_reopen_count = 1
        self.assertFalse(intf.is_port_restored(self.url))
        nodes[0].rh_restored_count = 1
        self.assertTrue(intf.is_port_restored(self.url))
        intf.set_lost_ports([])
        self.assertEqual(shown(), ([50] * SEATS, [True] * SEATS))

    def probe_fake_port(self, time_limit=2.0, **methods):
        '''Probes a fake (non-node) port; returns the time taken and the longest time other greenlets were held up'''
        defaults = {'open': lambda ser: setattr(ser, 'is_open', True), 'close': lambda ser: setattr(ser, 'is_open', False),
                    'read': lambda ser, size=1: b'', 'write': lambda ser, data: len(data),
                    'reset_input_buffer': lambda ser: None, 'reset_output_buffer': lambda ser: None}
        defaults.update(methods)
        gaps = []
        def watch():
            while True:
                start = time.monotonic()
                gevent.sleep(0.02)
                gaps.append(time.monotonic() - start)
        watcher = gevent.spawn(watch)
        try:
            with mock.patch.multiple(serial.Serial, **defaults), \
                    mock.patch.multiple(serial_node, BOOTLOADER_CHILL_TIME=0.05, PROBE_TIME_LIMIT_SECS=time_limit, PROBE_IO_LIMIT_SECS=0.5,
                                        PROBE_MIN_LIMIT_SECS=0.2, PROBE_OPEN_LIMIT_SECS=0.5):
                start = time.monotonic()
                self.assertEqual(serial_node.discover(0, None, ports=['nosuchport']), [])
                return time.monotonic() - start, max(gaps)
        finally:
            watcher.kill()

    def test_probe_not_a_node(self):
        '''A device that is not a node doesn't hold up the server, or the probing of the port'''
        sleep = time.sleep  # (not patched by gevent in this test)
        calls = []
        def slow_close(ser):
            if ser.is_open:
                sleep(0.3)
                ser.is_open = False
        def count_open(ser):
            calls.append(ser.baudrate)
            ser.is_open = True
        total, held = self.probe_fake_port(20.0, open=count_open)  # never answers
        self.assertEqual(calls, [115200, 115200, 921600, 921600] * 2)
        self.assertLess(held, 0.25)
        for methods in ({'close': slow_close},  # slow close (time limit reached)
                        {'open': lambda ser: sleep(3)},  # calls that don't return
                        {'close': lambda ser: sleep(3)}) + \
                       (({'read': lambda ser, size=1: sleep(3)}, {'write': lambda ser, data: sleep(3)}) if os.name == 'nt' else ()):
            total, held = self.probe_fake_port(**methods)
            self.assertLess(total, 4.0)
            self.assertLess(held, 0.25)
        # output that was not sent is discarded
        discards = []
        self.probe_fake_port(reset_output_buffer=lambda ser: discards.append(ser.is_open))
        self.assertGreater(len(discards), 0)
        self.assertTrue(all(discards))

    def test_probe_end(self):
        '''After a node is found its port is used normally'''
        ser = serial_node.new_port_obj('nosuchport', 115200, time.monotonic() + 5)
        ser.end_probe()
        with mock.patch.object(serial.Serial, 'read', lambda ser, size: threading.get_ident()):
            self.assertEqual(ser.read(1), threading.get_ident())
        nodes = self.discover()
        self.assertTrue(all(node.io_lock is serial_node.node_io_rlock_obj for node in nodes))

    def test_unsupported_urls(self):
        '''Bad URLs are skipped, and don't keep the ports after them from being opened'''
        self.nodes = serial_node.discover(0, None, ports=['rfc2217://127.0.0.1:{}'.format(self.port),
                                                          ' ' + self.url, 'nosuch://x:1', self.url])
        self.assertEqual(len(self.nodes), SEATS)

    def test_missing_port_log_level(self):
        '''A missing configured port is logged as a warning, or as an error if it is the port of the S32_BPill'''
        config = mock.Mock()
        for port, args, level in (('/dev/ttyAMA97', (0, config, False), 'WARNING'), ('/dev/ttyAMA97', (0, config, True), 'ERROR'),
                                  ('/dev/ttyACM97', (0, config, True), 'WARNING'), ('/dev/ttyACM97', (1, config, False), 'WARNING')):
            config.get_item.return_value = [port]
            with self.assertLogs(serial_node.logger, 'WARNING') as logs, \
                    mock.patch.object(serial_node, 'is_onboard_uart_port', SerialPortInfo.is_onboard_uart_port), \
                    mock.patch.object(serial_node, 'port_present', return_value=False):
                self.assertEqual(serial_node.discover(*args), [])
            self.assertEqual([rec.levelname for rec in logs.records], [level])

    @mock.patch.object(serial_node, 'REOPEN_INTERVAL_SECS', 0.3)
    @mock.patch.object(url_port, 'RETRY_MAX_SECS', 1.5)
    def test_silent_node_listener_up(self):
        '''The node is off but its bridge still accepts connections: few reconnects, no reopen reported,
           and another node is not held up'''
        nodes = self.discover()
        other = self.other_node()
        intf = FakeInterface()
        self.fake.silent = True
        self.lose_port(nodes[0], intf)
        conns = len(self.fake.conns)
        messages = len(intf.messages)
        longest = 0
        end = time.monotonic() + 3.5
        while time.monotonic() < end:
            for node in nodes:
                node.read_block(intf, 0x0D, 8)
            start = time.monotonic()
            self.assertIsNotNone(other.read_block(intf, 0x0D, 8))
            longest = max(longest, time.monotonic() - start)
            gevent.sleep(0.1)
        self.assertEqual(getattr(nodes[0].serial, 'rh_reopen_count', 0), 0)
        self.assertEqual(intf.messages[messages:], [])  # logged once
        self.assertLessEqual(len(self.fake.conns) - conns, 3)  # after 0.3, 0.6 and 1.2 s
        self.assertLess(longest, 0.5)
        self.fake.silent = False  # reopened once the node answers
        self.assertTrue(wait_for(lambda: nodes[0].read_block(intf, 0x0D, 8) is not None, 13.0))
        self.assertEqual(nodes[0].serial.rh_reopen_count, 1)

    def test_backoff_when_lost_again(self):
        nodes = self.discover()
        ser = nodes[0].serial
        intf = FakeInterface()
        waits = []
        for _ in range(4):
            nodes[0].handle_port_error(intf, 'test')
            waits.append(ser.rh_reopen_wait)
            ser.rh_next_reopen_time = 0
            self.assertTrue(wait_for(lambda: nodes[0].port_available(intf), 5.0))
        self.assertEqual(waits, [2, 4, 8, 10])
        ser.rh_reopened_time -= serial_node.NET_STABLE_SECS
        nodes[0].handle_port_error(intf, 'test')
        self.assertEqual(ser.rh_reopen_wait, 2)

    def test_node_off_at_first(self):
        '''A bridge with no answering node behind it counts as missing until the node answers'''
        self.fake.silent = True
        start = time.monotonic()
        self.assertEqual(self.discover(), [])
        self.assertLess(time.monotonic() - start, 5.0)
        self.assertFalse(SerialPortInfo.port_present(self.url))
        conns = len(self.fake.conns)
        self.assertFalse(SerialPortInfo.port_present(self.url))
        self.assertEqual(len(self.fake.conns), conns)  # (not asked again at once)
        self.fake.silent = False
        self.assertTrue(wait_for(lambda: SerialPortInfo.port_present(self.url), 5.0))
        self.assertEqual(len(self.discover()), SEATS)

    def test_open_port_not_probed(self):
        '''Port status and List Ports make no further connection to an open port'''
        nodes = self.discover()
        intf = self.idle_interface(nodes)
        conns = len(self.fake.conns)
        status = intf.get_serial_port_status(port_present_fn=SerialPortInfo.port_present)
        listing = SerialPortInfo.list_serial_ports([self.url], intf.get_open_serial_ports())
        self.assertEqual([p['description'] for p in listing['ports'] if p['device'] == self.url], ['Network node'])
        self.assertEqual(status[self.url]['nodes'], [1, 2])
        time.sleep(0.2)
        self.assertEqual(len(self.fake.conns), conns)
        # nor is it closed if the bridge refuses more connections
        self.fake.listener.close()
        intf.get_serial_port_status(port_present_fn=SerialPortInfo.port_present)
        self.assertFalse(getattr(nodes[0].serial, 'rh_reopen_pending', False))
        self.assertIsNotNone(nodes[0].read_block(FakeInterface(), 0x0D, 8))

    def test_idle_port_closed_by_bridge(self):
        '''With all its seats disabled, a closed connection is still noticed, and reopened'''
        nodes = self.discover()
        ser = nodes[0].serial
        intf = self.idle_interface(nodes)
        self.fake.conns[-1].shutdown(socket.SHUT_RDWR)
        time.sleep(0.2)
        intf.get_serial_port_status(port_present_fn=SerialPortInfo.port_present)
        self.assertTrue(ser.rh_reopen_pending)

        def reopened():
            intf.get_serial_port_status(port_present_fn=SerialPortInfo.port_present)
            return not ser.rh_reopen_pending
        self.assertTrue(wait_for(reopened, 5.0))
        self.assertIsNotNone(nodes[0].read_block(FakeInterface(), 0x0D, 8))

    def slow_open(self, nodes, secs, result):
        '''Loses the port and starts a reopen that takes a while'''
        real_open = serial_node.open_serial_port

        def open_fn(ser):
            gevent.sleep(secs)
            if result:
                real_open(ser)
            else:
                raise serial.SerialException('timeout')
        self.addCleanup(setattr, serial_node, 'open_serial_port', real_open)
        serial_node.open_serial_port = open_fn
        nodes[0].handle_port_error(FakeInterface(), 'test')
        nodes[0].serial.rh_next_reopen_time = 0
        nodes[0].port_available(FakeInterface())
        gevent.sleep(0.05)

    def test_slow_open_does_not_stall(self):
        '''The host vanishes: the connect attempt doesn't hold up another node'''
        nodes = self.discover()
        other = self.other_node()
        self.slow_open(nodes, 1.5, False)
        start = time.monotonic()
        for _ in range(5):
            nodes[0].read_block(FakeInterface(), 0x0D, 8)
            self.assertIsNotNone(other.read_block(FakeInterface(), 0x0D, 8))
        self.assertLess(time.monotonic() - start, 0.5)
        nodes[0].serial.rh_reopen_greenlet.join()

    def test_removed_during_reopen(self):
        '''A port removed while it is being reopened stays closed'''
        nodes = self.discover()
        intf = self.idle_interface(list(nodes))
        self.slow_open(nodes, 0.3, True)

        class Nodes(list):
            data = None
        intf.nodes = Nodes(nodes)
        intf.fwupd_serial_obj = None
        intf.remove_serial_ports([self.url])
        nodes[0].serial.rh_reopen_greenlet.join()
        self.assertFalse(nodes[0].serial.is_open)
        self.assertTrue(nodes[0].serial.rh_reopen_pending)

    def test_port_info(self):
        self.assertEqual(SerialPortInfo._norm_key(' Socket://Gate1.local:2217 '), 'socket://gate1.local:2217')
        self.assertTrue(SerialPortInfo.port_present(self.url))
        listing = SerialPortInfo.list_serial_ports([self.url])
        self.assertNotIn(self.url, listing['configured_missing'])
        entry = [p for p in listing['ports'] if p['device'] == self.url]
        self.assertEqual(len(entry), 1)
        self.assertEqual(entry[0]['configured'], self.url)
        self.fake.stop()
        url_port._probe_results.clear()
        self.assertFalse(SerialPortInfo.port_present(self.url))


if __name__ == '__main__':
    unittest.main()

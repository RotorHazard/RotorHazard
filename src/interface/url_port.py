'''Helpers for network nodes: serial ports given as a URL ("socket://host:port"), e.g. a node behind
a TCP-to-serial bridge.'''
import logging
import socket
from time import monotonic, sleep
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECS = 1.0  # limit for connecting to a network node
REPLY_TIMEOUT_SECS = 0.5  # time for a node to answer a probe
RETRY_MIN_SECS = 2.0  # time between attempts to reach a network node: doubled after each failed one,
RETRY_MAX_SECS = 10.0  #  up to this
PROBE_OK_SECS = 2.0  # how long the result of a successful probe is reused
CLOSE_DELAY_SECS = 0.3  # time for a (single-client) bridge to notice that a probe's connection was closed
KEEPALIVE_IDLE_SECS = 5  # TCP keepalive: idle time before the first probe,
KEEPALIVE_INTVL_SECS = 1  #  time between probes,
KEEPALIVE_COUNT = 3  #  and failed probes after which the connection is dropped

REVISION_REQUEST = b'\x22'  # READ_REVISION_CODE
REVISION_REPLY_SIZE = 3  # two bytes and checksum


def is_url_port(port):
    '''Returns True if the given port is a URL (e.g. "socket://host:port") rather than a device'''
    return isinstance(port, str) and '://' in port

def url_port_address(port):
    '''Returns (host, port) for a "socket://" URL, or None. (Not "rfc2217://": pyserial waits at least
       50 ms for a reply to each input flush there, which is too slow for polling nodes.)'''
    try:
        parts = urlsplit(port)
        if port == port.strip() and parts.scheme.lower() == 'socket' and parts.hostname and parts.port:
            return (parts.hostname, parts.port)
    except Exception:
        pass
    return None

def next_retry_delay(delay):
    '''Returns the time to wait after one more failed attempt'''
    return min(delay * 2, RETRY_MAX_SECS)

def is_revision_reply(data):
    '''Returns True if the given data is a valid reply to READ_REVISION_CODE'''
    return len(data) == REVISION_REPLY_SIZE and (data[0] != 0 or data[1] != 0) and \
           (data[0] + data[1]) & 0xFF == data[2]

def tune_socket(sock):
    '''Sets up the TCP socket of a network node: no Nagle delay (the node protocol sends small requests,
       some without a reply, so Nagle plus delayed ACKs would stall them 40-200 ms), and keepalive
       so that a dead connection is noticed'''
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError as ex:
        logger.warning("Unable to set TCP_NODELAY on network node: {}".format(ex))
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, 'TCP_KEEPIDLE'):  # Linux, Windows
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, KEEPALIVE_IDLE_SECS)
        elif hasattr(socket, 'SIO_KEEPALIVE_VALS'):  # Windows (older)
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, KEEPALIVE_IDLE_SECS * 1000, KEEPALIVE_INTVL_SECS * 1000))
        elif hasattr(socket, 'TCP_KEEPALIVE'):  # macOS
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPALIVE, KEEPALIVE_IDLE_SECS)
        if hasattr(socket, 'TCP_KEEPINTVL'):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, KEEPALIVE_INTVL_SECS)
        if hasattr(socket, 'TCP_KEEPCNT'):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, KEEPALIVE_COUNT)
    except (OSError, ValueError) as ex:
        logger.debug("Unable to set TCP keepalive on network node: {}".format(ex))

def open_port_answers(ser):
    '''Returns True if a node answers on the given open port object (blocks for up to its read timeout)'''
    try:
        ser.reset_input_buffer()
        ser.write(REVISION_REQUEST)
        return is_revision_reply(ser.read(REVISION_REPLY_SIZE))
    except OSError:  # (includes pyserial's exceptions)
        return False

def open_port_alive(ser):
    '''Returns False if the connection of the given open port object was closed or has failed.
       Sends nothing (dead peers are found by TCP keepalive) and takes no received data.'''
    sock = getattr(ser, '_socket', None)
    if sock is None:
        logger.debug("No socket found on open network port '{}'".format(getattr(ser, 'port', None)))
        return False
    try:
        return len(sock.recv(1, socket.MSG_PEEK)) > 0
    except BlockingIOError:  # open, with nothing received
        return True
    except OSError:
        return False

def _probe(port):
    addr = url_port_address(port)
    if not addr:
        return False
    data = b''
    try:
        with socket.create_connection(addr, timeout=CONNECT_TIMEOUT_SECS) as sock:
            sock.settimeout(REPLY_TIMEOUT_SECS)
            sock.sendall(REVISION_REQUEST)
            end_time = monotonic() + REPLY_TIMEOUT_SECS
            while len(data) < REVISION_REPLY_SIZE and monotonic() < end_time:
                chunk = sock.recv(REVISION_REPLY_SIZE - len(data))
                if not chunk:
                    break
                data += chunk
    except (OSError, ValueError):
        pass
    answered = is_revision_reply(data)
    if answered:  # the port is likely to be opened next
        sleep(CLOSE_DELAY_SECS)
    return answered

_probe_results = {}  # {port: (time, answered, how long the result is used)}

def url_port_answers(port):
    '''Returns True if a node answers at the given URL; a bridge that accepts the connection with no node
       behind it doesn't count. Not to be used while the port is open: single-client bridges would drop the
       open connection. Results are reused for a while (longer after repeated failures).
       Cooperative under gevent's monkey patching.'''
    last = _probe_results.get(port)
    if last and monotonic() - last[0] < last[2]:
        return last[1]
    answered = _probe(port)
    if answered:
        use_secs = PROBE_OK_SECS
    else:
        use_secs = next_retry_delay(last[2]) if last and not last[1] else RETRY_MIN_SECS
    _probe_results[port] = (monotonic(), answered, use_secs)
    return answered

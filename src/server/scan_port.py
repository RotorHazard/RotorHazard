'''Serial port with a node that is used only by the band scanner, and is not one of the nodes of the timer'''

import logging

import gevent.lock

import serial_node
from RHInterface import RHInterface, READ_FREQUENCY, READ_RHFEAT_FLAGS

logger = logging.getLogger(__name__)


class ScanPortInterface(RHInterface):
    '''Interface for access to the nodes on the port, separate from the one used for timing'''

    def discover_nodes(self, *args, **kwargs):
        pass

    def scan_end(self, node):
        super().scan_end(node)
        if node.scan_saved_freq and not self._port_lost(node):
            self.scan_tune(node, node.scan_saved_freq)


class ScanPort:
    '''Port selected on the Band Scanner page; it is only open while in use for scanning'''

    def __init__(self, port):
        self.port = port
        self.label = port  # for the page; includes the type of node once that is known
        self.type_name = 'esp32'  # type of scan source last used with the port
        self.scanner_mode = True  # True if the sample mode could be selected for it
        self.nodes = []
        self.lock = gevent.lock.RLock()  # held while opening the port
        self.interface = ScanPortInterface()

    def is_usable(self):
        '''Returns True if the port is open and its connection was not lost'''
        return bool(self.nodes) and not getattr(self.nodes[0].serial, 'rh_reopen_pending', False)

    def open(self):
        '''Opens the port and finds the node(s) on it; raises IOError if there are none'''
        self.close()
        info_nodes = []
        nodes = serial_node.discover(0, None, False, ports=[self.port], set_info_node_obj_fn=info_nodes.append)
        for node in info_nodes:  # (has no receivers)
            node.serial.close()
        if nodes and not self.interface.scan_supported(nodes[0]):
            nodes[0].serial.close()
            nodes = []
        if not nodes:
            raise IOError("Unable to connect to a node on port '{}'".format(self.port))
        io_lock = gevent.lock.RLock()  # (so that the nodes of the timer are not held up)
        for node in nodes:
            node.io_lock = io_lock
            node.init()
            if node.api_level >= 32:
                node.rhfeature_flags = self.interface.get_value_16(node, READ_RHFEAT_FLAGS) or 0
            node.scan_saved_freq = self.interface.get_value_16(node, READ_FREQUENCY)
        self.nodes = nodes
        self.label = '{} ({})'.format(nodes[0].firmware_proctype_str or 'USB', self.port)

    def close(self):
        nodes, self.nodes = self.nodes, []
        if nodes:
            nodes[0].serial.rh_removed = True  # (no further I/O)
            try:
                nodes[0].serial.close()
            except Exception as ex:
                logger.warning("Error closing serial port '{}': {}".format(self.port, ex))
            logger.info("Band scanner closed serial port '{}'".format(self.port))

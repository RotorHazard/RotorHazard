'''Text with details about the server and its host system (shown via the 'About RotorHazard' popup).'''

import json
import logging
import os
import platform
import shutil
import socket
import sys
from datetime import datetime
from time import monotonic

import RHUtils
from interface_mapper import InterfaceType

logger = logging.getLogger(__name__)

def format_uptime(secs):
    '''Returns the given number of seconds as text with days, hours and minutes.'''
    mins = int(secs) // 60
    days, hours, mins = mins // 1440, (mins // 60) % 24, mins % 60
    return ("{}d ".format(days) if days else "") + "{}h {}m".format(hours, mins)

def format_size(num_bytes):
    '''Returns the given number of bytes as text in MB or GB.'''
    if num_bytes < 1024 ** 3:
        return "{:.1f} MB".format(num_bytes / 1024 ** 2)
    return "{:.1f} GB".format(num_bytes / 1024 ** 3)

def get_memory_info():
    '''Returns the total and available memory of the host in bytes, or None if unable.'''
    if sys.platform == 'win32':
        import ctypes
        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong)] + \
                       [(name, ctypes.c_ulonglong) for name in ('ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', \
                        'ullAvailPageFile', 'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual')]
        status = MemoryStatusEx(dwLength=ctypes.sizeof(MemoryStatusEx))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.ullTotalPhys, status.ullAvailPhys
        return None
    if os.path.exists('/proc/meminfo'):
        with open('/proc/meminfo', 'r') as file_hnd:
            values = dict(line.split(':', 1) for line in file_hnd if ':' in line)
        return tuple(int(values[key].split()[0]) * 1024 for key in ('MemTotal', 'MemAvailable'))
    return None

def get_installer_info(program_dir):
    '''Returns the information saved by the RotorHazard installer (empty if it cannot be read), or None if the
       installer was not used; 'existing_python' is True if a Python from an earlier setup was kept.'''
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(program_dir)))
    info_path = os.path.join(root_dir, 'runtime', 'build_info.json')
    if not os.path.isfile(info_path):
        return None
    info = {}
    try:
        with open(info_path, 'r', encoding='utf-8') as file_hnd:
            data = json.load(file_hnd)
        if isinstance(data, dict):
            info = data
    except (OSError, ValueError) as ex:
        logger.debug("Unable to read installer information: {}".format(ex))
    info['existing_python'] = os.path.isfile(os.path.join(root_dir, 'existing_python.txt'))
    return info

def get_nodes_info(interface):
    '''Returns a list of (seats text, description) for the nodes; adjacent nodes with the same description are combined.'''
    groups = []  # [first seat, last seat, description]
    port_descs = {}  # description for each serial port (nodes on the same port are on one module)
    for idx, node in enumerate(interface.nodes):
        if getattr(node, 'provider_type', None) == InterfaceType.MOCK:
            desc = "mock"
        else:
            port = getattr(getattr(node, 'serial', None), 'port', None)
            i2c_addr = getattr(node, 'i2c_addr', None)
            items = [port or ("I2C 0x{:02x}".format(i2c_addr) if i2c_addr else None), node.firmware_proctype_str, \
                     "firmware " + node.firmware_version_str if node.firmware_version_str else None, \
                     "API {}".format(node.api_level) if node.api_level else None]
            desc = ", ".join(str(item) for item in items if item)
            if port:
                desc = port_descs.setdefault(port, desc)
        if groups and groups[-1][2] == desc:
            groups[-1][1] = idx + 1
        else:
            groups.append([idx + 1, idx + 1, desc])
    return [(str(first) if first == last else "{}-{}".format(first, last), desc) for first, last, desc in groups]

def get_server_details_text(racecontext, program_dir, data_dir, db_file):
    '''Returns text with details about the server and its host system; an item that cannot be fetched is left out.'''
    __ = racecontext.language.__
    state = racecontext.serverstate
    lines = []

    def add(label, value_fn):
        try:
            value = value_fn()
            if value not in (None, ''):
                lines.append("{}: {}".format(label, value))
        except Exception as ex:
            logger.debug("Unable to fetch '{}' for server details: {}".format(label, ex))

    def memory_str():
        info = get_memory_info()
        return "{} ({} {})".format(format_size(info[0]), format_size(info[1]), __("available")) if info else None

    def disk_str():
        usage = shutil.disk_usage(data_dir)
        return "{} ({} {})".format(format_size(usage.total), format_size(usage.free), __("available"))

    def plugins_str():
        return ", ".join("{} {}".format(plugin.name, (plugin.meta or {}).get('version') or '').strip() + \
                         ("" if plugin.loaded else " ({})".format(__("not loaded"))) \
                         for plugin in sorted(state.plugins or [], key=lambda plugin: plugin.name) if not plugin.is_bundled)

    def installer_version_str():
        commit = installer_info.get('commit')
        return "{}{}".format(installer_info['version'], " ({} {})".format(__("commit"), commit[:8]) if commit else "")

    lines.append("[{}]".format(__("RotorHazard Server")))
    add(__("Version"), lambda: state.release_version)
    add(__("Server API"), lambda: state.server_api_version)
    add(__("RHAPI"), lambda: state.rhapi_version)
    add(__("JSON API"), lambda: state.json_api_version)
    add(__("Latest Node API"), lambda: state.node_api_best)
    add(__("Started"), lambda: state.program_start_time_formatted)
    add(__("Uptime"), lambda: format_uptime(monotonic() - state.program_start_mtonic))
    add(__("Program path"), lambda: program_dir)
    add(__("Data path"), lambda: data_dir)
    add(__("Database size"), lambda: format_size(os.path.getsize(db_file)))
    add(__("HTTP port"), lambda: racecontext.serverconfig.get_item('GENERAL', 'HTTP_PORT'))
    add(__("Debug mode"), lambda: __("Yes") if racecontext.serverconfig.get_item('GENERAL', 'DEBUG') else __("No"))
    add(__("Secondary timers"), lambda: len(racecontext.serverconfig.get_item('GENERAL', 'SECONDARIES') or []))
    add(__("Plugins"), plugins_str)

    installer_info = get_installer_info(program_dir)
    lines.extend(["", "[{}]".format(__("Installer"))])
    add(__("RotorHazard installer used"), lambda: __("No") if installer_info is None else __("Yes"))
    if installer_info is not None:
        add(__("Installer version"), installer_version_str)
        add(__("Installer built"), lambda: installer_info.get('built'))
        add(__("Installer Python"), lambda: __("Existing Python kept") if installer_info['existing_python'] else __("Included with installer"))

    lines.extend(["", "[{}]".format(__("Nodes"))])
    add(__("Number of nodes"), lambda: len(racecontext.interface.nodes))
    try:
        for seats, desc in get_nodes_info(racecontext.interface):
            lines.append("{} {}: {}".format(__("Node"), seats, desc))
    except Exception as ex:
        logger.debug("Unable to fetch nodes for server details: {}".format(ex))

    lines.extend(["", "[{}]".format(__("Host System"))])
    add(__("Machine"), lambda: (RHUtils.getHostModelStr() or '').strip('\0\n '))
    add(__("OS"), RHUtils.getHostOsInfoStr)
    add(__("Processor"), lambda: "{} ({} {})".format(platform.machine(), os.cpu_count(), __("cores")))
    add(__("Memory"), memory_str)
    add(__("Disk"), disk_str)
    add(__("Hostname"), socket.gethostname)
    add(__("IP address"), RHUtils.getLocalIPAddress)
    add(__("Time"), lambda: datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %z'))
    add(__("Python version"), RHUtils.getPythonVersionStr)
    if sys.prefix != sys.base_prefix:
        add(__("Python venv"), lambda: sys.prefix)
    else:
        add(__("Python path"), lambda: sys.executable)
    add(__("Hardware GPIO"), lambda: RHUtils.get_GPIO_type_str().replace("True", __("Yes")).replace("False", __("No")))
    add(__("S32_BPill board"), lambda: __("Yes") if RHUtils.is_S32_BPill_board() else __("No"))
    return "\n".join(lines)

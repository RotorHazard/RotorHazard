# Flashing of ESP32 node firmware packages via esptool

import hashlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import zipfile
import requests
try:
    from util.SerialPortInfo import port_present as port_present_fn
except ImportError:
    def port_present_fn(port, wait_secs=0):
        return True

ESPTOOL_MIN_VERSION = "4.8.1"  # first version with ESP32-C5 support
ESPTOOL_REQ_STR = "esptool>=" + ESPTOOL_MIN_VERSION
MAX_PACKAGE_SIZE = 8000000
MANIFEST_NAME = "manifest.json"
ERASE_SRC_MAX_SIZE = 1  # .bin file of at most this size selects an erase of an ESP32 node
ESPTOOL_ATTEMPTS = 3  # esptool runs, while it fails before writing to flash
ESPTOOL_RETRY_DELAY_SECS = 1.0
ESPTOOL_WRITE_PREFIXES = ("Writing at", "Wrote ")  # esptool output once writing to flash has started
ESPTOOL_CONNECTED_PREFIXES = ("Connected to", "Chip is", "Detecting chip type")  # (v5, v4) once connected
ESPTOOL_PART_START_PREFIXES = ("Writing '", "Compressed ")  # esptool output at the start of each part
ESPTOOL_PROGRESS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
ESPTOOL_PROGRESS_STEP_PCT = 25.0  # write progress shown about every this many percent
PORT_WAIT_SECS = 5.0  # time to wait for a missing serial port to appear
# on-board (host) UART device names (such as /dev/serial0 on Raspberry Pi), with no DTR/RTS lines for esptool to reset with
HOST_UART_NAME_RE = re.compile(r"tty(AMA|S)\d+")
FW_TEXT_BAUD = 921600  # baud rate of Widscan58 text commands on its UART pins
FW_TEXT_MONITOR_CMD = (b"PROTOCOL MONITOR\n", b"OK\n")  # (lap-timer mode refuses BOOTLOADER)
FW_TEXT_BOOTLOADER_CMD = (b"BOOTLOADER\n", b"OK BOOTLOADER\n")
FW_TEXT_PROTOCOL_CMD = (b"PROTOCOL?\n", b"PROTOCOL ")  # (answered in lap-timer and monitor modes)
FW_TEXT_REPLY_SECS = 1.0
FW_TEXT_REPLY_PREFIXES = ("OK", "ERR")  # (start of replies to setting commands)
FW_START_WAIT_SECS = 6.0  # time to wait for the node firmware to answer after a reset
FW_START_QUERY_SECS = 0.5
FW_SETTINGS_WAIT_SECS = 15.0  # time to wait for the node firmware to answer before applying settings after flashing
FW_SETTINGS_RETRY_SECS = 0.5
FW_PACKAGE_NAME_WIDSCAN58 = "widscan58"  # (package name, lowercase)
# Widscan58 settings values applied to the node after flashing, if this file is at the location of the package
FW_DEFAULTS_NAME_WIDSCAN58 = "widscan58_esp32c5_defaults.json"
ROM_BAUD = 115200  # baud rate of ESP32 boot-ROM output
ROM_OUTPUT_MARKER = b"ESP-ROM:"  # start of ESP32 boot-ROM output (repeated while there is no valid firmware)
ROM_OUTPUT_WAIT_SECS = 2.0
BOOTLOADER_START_SECS = 0.5  # time for the chip to restart into ROM download mode
GPIO_RESET_PIN = 17  # Raspberry Pi GPIO (pin 11) wired to the ESP32 EN (reset) pin, as for S32_BPill
GPIO_BOOT_PIN = 27   # Raspberry Pi GPIO (pin 13) wired to the ESP32 BOOT pin (GPIO28 on the ESP32-C5)
GPIO_PULSE_SECS = 0.1
DOWNLOAD_HEADERS ={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:87.0) Gecko/20100101 Firefox/87.0"}

# processor-type prefixes reported by ESP32 nodes that are flash-updated via esptool
ESP32_PROCTYPE_PREFIXES = ("Widscan58")
# board names reported as processor type by FPVGate C5MK nodes
FPVGATE_BOARD_NAMES = ("c5zero", "xiaoc5", "c5mkaio")
# processor type a generic ESP32-C5 node firmware can report: it claims no firmware-specific scanner protocol,
# only that its seats answer the standard node commands used for scanning (WRITE_FREQUENCY, READ_FREQUENCY,
# and READ_LAP_PASS_STATS at API level 32 or later)
C5_GENERIC_PROCTYPE = "c5_generic"
# FPVGate C5MK release package: .zip file with these parts (no manifest), at the offsets given in its INSTALL.md
FPVGATE_PARTS = (("bootloader.bin", 0x2000), ("partitions.bin", 0x8000), \
                 ("ota_data_initial.bin", 0xf000), ("firmware.bin", 0x20000))
FPVGATE_APP_PART_NAME = "firmware.bin"
FPVGATE_SUMS_NAME = "SHA256SUMS"
ESP_IMAGE_MAGIC = 0xE9
ESP_APP_DESC_OFFSET = 32  # (after image header and first segment header)
ESP_APP_DESC_MAGIC = 0xABCD5432
ESP_CHIP_IDS = {23: "ESP32-C5"}  # chip families by image-header chip id

# returns True if given processor type is that of a node running firmware that accepts the bootloader text command
def accepts_bootloader_cmd(proctype_str):
    return bool(proctype_str) and proctype_str.startswith(ESP32_PROCTYPE_PREFIXES)

# returns True if given processor type is that of an ESP32 node that is flash-updated via esptool
def is_esp32_proctype(proctype_str):
    return bool(proctype_str) and (proctype_str.startswith(ESP32_PROCTYPE_PREFIXES) or \
                                   proctype_str in FPVGATE_BOARD_NAMES)

# returns the FPVGate C5MK board name for given processor type, or None if not an FPVGate node
def fpvgate_board_name(proctype_str):
    return proctype_str if proctype_str in FPVGATE_BOARD_NAMES else None

# firmware package: .zip file with 'manifest.json' (ESP Web Tools format) and the parts it lists,
#  or manifest .json file with the parts at paths relative to it, or FPVGate C5MK release package
class FwPackage:
    def __init__(self, name, version, date, chip_family, parts):
        self.name = name
        self.version = version
        self.date = date
        self.chip_family = chip_family
        self.parts = parts  # list of (offset, path, data)
        self.fallback_src = None  # .zip file used when manifest files were not found
        self.board_name = None  # FPVGate C5MK board name, if an FPVGate package

    def chip_arg(self):
        return self.chip_family.lower().replace("-", "")

    def total_size(self):
        return sum(len(p[2]) for p in self.parts)

    def summary_str(self):
        return "{} {}{}, {}".format(self.name, self.version, \
                                    (" (" + self.date + ")") if self.date else "", self.chip_family)

# error raised when a firmware file is not found
class FwFileNotFoundError(RuntimeError):
    pass

def _is_url(src_str):
    return src_str.startswith("http://") or src_str.startswith("https://")

# returns True if given source string names a manifest .json file
def is_manifest_src(src_str):
    return bool(src_str) and src_str.strip().lower().endswith(".json")

# returns True if given source string names a firmware package (.zip or manifest .json file)
def is_fw_package_src(src_str):
    return bool(src_str) and (src_str.strip().lower().endswith(".zip") or is_manifest_src(src_str))

# returns True if given source is a .bin file of at most one byte (such as 'empty.bin'), which selects an erase of
#  the flash memory of an ESP32 node
def is_erase_src(src_str):
    if not (src_str and src_str.strip().lower().endswith(".bin")):
        return False
    try:
        return len(load_package_data(src_str, True)) <= ERASE_SRC_MAX_SIZE
    except Exception:
        return False

# reads given source (URL or local file) to bytes
def load_package_data(src_str, allow_empty=False):
    src_str = src_str.strip()
    if _is_url(src_str):
        resp = requests.get(src_str, headers=DOWNLOAD_HEADERS, timeout=60)
        if resp.status_code == 404:
            raise FwFileNotFoundError("File not found: {}".format(src_str))
        if resp.status_code != 200:
            raise RuntimeError("Error reading file data, HTTP status code: {}".format(resp.status_code))
        data = resp.content
    else:
        try:
            with open(src_str, "rb") as file_obj:
                data = file_obj.read(MAX_PACKAGE_SIZE + 1)
        except FileNotFoundError:
            raise FwFileNotFoundError("File not found: {}".format(src_str))
    if len(data) <= 0 and not allow_empty:
        raise RuntimeError("File data size is zero")
    if len(data) > MAX_PACKAGE_SIZE:
        raise RuntimeError("File data size too large")
    return data

# checks manifest build and parts (read via given function), returns FwPackage
def _parse_manifest(manifest, read_part_fn, chip_family=None):
    if not isinstance(manifest, dict):
        raise RuntimeError("Invalid '{}' data".format(MANIFEST_NAME))
    builds = manifest.get("builds") or []
    if chip_family:
        builds = [b for b in builds if str(b.get("chipFamily", "")).lower() == chip_family.lower()]
    if not builds:
        raise RuntimeError("No matching build found in '{}'".format(MANIFEST_NAME))
    build = builds[0]
    build_chip = str(build.get("chipFamily", ""))
    if not build_chip.upper().startswith("ESP32"):
        raise RuntimeError("Unsupported chip family: '{}'".format(build_chip))
    parts = []
    total_size = 0
    for part in build.get("parts") or []:
        path = part.get("path")
        offset = part.get("offset")
        if not path or not isinstance(offset, int) or offset < 0:
            raise RuntimeError("Invalid part entry in '{}'".format(MANIFEST_NAME))
        part_data = read_part_fn(path)
        total_size += len(part_data)
        if total_size > MAX_PACKAGE_SIZE:
            raise RuntimeError("Firmware data size too large")
        if "size" in part and part["size"] != len(part_data):
            raise RuntimeError("Size mismatch for part file '{}'".format(path))
        if "sha256" in part and \
                hashlib.sha256(part_data).hexdigest().lower() != str(part["sha256"]).lower():
            raise RuntimeError("SHA-256 mismatch for part file '{}'".format(path))
        parts.append((offset, path, part_data))
    if not parts:
        raise RuntimeError("No parts listed for build in '{}'".format(MANIFEST_NAME))
    return FwPackage(str(manifest.get("name", "")), str(manifest.get("version", "")), \
                     str(manifest.get("date", "")), build_chip, parts)

def _load_manifest_json(data):
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError:
        raise RuntimeError("Invalid '{}' data".format(MANIFEST_NAME))

# parses firmware package (.zip) data, checks part sizes and sha256 values, returns FwPackage
def parse_package(data, chip_family=None):
    try:
        zip_obj = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise RuntimeError("File is not a valid .zip file")
    with zip_obj:
        try:
            manifest = _load_manifest_json(zip_obj.read(MANIFEST_NAME))
        except KeyError:
            if FPVGATE_APP_PART_NAME in zip_obj.namelist():
                return _parse_fpvgate_zip(zip_obj, chip_family)
            raise RuntimeError("No '{}' found in .zip file".format(MANIFEST_NAME))
        def read_part(path):
            try:
                return zip_obj.read(path)
            except KeyError:
                raise RuntimeError("Part file '{}' not found in .zip file".format(path))
        return _parse_manifest(manifest, read_part, chip_family)

def _desc_str(data):
    return data.split(b"\0", 1)[0].decode("utf-8", "replace").strip()

# returns (chip_family, project_name, version, date_time) from given ESP-IDF application image
def parse_app_image(data):
    if len(data) < ESP_APP_DESC_OFFSET + 256 or data[0] != ESP_IMAGE_MAGIC:
        raise RuntimeError("Firmware file is not an ESP32 application image")
    chip_id = struct.unpack_from("<H", data, 12)[0]
    chip_family = ESP_CHIP_IDS.get(chip_id)
    if not chip_family:
        raise RuntimeError("Unsupported chip id in firmware file: {}".format(chip_id))
    desc = data[ESP_APP_DESC_OFFSET:ESP_APP_DESC_OFFSET + 256]
    if struct.unpack_from("<I", desc, 0)[0] != ESP_APP_DESC_MAGIC:
        raise RuntimeError("No application description found in firmware file")
    version = _desc_str(desc[16:48])
    project_name = _desc_str(desc[48:80])
    date_time = (_desc_str(desc[96:112]) + " " + _desc_str(desc[80:96])).strip()
    return chip_family, project_name, version, date_time

# parses FPVGate C5MK release package (.zip without manifest), checks parts against its SHA256SUMS file
def _parse_fpvgate_zip(zip_obj, chip_family=None):
    names = zip_obj.namelist()
    sums = {}
    if FPVGATE_SUMS_NAME in names:
        for line in zip_obj.read(FPVGATE_SUMS_NAME).decode("utf-8-sig", "replace").splitlines():
            fields = line.split()
            if len(fields) == 2:
                sums[fields[1].lstrip("*")] = fields[0].lower()
    parts = []
    for path, offset in FPVGATE_PARTS:
        if path not in names:
            raise RuntimeError("Part file '{}' not found in .zip file".format(path))
        part_data = zip_obj.read(path)
        if sums and hashlib.sha256(part_data).hexdigest().lower() != sums.get(path):
            raise RuntimeError("SHA-256 mismatch for part file '{}'".format(path))
        parts.append((offset, path, part_data))
    build_chip, project_name, version, date_time = parse_app_image(parts[-1][2])
    if chip_family and build_chip.lower() != chip_family.lower():
        raise RuntimeError("No matching build found in .zip file")
    package = FwPackage(project_name, version, date_time, build_chip, parts)
    board_str = version.rpartition("+")[2] if "+" in version else None
    package.board_name = board_str if board_str in FPVGATE_BOARD_NAMES else None
    return package

# returns the source (URL or local file) for a part path given in the manifest at the given source
def manifest_part_src(manifest_src, path):
    if _is_url(path):
        return path
    if _is_url(manifest_src):
        return urllib.parse.urljoin(manifest_src, path)
    return os.path.join(os.path.dirname(os.path.abspath(manifest_src)), *path.replace("\\", "/").split("/"))

# loads manifest .json file (URL or local file) and the parts it lists, returns FwPackage
def load_manifest_package(src_str, chip_family=None):
    src_str = src_str.strip()
    manifest = _load_manifest_json(load_package_data(src_str))
    return _parse_manifest(manifest, lambda path: load_package_data(manifest_part_src(src_str, path)), chip_family)

# returns the .zip source named like the given manifest source
def manifest_fallback_src(src_str):
    src_str = src_str.strip()
    return src_str[:-len(".json")] + ".zip"

# loads and parses firmware package from given source (URL or local file); for a manifest .json file
#  whose files are not found, the similarly-named .zip file is used if present
def load_package(src_str, chip_family=None):
    if not is_manifest_src(src_str):
        return parse_package(load_package_data(src_str), chip_family)
    try:
        return load_manifest_package(src_str, chip_family)
    except FwFileNotFoundError as ex:
        zip_src = manifest_fallback_src(src_str)
        try:
            zip_data = load_package_data(zip_src)
        except FwFileNotFoundError:
            raise RuntimeError("{} (and '{}' not found)".format(ex, zip_src))
        package = parse_package(zip_data, chip_family)
        package.fallback_src = zip_src
        return package

# returns True if the given package is Widscan58 firmware
def is_widscan58_package(package):
    return str(package.name).lower().startswith(FW_PACKAGE_NAME_WIDSCAN58)

# returns True if given processor type is that of a node running Widscan58 firmware
def is_widscan58_proctype(proctype_str):
    return bool(proctype_str) and proctype_str.lower().startswith(FW_PACKAGE_NAME_WIDSCAN58)

# returns the source (URL or local file) of the Widscan58 settings-defaults file at the location of the given package source
def fw_defaults_src(package_src):
    return manifest_part_src(package_src.strip(), FW_DEFAULTS_NAME_WIDSCAN58)

# reads and parses settings-defaults .json file (URL or local file), returns dict of values;
#  raises FwFileNotFoundError if not found
def load_fw_defaults(src_str):
    try:
        values = json.loads(load_package_data(src_str).decode("utf-8"))
    except ValueError as ex:
        raise RuntimeError("Invalid JSON data: {}".format(ex))
    if not isinstance(values, dict):
        raise RuntimeError("JSON data is not an object")
    return values

def _version_tuple(ver_str):
    nums = []
    for item in str(ver_str).split("."):
        digits = ""
        for ch in item:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        nums.append(int(digits))
        if len(nums) >= 3:
            break
    return tuple(nums)

# returns version string of installed esptool, or None if not installed
def get_esptool_version():
    try:
        import importlib.metadata
        return importlib.metadata.version("esptool")
    except Exception:
        return None

# returns True if esptool needs to be installed (or upgraded) before flashing
def esptool_needs_install():
    ver_str = get_esptool_version()
    return (not ver_str) or _version_tuple(ver_str) < _version_tuple(ESPTOOL_MIN_VERSION)

# runs given command and sends its output lines to given function; returns exit code
def _run_cmd(args, output_fn):
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, \
                            stdin=subprocess.DEVNULL, env=env)
    for line in iter(proc.stdout.readline, b''):
        text = line.decode("utf-8", errors="replace").rstrip("\r\n")
        text = text.split("\r")[-1].rstrip()  # keep last part of overwritten progress line
        if text:
            output_fn(text)
    proc.stdout.close()
    return proc.wait()

# returns pip constraint lines that pin installed packages (other than esptool) at their current versions
def installed_package_constraints():
    import importlib.metadata
    versions = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name")
        if name and dist.version:
            key = name.lower().replace("_", "-").replace(".", "-")
            if key != "esptool" and key not in versions:
                versions[key] = "{}=={}".format(name, dist.version)
    return sorted(versions.values(), key=str.lower)

# installs esptool into the Python environment running the server, without changing
#  installed packages (files of loaded modules can't be replaced on Windows); returns True if successful
def install_esptool(output_fn):
    output_fn("Installing {} via pip".format(ESPTOOL_REQ_STR))
    with tempfile.TemporaryDirectory(prefix="rh_esptool_") as tmp_dir:
        constraints_file = os.path.join(tmp_dir, "constraints.txt")
        with open(constraints_file, "w") as file_obj:
            file_obj.write("\n".join(installed_package_constraints()) + "\n")
        ret_val = _run_cmd([sys.executable, "-m", "pip", "install", "--upgrade", \
                            "-c", constraints_file, ESPTOOL_REQ_STR], output_fn)
    if ret_val != 0:
        output_fn("Install of esptool failed (exit code {})".format(ret_val))
        return False
    if esptool_needs_install():
        output_fn("Install of esptool did not provide version {} or later".format(ESPTOOL_MIN_VERSION))
        return False
    output_fn("Installed esptool version {}".format(get_esptool_version()))
    return True

# returns True if given serial port is an on-board (host) UART, such as /dev/serial0 on Raspberry Pi
def is_host_uart_port(port_str):
    if not port_str or sys.platform.startswith(("win", "darwin")):
        return False
    try:
        name = os.path.basename(os.path.realpath(port_str.strip()))
    except Exception:
        return False
    return bool(HOST_UART_NAME_RE.fullmatch(name))

# reads from given open serial port until given reply is received; returns True if received
def _read_reply(serial_obj, reply, timeout_secs):
    data = b""
    deadline = time.monotonic() + timeout_secs
    while time.monotonic() < deadline:
        data += serial_obj.read(max(1, serial_obj.in_waiting))
        if reply in data:
            return True
    return False

# sends the Widscan58 text commands that restart the chip into ROM download mode; returns True if acknowledged
def send_bootloader_command(port_str, output_fn):
    try:
        import serial
        with serial.Serial(port_str, FW_TEXT_BAUD, timeout=0.05) as serial_obj:
            serial_obj.reset_input_buffer()
            for cmd, reply in (FW_TEXT_MONITOR_CMD, FW_TEXT_BOOTLOADER_CMD):
                serial_obj.write(cmd)
                serial_obj.flush()
                if not _read_reply(serial_obj, reply, FW_TEXT_REPLY_SECS):
                    output_fn("No reply from node firmware to '{}' command".format(cmd.decode().strip()))
                    return False
        return True
    except Exception as ex:
        output_fn("Error sending bootloader command: {}".format(ex))
        return False

# returns True if the node firmware at the given port answers a text command within the given time
def node_firmware_answers(port_str, wait_secs=FW_START_WAIT_SECS):
    cmd, reply = FW_TEXT_PROTOCOL_CMD
    deadline = time.monotonic() + wait_secs
    try:
        import serial
        with serial.Serial(port_str, FW_TEXT_BAUD, timeout=0.05) as serial_obj:
            while time.monotonic() < deadline:
                serial_obj.write(cmd)
                serial_obj.flush()
                if _read_reply(serial_obj, reply, FW_START_QUERY_SECS):
                    return True
    except Exception:
        pass
    return False

# returns True if the node firmware at the given port answers a text command within the given time, retrying
#  while the port cannot be opened (as while a USB port reappears after a reset)
def wait_node_firmware_answers(port_str, wait_secs):
    deadline = time.monotonic() + wait_secs
    while True:
        remaining_secs = deadline - time.monotonic()
        if remaining_secs <= 0:
            return False
        if node_firmware_answers(port_str, remaining_secs):
            return True
        time.sleep(FW_SETTINGS_RETRY_SECS)

# sends text command line to the node firmware at the given open serial port; returns the first received line
#  (without its line ending) that starts with one of the given reply prefixes (other lines, such as boot-log
#  output, are skipped), or None if no reply was received
def _send_fw_text_command(serial_obj, line_str, reply_prefixes=FW_TEXT_REPLY_PREFIXES, \
                          timeout_secs=FW_TEXT_REPLY_SECS):
    serial_obj.reset_input_buffer()
    serial_obj.write((line_str + "\n").encode("ascii"))
    serial_obj.flush()
    data = b""
    deadline = time.monotonic() + timeout_secs
    while time.monotonic() < deadline:
        data += serial_obj.read(max(1, serial_obj.in_waiting))
        while True:
            end_pos = data.find(b"\n")
            if end_pos < 0:
                break
            reply_str = data[:end_pos].decode("utf-8", "replace").rstrip("\r")
            data = data[end_pos+1:]
            if reply_str.startswith(reply_prefixes):
                return reply_str
    return None

# applies settings to the Widscan58 node firmware at the given port and saves them to its persistent memory:
#  waits for the firmware to answer, reads its configuration ('CONFIG?'), and sends the commands returned by
#  'commands_fn' (given the configuration dict) followed by 'CONFIG SAVE'; returns True if successful
def apply_fw_settings(port_str, commands_fn, output_fn, wait_secs=FW_SETTINGS_WAIT_SECS):
    if not wait_node_firmware_answers(port_str, wait_secs):
        output_fn("Node firmware is not answering")
        return False
    try:
        import serial
        with serial.Serial(port_str, FW_TEXT_BAUD, timeout=0.05) as serial_obj:
            reply_str = _send_fw_text_command(serial_obj, "CONFIG?", ("CONFIG {",) + FW_TEXT_REPLY_PREFIXES)
            if not reply_str or not reply_str.startswith("CONFIG {"):
                output_fn("Unexpected reply to 'CONFIG?' command: {}".format(reply_str))
                return False
            config = json.loads(reply_str[len("CONFIG "):])
            for cmd_str in commands_fn(config) + ["CONFIG SAVE"]:
                reply_str = _send_fw_text_command(serial_obj, cmd_str)
                if reply_str != "OK":
                    output_fn("Error from '{}' command: {}".format(cmd_str, reply_str if reply_str else "no reply"))
                    return False
        return True
    except Exception as ex:
        output_fn("Error applying settings: {}".format(ex))
        return False

# returns True if ESP32 boot-ROM output (as from a module without valid firmware, which keeps restarting)
#  is received at the given serial port within the given time
def has_esp32_rom_output(port_str, wait_secs=ROM_OUTPUT_WAIT_SECS):
    try:
        import serial
        with serial.Serial(port_str, ROM_BAUD, timeout=0.05) as serial_obj:
            serial_obj.reset_input_buffer()
            return _read_reply(serial_obj, ROM_OUTPUT_MARKER, wait_secs)
    except Exception:
        return False

# restarts the node on the given on-board UART after flashing (via GPIO for esptool v4, as esptool v5 does a
#  watchdog reset) and checks that its firmware answers; returns True if it does
def restart_node(port_str, esptool_ver_str, output_fn):
    if _version_tuple(esptool_ver_str) < (5,) and gpio_reset(False, output_fn):
        output_fn("Reset node via GPIO{}".format(GPIO_RESET_PIN))
    if node_firmware_answers(port_str):
        output_fn("Node firmware is running")
        return True
    output_fn("Node firmware is not answering; press the reset button on the module or power-cycle the timer")
    return False

def _get_rh_gpio():
    try:
        try:
            import util.RH_GPIO as rh_gpio
        except ImportError:
            import RH_GPIO as rh_gpio
        return rh_gpio if rh_gpio.is_real_hw_GPIO() else None
    except Exception:
        return None

# pulses the Raspberry Pi GPIO wired to the ESP32 reset pin, holding the one wired to its BOOT pin low if 'boot_flag'
#  (for ROM download mode); returns False if hardware GPIO is not available
def gpio_reset(boot_flag, output_fn):
    rh_gpio = _get_rh_gpio()
    if not rh_gpio:
        return False
    pins = (GPIO_RESET_PIN, GPIO_BOOT_PIN) if boot_flag else (GPIO_RESET_PIN,)
    try:
        rh_gpio.setmode(rh_gpio.BCM)
        for pin in reversed(pins):
            rh_gpio.setup(pin, rh_gpio.OUT)
            rh_gpio.output(pin, rh_gpio.LOW)
        time.sleep(GPIO_PULSE_SECS)
        rh_gpio.output(GPIO_RESET_PIN, rh_gpio.HIGH)
        time.sleep(GPIO_PULSE_SECS)
        for pin in pins:
            rh_gpio.setup(pin, rh_gpio.IN, pull_up_down=rh_gpio.PUD_UP)
            rh_gpio.close_channel(pin)
        return True
    except Exception as ex:
        output_fn("Error resetting node via GPIO: {}".format(ex))
        return False

# puts the ESP32 on the given on-board UART into ROM download mode, via a firmware command (if 'fw_cmd_flag';
#  bytes sent to a chip already in download mode upset its baud-rate detection) or else via Raspberry Pi GPIO
#  reset and boot lines; returns True if one was done
def enter_download_mode(port_str, output_fn, fw_cmd_flag=True):
    if fw_cmd_flag and send_bootloader_command(port_str, output_fn):
        output_fn("Node firmware restarting into bootloader mode")
        time.sleep(BOOTLOADER_START_SECS)
        return True
    if gpio_reset(True, output_fn):
        output_fn("Reset node into bootloader mode via GPIO{} (reset) and GPIO{} (boot)".\
                  format(GPIO_RESET_PIN, GPIO_BOOT_PIN))
        return True
    output_fn("Unable to put node into bootloader mode; hold its BOOT button while pressing its reset button")
    return False

# returns esptool arguments for running the given command (esptool v5 name) on the given chip (esptool v5 or v4
#  syntax); for an on-board UART the chip is put into ROM download mode beforehand, and restarted via a watchdog
#  reset (v5) or GPIO afterward
def _esptool_cmd_args(port_str, chip_arg, cmd_str, esptool_ver_str, host_uart_flag):
    v5_flag = _version_tuple(esptool_ver_str) >= (5,)
    if host_uart_flag:
        before_str = "no-reset"
        after_str = "watchdog-reset" if v5_flag else "no-reset"
    else:
        before_str = "default-reset"
        after_str = "hard-reset"
    if not v5_flag:
        before_str, after_str, cmd_str = (x.replace("-", "_") for x in (before_str, after_str, cmd_str))
    return ["--chip", chip_arg, "--port", port_str, "--before", before_str, "--after", after_str, cmd_str]

# returns esptool arguments for writing the given package to flash (esptool v5 or v4 syntax)
def build_esptool_args(port_str, package, part_files, esptool_ver_str, host_uart_flag=False):
    args = _esptool_cmd_args(port_str, package.chip_arg(), "write-flash", esptool_ver_str, host_uart_flag)
    for (offset, _path, _data), file_str in zip(package.parts, part_files):
        args += ["0x{:x}".format(offset), file_str]
    return args

# returns esptool arguments for erasing all of the flash memory (esptool v5 or v4 syntax)
def build_esptool_erase_args(port_str, esptool_ver_str, host_uart_flag=False):
    return _esptool_cmd_args(port_str, "auto", "erase-flash", esptool_ver_str, host_uart_flag)

# shapes esptool output for display: the output of an attempt is held until connected to the chip (so a failed
#  connection attempt can be shown as one line), write progress is shown about every 25 %, and temporary
#  part-file paths are shown as part names
class EsptoolOutputFilter:
    def __init__(self, output_fn, path_names=None):
        self.output_fn = output_fn
        self.path_names = path_names or {}
        self.held = []
        self.connected = False
        self.write_started = False
        self.next_pct = 0.0

    def __call__(self, text):
        for path, name in self.path_names.items():
            text = text.replace(path, name)
        if text.startswith(ESPTOOL_WRITE_PREFIXES):
            self.write_started = True
        if not self.connected:
            self.held.append(text)
            if text.startswith(ESPTOOL_CONNECTED_PREFIXES):
                self.connected = True
                self.show_held()
            return
        if text.startswith(ESPTOOL_PART_START_PREFIXES):
            self.next_pct = 0.0  # (progress of next part)
        elif text.startswith("Writing at"):
            match = ESPTOOL_PROGRESS_RE.search(text)
            if match:
                pct = float(match.group(1))
                if pct < self.next_pct and pct < 100.0:
                    return
                self.next_pct = (int(pct // ESPTOOL_PROGRESS_STEP_PCT) + 1) * ESPTOOL_PROGRESS_STEP_PCT
        self.output_fn(text)

    def show_held(self):
        for line in self.held:
            self.output_fn(line)
        self.held = []

    # returns the line of held output that best describes the error
    def error_summary(self):
        for line in reversed(self.held):
            if line.upper().startswith(("ERROR", "A FATAL ERROR")):
                return line
        for line in reversed(self.held):
            if "error" in line.lower() and not line.startswith("Note"):
                return line
        return self.held[-1] if self.held else ""

# runs esptool with the given arguments for the ESP32 at the given serial port, retrying while it fails before
#  writing to flash; for an on-board UART the firmware bootloader command is sent (if 'fw_cmd_flag') before the
#  first attempt only; returns True if successful
def _run_esptool(port_str, args, host_uart_flag, output_fn, path_names=None, fw_cmd_flag=False):
    for attempt in range(1, ESPTOOL_ATTEMPTS + 1):
        if host_uart_flag:
            enter_download_mode(port_str, output_fn, fw_cmd_flag and attempt == 1)
        # an ESP32 without firmware keeps restarting, so its USB port comes and goes
        elif not port_present_fn(port_str, PORT_WAIT_SECS):
            output_fn("Serial port {} not present".format(port_str))
        output_filter = EsptoolOutputFilter(output_fn, path_names)
        ret_val = _run_cmd([sys.executable, "-m", "esptool"] + args, output_filter)
        if ret_val == 0:
            output_filter.show_held()
            return True
        if output_filter.write_started or attempt >= ESPTOOL_ATTEMPTS:
            output_filter.show_held()  # (no retry once writing to flash has started)
            output_fn("esptool failed (exit code {})".format(ret_val))
            return False
        output_fn("Attempt {} of {} failed{}; retrying".format(attempt, ESPTOOL_ATTEMPTS, \
                  (": " + output_filter.error_summary()) if not output_filter.connected else ""))
        time.sleep(ESPTOOL_RETRY_DELAY_SECS)
    return False

# returns the installed esptool version string, or None (after showing a message) if a newer one is required
def _check_esptool_version(port_str, output_fn):
    if esptool_needs_install():
        output_fn("esptool version {} or later is required".format(ESPTOOL_MIN_VERSION))
        return None
    esptool_ver = get_esptool_version()
    output_fn("Using esptool version {}, port {}".format(esptool_ver, port_str))
    return esptool_ver

# writes given firmware package to the ESP32 at the given serial port; 'fw_cmd_flag' selects sending the firmware
#  bootloader command (for a node running Widscan58 firmware on an on-board UART); returns True if successful
def flash_package(port_str, package, output_fn, fw_cmd_flag=False):
    esptool_ver = _check_esptool_version(port_str, output_fn)
    if not esptool_ver:
        return False
    with tempfile.TemporaryDirectory(prefix="rh_esp32fw_") as tmp_dir:
        part_files = []
        for idx, (_offset, path, data) in enumerate(package.parts):
            file_str = os.path.join(tmp_dir, "{}_{}".format(idx, os.path.basename(path)))
            with open(file_str, "wb") as file_obj:
                file_obj.write(data)
            part_files.append(file_str)
        host_uart_flag = is_host_uart_port(port_str)
        args = build_esptool_args(port_str, package, part_files, esptool_ver, host_uart_flag)
        path_names = {file_str: os.path.basename(path) for file_str, (_offset, path, _data) in \
                      zip(part_files, package.parts)}
        if not _run_esptool(port_str, args, host_uart_flag, output_fn, path_names, fw_cmd_flag):
            return False
        if host_uart_flag:
            restart_node(port_str, esptool_ver, output_fn)
        return True

# erases all of the flash memory of the ESP32 at the given serial port; 'fw_cmd_flag' as for 'flash_package()';
#  returns True if successful
def erase_flash(port_str, output_fn, fw_cmd_flag=False):
    esptool_ver = _check_esptool_version(port_str, output_fn)
    if not esptool_ver:
        return False
    host_uart_flag = is_host_uart_port(port_str)
    args = build_esptool_erase_args(port_str, esptool_ver, host_uart_flag)
    return _run_esptool(port_str, args, host_uart_flag, output_fn, fw_cmd_flag=fw_cmd_flag)

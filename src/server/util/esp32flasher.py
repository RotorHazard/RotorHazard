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
ESPTOOL_ATTEMPTS = 3  # esptool runs, while it fails before writing to flash
ESPTOOL_RETRY_DELAY_SECS = 1.0
ESPTOOL_WRITE_PREFIXES = ("Writing at", "Wrote ")  # esptool output once writing to flash has started
ESPTOOL_CONNECTED_PREFIXES = ("Connected to", "Chip is", "Detecting chip type")  # (v5, v4) once connected
ESPTOOL_PART_START_PREFIXES = ("Writing '", "Compressed ")  # esptool output at the start of each part
ESPTOOL_PROGRESS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
ESPTOOL_PROGRESS_STEP_PCT = 25.0  # write progress shown about every this many percent
PORT_WAIT_SECS = 5.0  # time to wait for a missing serial port to appear
DOWNLOAD_HEADERS ={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:87.0) Gecko/20100101 Firefox/87.0"}

# processor-type prefixes reported by ESP32 nodes that are flash-updated via esptool
ESP32_PROCTYPE_PREFIXES = ("Widscan58")
# board names reported as processor type by FPVGate C5MK nodes
FPVGATE_BOARD_NAMES = ("c5zero", "xiaoc5", "c5mkaio")
# FPVGate C5MK release package: .zip file with these parts (no manifest), at the offsets given in its INSTALL.md
FPVGATE_PARTS = (("bootloader.bin", 0x2000), ("partitions.bin", 0x8000), \
                 ("ota_data_initial.bin", 0xf000), ("firmware.bin", 0x20000))
FPVGATE_APP_PART_NAME = "firmware.bin"
FPVGATE_SUMS_NAME = "SHA256SUMS"
ESP_IMAGE_MAGIC = 0xE9
ESP_APP_DESC_OFFSET = 32  # (after image header and first segment header)
ESP_APP_DESC_MAGIC = 0xABCD5432
ESP_CHIP_IDS = {23: "ESP32-C5"}  # chip families by image-header chip id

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

# reads given source (URL or local file) to bytes
def load_package_data(src_str):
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
    if len(data) <= 0:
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

# returns esptool arguments for writing the given package to flash (esptool v5 or v4 syntax)
def build_esptool_args(port_str, package, part_files, esptool_ver_str):
    v5_flag = _version_tuple(esptool_ver_str) >= (5,)
    args = ["--chip", package.chip_arg(), "--port", port_str, \
            "--before", "default-reset" if v5_flag else "default_reset", \
            "--after", "hard-reset" if v5_flag else "hard_reset", \
            "write-flash" if v5_flag else "write_flash"]
    for (offset, _path, _data), file_str in zip(package.parts, part_files):
        args += ["0x{:x}".format(offset), file_str]
    return args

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

# writes given firmware package to the ESP32 at the given serial port; returns True if successful
def flash_package(port_str, package, output_fn):
    esptool_ver = get_esptool_version()
    if esptool_needs_install():
        output_fn("esptool version {} or later is required".format(ESPTOOL_MIN_VERSION))
        return False
    output_fn("Using esptool version {}, port {}".format(esptool_ver, port_str))
    with tempfile.TemporaryDirectory(prefix="rh_esp32fw_") as tmp_dir:
        part_files = []
        for idx, (_offset, path, data) in enumerate(package.parts):
            file_str = os.path.join(tmp_dir, "{}_{}".format(idx, os.path.basename(path)))
            with open(file_str, "wb") as file_obj:
                file_obj.write(data)
            part_files.append(file_str)
        args = build_esptool_args(port_str, package, part_files, esptool_ver)
        path_names = {file_str: os.path.basename(path) for file_str, (_offset, path, _data) in \
                      zip(part_files, package.parts)}
        for attempt in range(1, ESPTOOL_ATTEMPTS + 1):
            # an ESP32 without firmware keeps restarting, so its USB port comes and goes
            if not port_present_fn(port_str, PORT_WAIT_SECS):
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

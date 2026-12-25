# Firmware update (flash and erase) of ESP32 nodes via the update-nodes page

import json
import logging
import gevent
import util.esp32flasher as esp32flasher
import util.node_modules as node_modules

logger = logging.getLogger(__name__)

FWUPD_TYPE_ESP32 = 'ESP32'
# firmware packages for ESP32 nodes, by node processor-type prefix
NODE_ESP32_FW_PATHNAMES = {"Widscan58": "firmware/widscan58_esp32c5.zip"}
# time to keep checking for a port that is missing (an ESP32 without firmware keeps restarting, so its USB port comes and goes)
ESP32_PORT_WAIT_SECS = 3.0  # after a failed connection to a port that may be an ESP32

class Esp32Fwupd:
    '''Checks and runs ESP32 node firmware updates; 'emit_fn' sends a SocketIO message, 'translate_fn' is the
       language-translation function, and the 'get_..' and other functions are those of the server'''
    def __init__(self, race_context, emit_fn, translate_fn, wait_log_queue_fn, get_fwupd_selection_fn, \
                 get_fwupd_port_fn, get_current_version_type_fn, get_port_access_denied_msg_fn, \
                 stop_background_threads_fn, configure_fwupd_port_if_none_fn):
        self._racecontext = race_context
        self._emit = emit_fn
        self.__ = translate_fn
        self._wait_log_queue = wait_log_queue_fn
        self._get_fwupd_selection = get_fwupd_selection_fn
        self._get_fwupd_port = get_fwupd_port_fn
        self._get_current_version_type = get_current_version_type_fn
        self._get_port_access_denied_msg = get_port_access_denied_msg_fn
        self._stop_background_threads = stop_background_threads_fn
        self._configure_fwupd_port_if_none = configure_fwupd_port_if_none_fn

    # returns True if an ESP32 module is assumed on the given serial port: an on-board UART (such as /dev/serial0)
    #  on a Raspberry Pi that is not an S32_BPill board (detect pin not pulled low)
    @staticmethod
    def is_assumed_port(port):
        import RHUtils  #pylint: disable=import-outside-toplevel
        return esp32flasher.is_host_uart_port(port) and RHUtils.is_sys_raspberry_pi() and \
               not RHUtils.is_S32_BPill_board()

    # returns True if an ESP32 module (without timer firmware) is found or assumed on the given serial port: an
    #  Espressif native USB port, or an on-board UART (such as /dev/serial0) on a Raspberry Pi that is not an
    #  S32_BPill board or with ESP32 boot-ROM output
    @classmethod
    def is_module_port(cls, port):
        import util.SerialPortInfo as SerialPortInfo  #pylint: disable=import-outside-toplevel
        if cls.is_assumed_port(port):
            return True
        if esp32flasher.is_host_uart_port(port):
            return esp32flasher.has_esp32_rom_output(port)
        return SerialPortInfo.is_espressif_usb_port(port, ESP32_PORT_WAIT_SECS)

    # returns the first of the given serial ports with an ESP32 module (without timer firmware) found or assumed,
    #  and whether it is assumed; (None, False) if none
    @classmethod
    def find_module_port(cls, ports):
        for port in ports:
            if cls.is_module_port(port):
                return port, cls.is_assumed_port(port)
        return None, False

    # returns the pathname of the firmware package for the ESP32 node selected for update (or connected node with
    #  the given processor type if none selected), or None if not an ESP32 node; 'esp32_flag' is True if the connected
    #  node is known to be an ESP32 node (its processor type may then be an unrecognized one)
    @staticmethod
    def default_fw_pathname(fwupd_selection, cur_proctype_str, esp32_flag=False):
        if fwupd_selection:
            if fwupd_selection['type'] == FWUPD_TYPE_ESP32:
                return next(iter(NODE_ESP32_FW_PATHNAMES.values()))
        elif cur_proctype_str or esp32_flag:
            for typ_prefix, path_str in NODE_ESP32_FW_PATHNAMES.items():
                if cur_proctype_str and cur_proctype_str.startswith(typ_prefix):
                    return path_str
            if esp32_flag or esp32flasher.is_esp32_proctype(cur_proctype_str):  # (such as FPVGate node)
                return next(iter(NODE_ESP32_FW_PATHNAMES.values()))
        return None

    # returns the message on putting an ESP32 module without timer firmware on an on-board UART into download mode
    def boot_button_msg(self):
        return self.__("Before clicking 'Update', hold the module's BOOT button while pressing its reset button, then release BOOT.")

    # returns the BOOT-button note for the update-nodes page if the node at the given port is on an on-board UART
    #  with no firmware version known (no firmware to answer the bootloader command), else an empty string
    def _boot_note_str(self, port_str, cur_ver_str):
        if cur_ver_str or not esp32flasher.is_host_uart_port(port_str):
            return ""
        return "<br><br><b>{}</b>: ".format(self.__("Note")) + self.boot_button_msg()

    def _current_proctype(self):
        return self._get_current_version_type(self._racecontext.interface.get_rh_interface())[1]

    # returns True if the node board selected for firmware update is an ESP32 module
    def is_board_selected(self):
        import util.SerialPortInfo as SerialPortInfo  #pylint: disable=import-outside-toplevel
        fwupd_selection = self._get_fwupd_selection()
        if fwupd_selection and fwupd_selection['type'] == FWUPD_TYPE_ESP32:
            return True
        if esp32flasher.is_esp32_proctype(self._current_proctype()):
            return True
        port_str = self._get_fwupd_port()
        return bool(port_str) and SerialPortInfo.is_espressif_usb_port(port_str)

    # returns True if the node selected for firmware update runs firmware that accepts the bootloader text command
    def _is_bootloader_cmd_node(self):
        return esp32flasher.accepts_bootloader_cmd(self._current_proctype())

    # returns True if the given source selects an erase of the flash memory of the ESP32 node selected for update
    def _is_erase_src(self, src_str):
        return self.is_board_selected() and esp32flasher.is_erase_src(src_str)

    # returns True if the given source is handled here: a firmware package, or an erase of an ESP32 node
    def handles_src(self, src_str):
        return esp32flasher.is_fw_package_src(src_str) or self._is_erase_src(src_str)

    # shows info about the given source on the update-nodes page
    def check_src(self, src_str):
        if esp32flasher.is_fw_package_src(src_str):
            self._check_package(src_str)
        else:
            self._check_erase()

    # flashes or erases the ESP32 node as selected by the given source, installing esptool if needed and allowed
    def run_update(self, src_str, install_flag):
        if esp32flasher.is_fw_package_src(src_str):
            self._run_flash(src_str, install_flag)
        else:
            self._run_erase(install_flag)

    def _emit_esptool_needed_info(self, info_str):
        esptool_needed_flag = esp32flasher.esptool_needs_install()
        if esptool_needed_flag:
            info_str += "<br><br>" + self.__("The 'esptool' package is needed and will be installed when 'Update' is clicked (requires internet access)")
        self._emit('upd_set_info_text', info_str)
        self._emit('upd_set_esptool_needed', esptool_needed_flag)
        self._emit('upd_enable_update_button')

    # checks ESP32 firmware package (.zip or manifest .json) and shows info about it on the update-nodes page
    def _check_package(self, file_str):
        __ = self.__
        try:
            package = esp32flasher.load_package(file_str)
        except Exception as ex:
            self._emit('upd_set_info_text', "Error reading firmware package: {}<br><br><br><br>".format(ex))
            logger.debug("Error reading package '{}': {}".format(file_str, ex))
            return
        logger.debug("Node update firmware package: {}, size={}".format(package.summary_str(), package.total_size()))
        info_str = "{}: {}<br>{} = {} bytes<br><br>".format(__("Firmware update package"), package.summary_str(), \
                                                           __("Firmware update size"), package.total_size())
        if package.fallback_src:
            logger.debug("Manifest files not found, using package file: {}".format(package.fallback_src))
            info_str += __("Manifest files not found, using package file: {}").format(package.fallback_src) + "<br><br>"
        port_str = self._get_fwupd_port()
        if not port_str:
            info_str += __("No serial port is selected for the update; use 'Select Port' to select one")
            self._emit('upd_set_info_text', info_str)
            return
        cur_ver_str, cur_typ_str = self._get_current_version_type(self._racecontext.interface.get_rh_interface())
        if cur_ver_str:
            info_str += __("Current firmware version: ") + cur_ver_str + ((" (" + cur_typ_str + ")") if cur_typ_str else "")
        else:
            info_str += __("Current firmware version: ") + __("(unknown)") + self._boot_note_str(port_str, cur_ver_str)
        if cur_typ_str and not self.is_board_selected():
            info_str += "<br><br><b>{}</b>: ".format(__("Warning")) + \
                        __("Firmware package chip type ({}) does not match current processor type ({})").\
                        format(package.chip_family, cur_typ_str)
        elif package.board_name and esp32flasher.fpvgate_board_name(cur_typ_str) and package.board_name != cur_typ_str:
            info_str += "<br><br><b>{}</b>: ".format(__("Warning")) + \
                        __("Firmware package board type ({}) does not match current board type ({})").\
                        format(package.board_name, cur_typ_str)
        self._emit_esptool_needed_info(info_str)

    # shows info about erasing the flash memory of the ESP32 node on the update-nodes page
    def _check_erase(self):
        __ = self.__
        port_str = self._get_fwupd_port()
        if not port_str:
            self._emit('upd_set_info_text', __("No serial port is selected for the update; use 'Select Port' to select one"))
            return
        info_str = "<b>{}</b>: ".format(__("Warning")) + \
                   __("Clicking 'Update' will erase all of the flash memory (firmware and settings) of the ESP32 module on port {}").\
                   format(port_str)
        cur_ver_str = self._get_current_version_type(self._racecontext.interface.get_rh_interface())[0]
        info_str += self._boot_note_str(port_str, cur_ver_str)
        self._emit_esptool_needed_info(info_str)

    # flashes ESP32 firmware package (.zip or manifest .json) to node via esptool; for Widscan58 firmware on a node
    #  not already running Widscan58 firmware, the values in the settings-defaults file at the location of the
    #  package (if found) are then applied to the node
    def _run_flash(self, src_str, install_flag):
        def prepare_fn(log_fn):
            package = esp32flasher.load_package(src_str)
            if package.fallback_src:
                log_fn("Manifest files not found, using package file: " + package.fallback_src)
            log_fn("Firmware package: " + package.summary_str())
            fw_defaults = None
            if esp32flasher.is_widscan58_package(package):
                if esp32flasher.is_widscan58_proctype(self._current_proctype()):
                    logger.debug("Node is running Widscan58 firmware; settings-defaults file not used")
                else:
                    fw_defaults = self._load_fw_defaults(package.fallback_src or src_str, log_fn)
            return package, fw_defaults
        def action_fn(port_str, prepared, log_fn):
            package, fw_defaults = prepared
            if not esp32flasher.flash_package(port_str, package, log_fn, self._is_bootloader_cmd_node()):
                return False
            if fw_defaults is not None:
                self._apply_fw_defaults(port_str, fw_defaults, log_fn)
            return True
        self._run_esptool_action( \
            lambda port_str: self.__("Performing ESP32 node update, port='{}', file: {}").format(port_str, src_str), \
            "No serial port available for node update", "Node update", self.__("Node update"), install_flag, \
            prepare_fn, action_fn, True)

    # returns the settings values read from the Widscan58 settings-defaults file at the location of the given
    #  package source, or None if not found or not readable (with a warning logged)
    @staticmethod
    def _load_fw_defaults(package_src, log_fn):
        defaults_src = esp32flasher.fw_defaults_src(package_src)
        try:
            values = esp32flasher.load_fw_defaults(defaults_src)
        except esp32flasher.FwFileNotFoundError:
            logger.debug("Node settings-defaults file not found: {}".format(defaults_src))
            return None
        except Exception as ex:
            logger.warning("Unable to read node settings-defaults file '{}': {}".format(defaults_src, ex))
            return None
        log_fn("Node settings defaults read from: " + defaults_src)
        return values

    # applies the given settings values to the Widscan58 node at the given port and saves them on the node
    @staticmethod
    def _apply_fw_defaults(port_str, values, log_fn):
        applied = {key: values[key] for key in node_modules.Widscan58Module.SETTINGS_KEYS if key in values}
        if esp32flasher.apply_fw_settings(port_str, lambda config: \
                node_modules.Widscan58Module.config_settings_commands(config, values), log_fn):
            log_fn("Node settings applied and saved: " + json.dumps(applied))
        else:
            logger.warning("Node settings defaults not applied to node on port '{}'".format(port_str))

    # erases the flash memory of the ESP32 node via esptool
    def _run_erase(self, install_flag):
        self._run_esptool_action( \
            lambda port_str: self.__("Performing ESP32 node flash erase, port='{}'").format(port_str), \
            "No serial port available for node flash erase", "Node flash erase", self.__("Node flash erase"), \
            install_flag, None, lambda port_str, _prepared, log_fn: \
                esp32flasher.erase_flash(port_str, log_fn, self._is_bootloader_cmd_node()), False)

    # runs an esptool action on the node at the port selected for update, with messages to the update-messages window:
    #  'prepare_fn' (if given) is run first and its result passed to 'action_fn', which returns True if successful
    def _run_esptool_action(self, init_msg_fn, no_port_msg, result_name, result_name_tr, install_flag, prepare_fn, \
                            action_fn, configure_port_flag):
        __ = self.__
        port_str = self._get_fwupd_port()
        msg_str = init_msg_fn(port_str)
        logger.info(msg_str)
        self._emit('upd_messages_init', (msg_str + "\n"))
        esp_logger = logging.getLogger("esp32flasher")
        def log_fn(msg_str):  # send message to update-messages window and log file
            self._emit('upd_messages_append', msg_str)
            gevent.idle()  # do thread yield to allow display updates
            esp_logger.info(msg_str)
            gevent.idle()  # do thread yield to allow display updates
            self._wait_log_queue()
        success_flag = False
        restart_flag = False
        try:
            if not port_str:
                raise RuntimeError(no_port_msg)
            prepared = prepare_fn(log_fn) if prepare_fn else None
            if esp32flasher.esptool_needs_install():
                if not install_flag:
                    raise RuntimeError("The 'esptool' package is not installed")
                if not esp32flasher.install_esptool(log_fn):
                    raise RuntimeError("Unable to install the 'esptool' package")
            denied_msg = self._get_port_access_denied_msg(port_str)
            if denied_msg:
                raise RuntimeError(denied_msg)
            self._stop_background_threads()
            gevent.sleep(0.1)
            if configure_port_flag:
                self._configure_fwupd_port_if_none(port_str)
            self._racecontext.interface.close_fwupd_serial_port()
            restart_flag = True
            success_flag = action_fn(port_str, prepared, log_fn)
        except RuntimeError as ex:
            log_fn("Error: " + str(ex))
        except Exception as ex:
            logger.exception("Error running '{}'".format(result_name))
            log_fn("Error: " + str(ex))
        logger.info(result_name + " " + ("succeeded" if success_flag else "failed"))
        self._emit('upd_messages_append', ("\n" + result_name_tr + " " + (__("succeeded") if success_flag else __("failed"))))
        gevent.sleep(0.2)
        if restart_flag:
            self._racecontext.serverstate.set_restart_required(1.0)
        self._emit('upd_messages_finish', {'restart': restart_flag})  # show 'Close and Restart' or 'Close' button

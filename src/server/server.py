'''RotorHazard server script'''
RELEASE_VERSION = "4.6.0-dev.4" # Public release version code
SERVER_API = 50 # Server API version
NODE_API_SUPPORTED = 18 # Minimum supported node version
NODE_API_BEST = 36 # Most recent node API
JSON_API = 3 # JSON API version
MIN_PYTHON_MAJOR_VERSION = 3 # minimum python version (3.10)
MIN_PYTHON_MINOR_VERSION = 10

# command-line arguments:
CMDARG_VERSION_LONG_STR = '--version'    # show program version and exit
CMDARG_VERSION_SHORT_STR = '-v'          # show program version and exit
CMDARG_ZIP_LOGS_STR = '--ziplogs'        # create logs .zip file
CMDARG_JUMP_TO_BL_STR = '--jumptobl'     # send jump-to-bootloader command to node
CMDARG_FLASH_BPILL_STR = '--flashbpill'  # flash firmware onto S32_BPill processor
CMDARG_VIEW_DB_STR = '--viewdb'          # load and view given database file
CMDARG_LAUNCH_B_STR = '--launchb'        # launch browser on local computer
CMDARG_DATA_DIR = '--data'               # use given dir as data location
CMDARG_MIN_MOCKS = '--mock-nodes'        # add at least this many mock nodes

# This must be the first import for the time being. It is
# necessary to set up logging *before* anything else
# because there is a lot of code run through imports, and
# we would miss messages otherwise.
import logging
import log
from datetime import datetime
from time import monotonic
import RHTimeFns

log.early_stage_setup()
logger = logging.getLogger(__name__)

EPOCH_START = RHTimeFns.getEpochStartTime()

_prog_start_epoch1 = (RHTimeFns.getUtcDateTimeNow() - EPOCH_START).total_seconds()

# program start time (in time.monotonic seconds)
_program_start_mtonic = monotonic()

# do average of before and after to exact timing match between _program_start_epoch_time and _program_start_mtonic
_prog_start_epoch2 = (RHTimeFns.getUtcDateTimeNow() - EPOCH_START).total_seconds()

# program-start time, in milliseconds since 1970-01-01
_program_start_epoch_time = int((_prog_start_epoch1 + _prog_start_epoch2) * 500.0 + 0.5)   # *1000/2.0

logger.info('RotorHazard v{0}'.format(RELEASE_VERSION))

# Normal importing resumes here
import RHUtils  # need to import this early to get RH_GPIO initialized before gevent, etc
from RHUtils import catchLogExceptionsWrapper

import gevent.monkey
gevent.monkey.patch_all()

import io
import os
import sys
import base64
import importlib
# import copy
import functools
import signal
import werkzeug
import urllib3

from flask import Flask, send_from_directory, request, make_response, Response, templating, redirect, abort, copy_current_request_context
from flask.blueprints import Blueprint
from flask_socketio import SocketIO, emit, join_room

PROGRAM_DIR = os.path.dirname(os.path.realpath(__file__))

# determine data location
DATA_DIR = None
CONFIG_FILE_NAME = 'config.json'
CFG_BKP_DIR_NAME = 'cfg_bkp'
implicit_program_dir_flag = False

# 1: --data command-line arg
if __name__ == '__main__' and len(sys.argv) > 1 and CMDARG_DATA_DIR in sys.argv:
    data_dir_arg_idx = sys.argv.index(CMDARG_DATA_DIR) + 1
    if data_dir_arg_idx < len(sys.argv):
        data_path = os.path.expanduser(sys.argv[data_dir_arg_idx])  # expand '~' to user-home directory
        if os.path.exists(data_path):
            DATA_DIR = data_path
        else:
            print("Unable to find given data location: {0}".format(sys.argv[data_dir_arg_idx]))
            sys.exit(1)
    else:
        print("Usage: python server.py --data {0}".format(CMDARG_DATA_DIR))
        sys.exit(1)

# 2: RH_DATA_DIR environment variable
if not DATA_DIR:
    data_path = os.environ.get('RH_DATA_DIR')
    if data_path:
        data_path = os.path.expanduser(data_path)
        if os.path.exists(data_path):
            DATA_DIR = data_path
        else:
            print("Unable to find data location given by RH_DATA_DIR: {0}".format(data_path))
            sys.exit(1)

# 3: datapath.ini
if not DATA_DIR:
    try:
        datapath_ini_path_str = os.path.join(PROGRAM_DIR, 'datapath.ini')
        with open(datapath_ini_path_str, 'r') as f:
            data_path = os.path.expanduser(f.readline().strip())  # expand '~' to user-home directory
            if len(data_path) > 0:
                if os.path.exists(data_path):
                    DATA_DIR = data_path
                else:
                    print('"{}" file points to an invalid system location: "{}"'.\
                          format(datapath_ini_path_str, data_path))
                    sys.exit(1)
    except IOError:
        # missing file is valid
        pass
    except Exception as ex:
        print('Error processing "{}" file: {}'.format(datapath_ini_path_str, ex))
        sys.exit(1)

# 4: ~/rh-data, if exists
if not DATA_DIR:
    data_path = os.path.expanduser("~/rh-data")
    if os.path.isdir(data_path):
        DATA_DIR = data_path

# 5: Implicit run from PROGRAM_DIR
# If "config.json" exists in PROGRAM_DIR, use PROGRAM_DIR as data dir and prompt user with a choice:
if not DATA_DIR:
    if os.path.exists(os.path.join(PROGRAM_DIR, CONFIG_FILE_NAME)):
        DATA_DIR = PROGRAM_DIR
        implicit_program_dir_flag = True

# 6: If CWD contains config use CWD
if not DATA_DIR:
    if os.path.exists(os.path.join(os.getcwd(), CONFIG_FILE_NAME)):
        DATA_DIR = os.getcwd()

# 7: ~/rh-data, creating as needed
if not DATA_DIR:
    try:
        os.makedirs(os.path.expanduser("~/rh-data"), exist_ok=True)
    except OSError:
        print("Unable to access or create ~/rh-data and no alternate path specified")
        sys.exit(1)
    DATA_DIR = os.path.expanduser("~/rh-data")

os.chdir(DATA_DIR)
sys.path.insert(0, DATA_DIR)

DB_FILE_NAME = 'database.db'
DB_BKP_DIR_NAME = 'db_bkp'
_DB_URI = 'sqlite:///' + os.path.join(DATA_DIR, DB_FILE_NAME)

sys.path.append(PROGRAM_DIR + '/util')
sys.path.append(PROGRAM_DIR + '/../interface')

APP = Flask(__name__, template_folder=PROGRAM_DIR+'/templates', static_folder=PROGRAM_DIR+'/static', static_url_path='/static')
APP.app_context().push()

import FlaskAppObj
FlaskAppObj.set_flask_app(APP)

import Database
Database.initialize(_DB_URI)

import socket
import random
import json
import html
from pathlib import Path

RHUtils.checkPythonVersion(MIN_PYTHON_MAJOR_VERSION, MIN_PYTHON_MINOR_VERSION)

import Results
import Language
import json_endpoints
import EventActions
import RaceContext
import RHData
import RHUI
import AdminAuth
import calibration
import heat_automation
import scanner
import RHAPI
import frequencies
from ClusterNodeSet import SecondaryNode, ClusterNodeSet, restore_secondary_passwords, mask_secondary_passwords
import PageCache
from util.ButtonInputHandler import ButtonInputHandler
import util.stm32loader as stm32loader
import util.esp32flasher as esp32flasher
from util.esp32_fwupd import Esp32Fwupd, FWUPD_TYPE_ESP32, ESP32_PORT_WAIT_SECS
import util.node_modules as node_modules
import util.SerialPortInfo as SerialPortInfo
import util.system_power as system_power
from interface_mapper import InterfaceMapper, InterfaceType

# Events manager
from eventmanager import Evt, EventManager

# Filter manager
from filtermanager import FilterManager

# Plugin manager
import requests
from util.plugin_installation import PluginInstallationManager

# LED imports
from led_event_manager import LEDEventManager, NoLEDManager, ClusterLEDManager, LEDEvent, Color, ColorVal, ColorPattern


from Plugins import search_modules  #pylint: disable=import-error
from Sensors import Sensors  #pylint: disable=import-error
import RHRace
from RHRace import WinCondition, RaceStatus
from data_export import DataExportManager
from data_import import DataImportManager
from VRxControl import VRxControlManager
from HeatGenerator import HeatGeneratorManager

# Create shared context
RaceContext = RaceContext.RaceContext(CONFIG_FILE_NAME, CFG_BKP_DIR_NAME)
RHAPI = RHAPI.RHAPI(RaceContext)

RaceContext.serverstate.server_instance_token = random.random()
RaceContext.serverstate.program_start_epoch_time = _program_start_epoch_time
RaceContext.serverstate.program_start_mtonic = _program_start_mtonic
RaceContext.serverstate.mtonic_to_epoch_millis_offset = RaceContext.serverstate.program_start_epoch_time - \
                                                        1000.0*RaceContext.serverstate.program_start_mtonic
RaceContext.serverstate.data_dir = DATA_DIR
RaceContext.serverstate.program_dir = PROGRAM_DIR
RaceContext.serverstate.implicit_program_dir_flag = implicit_program_dir_flag
RaceContext.serverstate.do_rhdata_migrate_flag = False
RaceContext.serverstate.rhapi_version = ".".join(map(str, (RHAPI.API_VERSION_MAJOR, RHAPI.API_VERSION_MINOR)))

RaceContext.interface = InterfaceMapper(RaceContext)
Events = EventManager(RaceContext)
RaceContext.events = Events
Filters = FilterManager(RHAPI)
RaceContext.filters = Filters
EventActionsObj = None
LedStripObj = None
Server_ipaddress_str = None
ShutdownButtonInputHandler = None
WinExitHandlerObj = None
Server_secondary_mode = None
HardwareHelpers = {}

SERVER_PROCESS_RESTART_FLAG = False
HEARTBEAT_THREAD = None
BACKGROUND_THREADS_ENABLED = True
HEARTBEAT_DATA_RATE_FACTOR = 5

# cached copy of GENERAL/ADMIN_SOCKET_AUTH; kept in sync by 'on_set_config'
AdminAuth.set_admin_socket_auth_enabled(RaceContext.serverconfig.get_item('GENERAL', 'ADMIN_SOCKET_AUTH'))

SPEAK_QUEUE_PAUSE_TIMEOUT_SECS = 5  # auto-resume if no priority callout arrives while paused
AUDIO_HANDOFF_GRACE_SECS = 2  # wait before promoting another tab, so a refreshing owner tab can reclaim
# per-machine audio tabs: client address -> socket ids of claiming tabs (most recent claim last),
#  the socket id told it is the owner, and addresses waiting out the hand-off grace period
AudioClaimants = {}
AudioOwners = {}
AudioHandoffPending = set()

ERROR_REPORT_INTERVAL_SECS = 600  # delay between comm-error reports to log

NODE_FW_PATHNAME = "firmware/RH_S32_BPill_node.bin"
FWUPD_TYPE_S32BPILL = 'S32_BPill'
# node board selected for firmware update (dict with 'port', 'type', 'version', 'proctype', 'added'), if any
FwupdSelection = None
FWUPD_PORT_WAIT_SECS = 2.0  # for the port selected for node firmware update
SENSOR_DISCOVER_DELAY_SECS = 0.5  # delay before looking for sensors at startup

# returns the node board selected for firmware update if its port is the current update port, else None
def getFwupdSelection():
    if FwupdSelection and RaceContext.interface.get_fwupd_serial_name() == FwupdSelection['port']:
        return FwupdSelection
    return None

# sets the node board selected for firmware update; 'addedFlag' is True if selected because the node was added
def setFwupdSelection(portStr, typeStr, versionStr=None, proctypeStr=None, addedFlag=False):
    global FwupdSelection
    FwupdSelection = {'port': portStr, 'type': typeStr, 'version': versionStr, 'proctype': proctypeStr, 'added': addedFlag}

# clears the node board selected for firmware update
def clearFwupdSelection():
    global FwupdSelection
    FwupdSelection = None

# returns the serial port for node firmware update, or None if none is set or the port is not present
def getFwupdPortStr():
    portStr = RaceContext.interface.get_fwupd_serial_name()
    if portStr and not SerialPortInfo.port_present(portStr, FWUPD_PORT_WAIT_SECS):
        return None
    return portStr

# check if 'log' directory owned by 'root' and change owner to 'pi' user if so
if RHUtils.checkSetFileOwnerPi(log.LOG_DIR_NAME):
    logger.info("Changed '{0}' dir owner from 'root' to 'pi'".format(log.LOG_DIR_NAME))

if __name__ == '__main__' and len(sys.argv) > 1:
    if CMDARG_VERSION_LONG_STR in sys.argv or CMDARG_VERSION_SHORT_STR in sys.argv:
        sys.exit(0)
    if CMDARG_ZIP_LOGS_STR in sys.argv:
        log.create_log_files_zip(logger, RaceContext.serverconfig.config_file_name, DB_FILE_NAME, PROGRAM_DIR)
        sys.exit(0)
    if CMDARG_MIN_MOCKS in sys.argv:
        minMocksArgIdx = sys.argv.index(CMDARG_MIN_MOCKS) + 1
        if minMocksArgIdx < len(sys.argv):
            try:
                minMocks = int(sys.argv[minMocksArgIdx])
            except ValueError:
                print("Invalid value for {} argument: {}".format(CMDARG_MIN_MOCKS, sys.argv[minMocksArgIdx]))
                sys.exit(1)
        else:
            print("Usage: python server.py {} N".format(CMDARG_MIN_MOCKS))
            sys.exit(1)
    if CMDARG_VIEW_DB_STR in sys.argv:
        viewdbArgIdx = sys.argv.index(CMDARG_VIEW_DB_STR) + 1
        if viewdbArgIdx < len(sys.argv):
            if not os.path.exists(sys.argv[viewdbArgIdx]):
                print("Unable to find given DB file: {0}".format(sys.argv[viewdbArgIdx]))
                sys.exit(1)
        else:
            print("Usage: python server.py {0} dbFileName.db [pagename] [browsercmd]".format(CMDARG_VIEW_DB_STR))
            sys.exit(1)
    elif CMDARG_JUMP_TO_BL_STR not in sys.argv:  # handle jump-to-bootloader argument later
        if CMDARG_FLASH_BPILL_STR in sys.argv:
            flashPillArgIdx = sys.argv.index(CMDARG_FLASH_BPILL_STR) + 1
            ports = RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS')
            flashPillPortStr = ports[0] if ports and len(ports) > 0 else None
            flashPillSrcStr = sys.argv[flashPillArgIdx] if flashPillArgIdx < len(sys.argv) else None
            if flashPillSrcStr and flashPillSrcStr.startswith("--"):  # use next arg as src file (optional)
                flashPillSrcStr = None                       #  unless arg is switch param
            flashPillSuccessFlag = stm32loader.flash_file_to_stm32(flashPillPortStr, flashPillSrcStr)
            sys.exit(0 if flashPillSuccessFlag else 1)
        elif CMDARG_LAUNCH_B_STR not in sys.argv and CMDARG_DATA_DIR not in sys.argv and CMDARG_MIN_MOCKS not in sys.argv:
            print("Unrecognized command-line argument(s): {0}".format(sys.argv[1:]))
            sys.exit(1)

# start SocketIO service
CORS_ALLOWED_HOSTS_VAL = RaceContext.serverconfig.get_item('GENERAL', 'CORS_ALLOWED_HOSTS')
# need to pass an empty 'CORS_ALLOWED_HOSTS' value as None for "same-origin only" (empty = disable check)
SOCKET_IO = SocketIO(APP, async_mode='gevent', cors_allowed_origins=(CORS_ALLOWED_HOSTS_VAL if CORS_ALLOWED_HOSTS_VAL else None), max_http_buffer_size=5e7)

# this is the moment where we can forward log-messages to the frontend, and
# thus set up logging for good.
Current_log_path_name = log.later_stage_setup(RaceContext.serverconfig.get_section('LOGGING'), SOCKET_IO)

# Callback function invoked when an error-level message is logged
def log_error_callback_fn(*args):
    if not RaceContext.rhui.is_ui_message_set("errors-logged"):
        # in server-debug mode the notice can be cleared
        clear_btn = ' <button class="clear-errors-logged">{}</button>'.format(__('Clear')) \
                        if RaceContext.serverconfig.get_item('GENERAL', 'DEBUG') else ''
        RaceContext.rhui.set_ui_message("errors-logged",\
                   f'{__("Error messages have been logged.")} (<a href=\"/hardwarelog?log_level=ERROR\">{__("View error log")}</a>)' + clear_btn,\
                   header="Notice", subclass="errors-logged")
        if AdminAuth.Auth_succeeded_flag:
            SOCKET_IO.emit('update_server_messages', RaceContext.rhui.get_ui_server_messages_str())
    if check_log_error_alert():  # show alert popup if not previously shown
        log.set_log_level_callback(logging.NOTSET)  # if popup shown then clear callback function

log.set_log_level_callback(logging.ERROR, log_error_callback_fn)

RaceContext.sensors = Sensors()
RaceContext.cluster = None
RaceContext.rhdata = RHData.RHData(Events, RaceContext, SERVER_API, DB_FILE_NAME, DB_BKP_DIR_NAME) # Primary race data storage
RaceContext.pagecache = PageCache.PageCache(RaceContext, Events) # For storing page cache
RaceContext.language = Language.Language(RaceContext) # initialize language
__ = RaceContext.language.__ # Shortcut to translation function
Database.__ = __ # Pass language to Database module
Database.racecontext = RaceContext # Pass racecontext to Database module

RaceContext.race = RHRace.RHRace(RaceContext) # Current race variables
RaceContext.rhui = RHUI.RHUI(APP, SOCKET_IO, RaceContext, Events) # User Interface Manager
RaceContext.rhui.__ = RaceContext.language.__ # Pass translation shortcut
RaceContext.calibration = calibration.Calibration(RaceContext)
RaceContext.heatautomator = heat_automation.HeatAutomator(RaceContext)
RaceContext.band_scanner = scanner.BandScanner(RaceContext, SOCKET_IO)

# Wrapper to be used as a decorator on callback functions that do database calls,
#  so their exception details are sent to the log file (instead of 'stderr')
#  and the database session is cleaned up on exit (prevents DB-file handles left open).
def catchLogExcWithDBWrapper(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            with RaceContext.rhdata.get_db_session_handle():  # make sure DB session/connection is cleaned up
                return func(*args, **kwargs)
        except:
            logger.exception("Exception via catchLogExcWithDBWrapper")
    return wrapper

# Return 'DEF_NODE_FWUPDATE_URL' config value; if not set in 'config.json'
#  then return default value based on BASEDIR and server RELEASE_VERSION
def getDefNodeFwUpdateUrl():
    try:
        if RaceContext.serverconfig.get_item('GENERAL', 'DEF_NODE_FWUPDATE_URL'):
            return RaceContext.serverconfig.get_item('GENERAL', 'DEF_NODE_FWUPDATE_URL')
        fwupdSelection = getFwupdSelection()
        # use firmware package for ESP32 node if one is connected or an ESP32 module was selected for update
        try:
            curNode = RaceContext.interface.nodes[0] if (not fwupdSelection) and len(RaceContext.interface.nodes) else None
            esp32PathStr = Esp32Fwupd.default_fw_pathname(fwupdSelection, \
                                                          curNode.firmware_proctype_str if curNode else None, \
                                                          bool(curNode) and isEsp32FwNode(curNode))
            if esp32PathStr:
                if RELEASE_VERSION.lower().find("dev") > 0:  # if "dev" server version then
                    # use current "dev" firmware at URL (same location as S32_BPill firmware)
                    return stm32loader.DEF_BINSRC_STR.rsplit('/', 1)[0] + '/' + os.path.basename(esp32PathStr)
                return os.path.abspath(os.path.join(PROGRAM_DIR, os.pardir, os.pardir, esp32PathStr))
        except Exception as ex:
            logger.debug("Error checking node type for ESP32 firmware: " + str(ex))
        if RELEASE_VERSION.lower().find("dev") > 0:  # if "dev" server version then
            retStr = stm32loader.DEF_BINSRC_STR      # use current "dev" firmware at URL
        else:
            # return path that is up two levels from BASEDIR, and then NODE_FW_PATHNAME
            retStr = os.path.abspath(os.path.join(os.path.join(os.path.join(PROGRAM_DIR, os.pardir), \
                                                               os.pardir), NODE_FW_PATHNAME))
        # check if file with better-matching processor type (i.e., STM32F4) is available
        try:
            if fwupdSelection:
                curTypStr = fwupdSelection['proctype']
            else:
                curTypStr = RaceContext.interface.nodes[0].firmware_proctype_str if len(RaceContext.interface.nodes) else None
            if curTypStr:
                fwTypStr = getFwfileProctypeStr(retStr)
                if fwTypStr and curTypStr != fwTypStr:
                    altFwFNameStr = RHUtils.appendToBaseFilename(retStr, ('_'+curTypStr))
                    altFwTypeStr = getFwfileProctypeStr(altFwFNameStr)
                    if curTypStr == altFwTypeStr:
                        logger.debug("Using better-matching node-firmware file: " + altFwFNameStr)
                        return altFwFNameStr
        except Exception as ex:
            logger.debug("Error checking fw type vs current type: " + str(ex))
        return retStr
    except:
        logger.exception("Error determining value for 'DEF_NODE_FWUPDATE_URL'")
    return "/home/pi/RotorHazard/" + NODE_FW_PATHNAME

# Returns the processor-type string from the given firmware file, or None if not found
def getFwfileProctypeStr(fileStr):
    rhIntfAccessObj = RaceContext.interface.get_rh_interface()
    if not rhIntfAccessObj:
        import MockInterface  #pylint: disable=import-error
        rhIntfAccessObj = MockInterface  # fall back to MockInterface so firmware-file parse will still work
    try:
        dataStr = stm32loader.load_source_file(fileStr, False)
        if dataStr:
            return RHUtils.findPrefixedSubstring(dataStr, rhIntfAccessObj.FW_PROCTYPE_PREFIXSTR, \
                                                 rhIntfAccessObj.FW_TEXT_BLOCK_SIZE)
    except Exception as ex:
        logger.debug("Error processing file '{}' in 'getFwfileProctypeStr()': {}".format(fileStr, ex))
    return None

# Shows an alert popup if error messages have been logged and popup was not previously shown
def check_log_error_alert():
    if AdminAuth.Auth_succeeded_flag and log.get_log_error_alert_flag():
        gevent.spawn_later(1.0, RaceContext.rhui.emit_priority_message,\
                f'{__("An error has occurred.")}<br /><a href="/hardwarelog?log_level=ERROR">{__("View error log")}</a>',\
                True, False, True)  # admin_only=True
        return True
    return False

#
# Authentication
#
# check_auth() and the SocketIO auth guard live in AdminAuth.py so RHUI.py
# can reuse them for plugin-registered handlers (RHAPI.socket_listen)
# without a circular import back to this module.

def check_default_admin_creds_warning():
    '''Sets/clears the admin-page warning for unchanged default admin credentials.'''
    username = RaceContext.serverconfig.get_item('SECRETS', 'ADMIN_USERNAME')
    password = RaceContext.serverconfig.get_item('SECRETS', 'ADMIN_PASSWORD')
    if username == 'admin' and password == 'rotorhazard':
        RaceContext.rhui.set_ui_message('default-admin-creds',
            __('Admin username/password are still set to their default values; change them below'),
            header='Warning', subclass='default-admin-creds')
    else:
        RaceContext.rhui.clear_ui_message('default-admin-creds')
    SOCKET_IO.emit('update_server_messages', RaceContext.rhui.get_ui_server_messages_str())

def apply_default_admin_creds_if_blank():
    '''If admin credentials are blank, set them to the default values.
    Called when Server Debug Mode is being turned off, since blank
    credentials are only a valid "no auth" setting while debug mode is
    on. Without this, disabling debug mode with blank credentials would
    lock out all admin access with no way back in through the web UI.
    '''
    if not RaceContext.serverconfig.get_item('SECRETS', 'ADMIN_USERNAME') and \
            not RaceContext.serverconfig.get_item('SECRETS', 'ADMIN_PASSWORD'):
        RaceContext.serverconfig.set_item('SECRETS', 'ADMIN_USERNAME', 'admin')
        RaceContext.serverconfig.set_item('SECRETS', 'ADMIN_PASSWORD', 'rotorhazard')
        RaceContext.rhui.emit_priority_message(
            __('Blank admin credentials are only allowed in Server Debug Mode; '
               'username/password have been set to their default values'),
            False, nobroadcast=True)
        # replies to the admin that triggered this, not a broadcast; do not change
        #  to 'SOCKET_IO.emit()', which would send the credentials to every client
        emit('admin_creds_defaulted', {
            'username': 'admin',
            'password': 'rotorhazard',
            })

def authenticate():
    '''Sends a 401 response that enables basic auth.'''
    return Response(
        'Could not verify your access level for that URL.\n'
        'You have to login with proper credentials', 401,
        {'WWW-Authenticate': 'Basic realm="Login Required"'})

def requires_auth(f):
    @functools.wraps(f)
    def decorated_auth(*args, **kwargs):
        if not AdminAuth.check_auth(RaceContext, request.authorization):
            return authenticate()
        return f(*args, **kwargs)
    return decorated_auth

requires_socketio_auth = AdminAuth.make_socketio_auth_guard(RaceContext)
# stricter guard for handlers that disclose a stored credential; not bypassable
#  via the 'Admin Socket Auth' setting
requires_socketio_credential_auth = AdminAuth.make_socketio_credential_guard(RaceContext)

# Flask template render with exception catch, so exception
# details are sent to the log file (instead of 'stderr').
def render_template(template_name_or_list, **context):
    try:
        check_log_error_alert()
        context.update({
            'serverInfo': RaceContext.serverstate.template_info_dict,
            'getOption': RaceContext.rhdata.get_option,
            'get_optionInt': RaceContext.rhdata.get_optionInt,
            'get_optionNumeric': RaceContext.rhdata.get_optionNumeric,
            'getConfig': RaceContext.serverconfig.get_item,
            '__': __,
            'Debug': RaceContext.serverconfig.get_item('GENERAL', 'DEBUG'),
            'restart_flag': RaceContext.serverstate.restart_required
        })
        response = make_response(templating.render_template(template_name_or_list, **context))
        response.cache_control.no_store = True
        return response
    except Exception:
        logger.exception("Exception in render_template")
    return "Error rendering template"

# Handler for closing and deallocating database resources
@APP.teardown_appcontext
def shutdown_session(exception=None):
    if Database.DB_session:
        Database.DB_session.remove()

@APP.after_request
def add_security_headers(response):
    '''Adds response headers that harden the pages without changing how they are used.'''
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    return response

#
# Routes
#

@APP.route('/')
def render_index():
    '''Route to home page.'''
    if RaceContext.serverconfig.config_file_status == 0:
        return redirect("/first-run", code=302)

    return render_template('home.html')

@APP.route('/first-run')
def render_welcome():
    '''Route to first-run (admin) setup.'''
    if not AdminAuth.is_first_run_browser() and not AdminAuth.check_auth(RaceContext, request.authorization):
        return authenticate()
    if RaceContext.serverconfig.config_file_status == 0:
        AdminAuth.set_first_run_browser()
        RaceContext.serverconfig.config_file_status = 1
    return render_template('first-run.html')

@APP.route('/event')
def render_event():
    '''Route to heat summary page.'''
    return render_template('event.html', num_nodes=RaceContext.race.num_nodes)

@APP.route('/results')
def render_results():
    '''Route to round summary page.'''
    return render_template('results.html')

@APP.route('/run')
@requires_auth
def render_run():
    '''Route to race management page.'''
    profile_freqs = json.loads(RaceContext.race.profile.frequencies)

    nodes = []
    for idx, node in enumerate(RaceContext.interface.nodes):
        if profile_freqs["f"][idx]:
            nodes.append({
                'freq': profile_freqs["f"][idx],
                'index': idx
            })

    return render_template('run.html',
        led_enabled=(RaceContext.led_manager.isEnabled() or (RaceContext.cluster and RaceContext.cluster.hasRecEventsSecondaries())),
        vrx_enabled=RaceContext.vrx_manager.isEnabled() if RaceContext.vrx_manager else False,
        num_nodes=RaceContext.race.num_nodes,
        nodes=nodes,
        cluster_has_secondaries=(RaceContext.cluster and RaceContext.cluster.hasSecondaries()))

@APP.route('/current')
def render_current():
    '''Route to race management page.'''
    frequencies = [node.frequency for node in RaceContext.interface.nodes]
    nodes = []
    for idx, freq in enumerate(frequencies):
        if freq:
            nodes.append({
                'freq': freq,
                'index': idx
            })

    return render_template('current.html',
        num_nodes=RaceContext.race.num_nodes,
        nodes=nodes,
        cluster_has_secondaries=(RaceContext.cluster and RaceContext.cluster.hasSecondaries()))

@APP.route('/marshal')
@requires_auth
def render_marshal():
    '''Route to race management page.'''
    return render_template('marshal.html',
        num_nodes=RaceContext.race.num_nodes)

@APP.context_processor
def inject_plugin_assets():
    '''Scripts and stylesheets plugins registered for the requested page, named by the first part of its path.'''
    from flask import has_request_context
    if not has_request_context() or not RaceContext.rhui:
        return {'pluginScripts': [], 'pluginStylesheets': []}
    page = request.path.strip('/').split('/')[0] or 'home'
    return {'pluginScripts': RaceContext.rhui.get_page_assets(page, 'script'),
            'pluginStylesheets': RaceContext.rhui.get_page_assets(page, 'stylesheet')}

@APP.context_processor
def inject_frequency_table():
    '''Band/channel frequency table for the page layouts, which hand it to rotorhazard.js.'''
    # a list of pairs, since 'tojson' sorts object keys and the order decides shared frequencies
    return {'freq_table': list(frequencies.BAND_CHANNEL_FREQUENCIES.items())}

@APP.route('/format')
@requires_auth
def render_format():
    '''Route to settings page.'''
    return render_template('format.html',
        num_nodes=RaceContext.race.num_nodes,
        has_deleted_races=RaceContext.rhdata.has_deletedRaces())

@APP.route('/settings')
@requires_auth
def render_settings():
    '''Route to settings page.'''
    return render_template('settings.html',
                           led_enabled=(RaceContext.led_manager.isEnabled() or (RaceContext.cluster and RaceContext.cluster.hasRecEventsSecondaries())),
                           led_events_enabled=RaceContext.led_manager.isEnabled(),
                           vrx_enabled=RaceContext.vrx_manager.isEnabled() if RaceContext.vrx_manager else False,
                           num_nodes=RaceContext.race.num_nodes,
                           server_messages=RaceContext.rhui.get_ui_server_messages_str(),
                           cluster_has_secondaries=(RaceContext.cluster and RaceContext.cluster.hasSecondaries()),
                           show_select_nodes=(len(RaceContext.interface.nodes) <= 0 and \
                                              (RaceContext.rhui.is_ui_message_set('node-port') or \
                                               not RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS'))),
                           show_shutdown_buttons=system_power.is_buttons_shown(RaceContext.serverconfig))

@APP.route('/advanced-settings')
@requires_auth
def render_advanced_settings():
    '''Route to settings page.'''
    import MockSignal
    return render_template('advanced-settings.html',
                           serverInfo=RaceContext.serverstate.template_info_dict,
                           getOption=RaceContext.rhdata.get_option,
                           getConfig=RaceContext.serverconfig.get_item,
                           mockSignals=MockSignal.get_signals(),
                           show_shutdown_buttons=system_power.is_buttons_shown(RaceContext.serverconfig),
                           nodeModules=[module.summary() for module in \
                                        node_modules.find_node_modules(RaceContext.interface.get_rh_interface())],
                           __=__,
                           Debug=RaceContext.serverconfig.get_item('GENERAL', 'DEBUG'))

@APP.route('/streams')
def render_stream():
    '''Route to stream index.'''
    return render_template('streams.html',
        num_nodes=RaceContext.race.num_nodes)

@APP.route('/stream/results')
def render_stream_results():
    '''Route to current race leaderboard stream.'''
    return render_template('streamresults.html',
        num_nodes=RaceContext.race.num_nodes)

@APP.route('/stream/node/<int:node_id>')
def render_stream_node(node_id):
    '''Route to single node overlay for streaming.'''
    use_inactive_nodes = 'true' if request.args.get('use_inactive_nodes') else 'false'
    return render_template('streamnode.html',
        node_id=node_id-1, use_inactive_nodes=use_inactive_nodes
    )

@APP.route('/stream/class/<int:class_id>')
def render_stream_class(class_id):
    '''Route to class leaderboard display for streaming.'''
    return render_template('streamclass.html',
        class_id=class_id
    )

@APP.route('/stream/heat/<int:heat_id>')
def render_stream_heat(heat_id):
    '''Route to heat display for streaming.'''
    return render_template('streamheat.html',
        num_nodes=RaceContext.race.num_nodes,
        heat_id=heat_id
    )

@APP.route('/scanner')
@requires_auth
def render_scanner():
    '''Route to band scanner page.'''
    return render_template('scanner.html', local_freqs=scanner.local_scan_frequencies(),
                           server_port=RaceContext.serverconfig.get_item('GENERAL', 'HTTP_PORT'))

@APP.route('/imdtabler')
def render_imdtabler():
    '''Route to IMDTabler page.'''
    return render_template('imdtabler.html')

@APP.route('/updatenodes')
@requires_auth
def render_updatenodes():
    '''Route to update nodes page.'''
    fwupdPortStr = getFwupdPortStr()
    return render_template('updatenodes.html',
                           fw_src_str=getDefNodeFwUpdateUrl() if fwupdPortStr else '',  # (blank if no port)
                           fwupd_port_str=fwupdPortStr)

@APP.route('/plugins')
@requires_auth
def render_plugin_manager():
    '''Route to settings page.'''
    return render_template('plugins.html')

'''User's shared folder.'''
APP.register_blueprint(Blueprint(
    'user', __name__,
    static_url_path='/shared',
    static_folder=os.path.join(DATA_DIR, 'shared')
    ))


# Debug Routes

@APP.route('/hardwarelog')
@requires_auth
def render_hardwarelog():
    '''Route to hardware log page.'''
    return render_template('hardwarelog.html')

@APP.route('/database')
@requires_auth
def render_database():
    '''Route to database page; '?view=deleted' shows only the deleted races.'''
    if request.args.get('view') == 'deleted':
        return render_template('database.html', deleted_only=True, deletedRaces=get_deleted_race_rows())
    return render_template('database.html',
        deleted_only=False,
        pilots=RaceContext.rhdata.get_pilots(),
        heats=RaceContext.rhdata.get_heats(),
        heatnodes=RaceContext.rhdata.get_heatNodes(),
        race_class=RaceContext.rhdata.get_raceClasses(),
        savedraceMeta=RaceContext.rhdata.get_savedRaceMetas(),
        savedraceLap=RaceContext.rhdata.get_savedRaceLaps(),
        profiles=RaceContext.rhdata.get_profiles(),
        race_format=RaceContext.rhdata.get_raceFormats(),
        globalSettings=RaceContext.rhdata.get_options(),
        deletedRaces=get_deleted_race_rows())

def get_deleted_race_rows():
    '''Rows for the Deleted Races table on the database page.'''
    rows = []
    for deleted_race in RaceContext.rhdata.get_deletedRaces():
        snapshot = RaceContext.rhdata.get_deletedRace_snapshot(deleted_race) or {}
        heat = RaceContext.rhdata.get_heat(deleted_race.heat_id)
        race_class = RaceContext.rhdata.get_raceClass(deleted_race.class_id)
        race_format = RaceContext.rhdata.get_raceFormat(deleted_race.format_id) if deleted_race.format_id else None

        pilots = []
        for run in sorted(snapshot.get('pilotruns') or [], key=lambda run: run.get('node_index') or 0):
            if run.get('pilot_id'):
                pilot = RaceContext.rhdata.get_pilot(run['pilot_id'])
                pilots.append(pilot.callsign if pilot else '{0} {1}'.format(__('Pilot'), run['pilot_id']))

        rows.append({
            'id': deleted_race.id,
            'deleted': deleted_race.deleted_time_formatted,
            'race_id': deleted_race.race_id,
            'heat': heat.display_name if heat else '{0} {1}'.format(__('Heat'), deleted_race.heat_id),
            'round': deleted_race.round_id,
            'class': race_class.name if race_class else (deleted_race.class_id or ''),
            'format': race_format.name if race_format else (deleted_race.format_id or ''),
            'started': deleted_race.start_time_formatted,
            'pilots': ', '.join(pilots),
            'label': get_race_round_label(deleted_race.heat_id, deleted_race.round_id),
        })
    return rows

@APP.route('/vrxstatus')
@requires_auth
def render_vrxstatus():
    '''Route to VRx status debug page.'''
    return render_template('vrxstatus.html')

# Documentation Viewer

@APP.route('/docs')
def render_viewDocs():
    '''Route to doc viewer.'''
    docBase = Path(PROGRAM_DIR).parent.parent.joinpath('doc')
    try:
        docfile = request.args.get('d')
        docPath = werkzeug.security.safe_join(docBase, docfile)
        language = RaceContext.serverconfig.get_item('UI', 'currentLanguage')
        if language:
            translated_base = werkzeug.security.safe_join(docBase, language)
            translated_path = werkzeug.security.safe_join(translated_base, docfile)
            if os.path.isfile(translated_path):
                docPath = translated_path

        if docPath:
            with io.open(docPath, 'r', encoding="utf-8") as f:
                doc = f.read()
            return render_template('viewdocs.html', doc=doc)
    except Exception:
        logger.exception("Exception in render_template")
    return "Error rendering documentation"

@APP.route('/img/<path:img_filename>')
def render_viewImg(img_filename):
    '''Route to img called within doc viewer.'''
    doc_base = Path(PROGRAM_DIR).parent.parent.joinpath('doc')
    img_folder_name = 'img'
    img_folder_path = werkzeug.security.safe_join(doc_base, img_folder_name)
    language = RaceContext.serverconfig.get_item('UI', 'currentLanguage')
    if language:
        translated_base = werkzeug.security.safe_join(doc_base, language)
        translated_img_folder_path = werkzeug.security.safe_join(translated_base, img_folder_name)
        translated_img_path = werkzeug.security.safe_join(translated_img_folder_path, img_filename)
        if os.path.isfile(translated_img_path):
            img_folder_path = translated_img_path
    img_path = werkzeug.security.safe_join(img_folder_path, img_filename)
    if os.path.isfile(img_path):
        return send_from_directory(img_folder_path, img_filename)
    abort(404)

# Redirect routes (Previous versions/Delta 5)
@APP.route('/race')
def redirect_race():
    return redirect("/run", code=301)

@APP.route('/heats')
def redirect_heats():
    return redirect("/event", code=301)

#
# Background threads
#

def start_background_threads(forceFlag=False):
    global BACKGROUND_THREADS_ENABLED
    if BACKGROUND_THREADS_ENABLED or forceFlag:
        BACKGROUND_THREADS_ENABLED = True
        if RaceContext.interface:
            RaceContext.interface.start()
        global HEARTBEAT_THREAD
        if HEARTBEAT_THREAD is None:
            HEARTBEAT_THREAD = gevent.spawn(heartbeat_thread_function)
            logger.debug('Heartbeat thread started')
        start_shutdown_button_thread()
        RaceContext.band_scanner.start()

def stop_background_threads():
    try:
        stop_shutdown_button_thread()
        RaceContext.band_scanner.stop()
        if RaceContext.cluster:
            RaceContext.cluster.shutdown()  # shut down secondary-timer management threads in this server
        RaceContext.led_manager.clear()  # stop any LED effect in progress
        global BACKGROUND_THREADS_ENABLED
        BACKGROUND_THREADS_ENABLED = False
        global HEARTBEAT_THREAD
        if HEARTBEAT_THREAD:
            logger.info('Stopping heartbeat thread')
            HEARTBEAT_THREAD.kill(block=True, timeout=0.5)
            HEARTBEAT_THREAD = None
        if RaceContext.interface:
            RaceContext.interface.stop()
    except:
        logger.exception("Error stopping background threads")

def start_background_threads_delayed():
    gevent.spawn_later(1.0, start_background_threads)

#
# Socket IO Events
#

@SOCKET_IO.on('connect')
@catchLogExcWithDBWrapper
def connect_handler(auth):
    '''Starts the interface and a heartbeat thread for rssi.'''
    logger.debug('Client connected')
    if not RaceContext.serverstate.interface_started:
        start_background_threads()
        RaceContext.serverstate.interface_started = True
    #
    @catchLogExcWithDBWrapper
    @copy_current_request_context
    def finish_connect_handler():
        # push initial data
        RaceContext.rhui.emit_frontend_load(nobroadcast=True)
    # pause and spawn to make sure connection to browser is established
    gevent.spawn_later(0.050, finish_connect_handler)

@SOCKET_IO.on('disconnect')
def disconnect_handler(*args):
    '''Emit disconnect event.'''
    logger.debug('Client disconnected')
    RaceContext.band_scanner.close_viewer(request.sid)
    release_audio_claim(request.remote_addr, request.sid, True)

# Cluster events

@SOCKET_IO.on('join_cluster')
@catchLogExcWithDBWrapper
def on_join_cluster(*args):
    RaceContext.race.format = RaceContext.serverstate.secondary_race_format
    RaceContext.rhui.emit_current_laps()
    RaceContext.rhui.emit_race_status()
    logger.info("Joined cluster")
    Events.trigger(Evt.CLUSTER_JOIN, {
                'message': __('Joined cluster')
                })

@SOCKET_IO.on('join_cluster_ex')
@catchLogExcWithDBWrapper
def on_join_cluster_ex(data=None):
    global Server_secondary_mode
    prev_mode = Server_secondary_mode
    Server_secondary_mode = str(data.get('mode', SecondaryNode.SPLIT_MODE)) if data else None
    logger.info("Joined cluster" + ((" as '" + Server_secondary_mode + "' timer") \
                                    if Server_secondary_mode else ""))
    if Server_secondary_mode != SecondaryNode.MIRROR_MODE:  # mode is split timer
        try:  # if first time joining and DB contains races then backup DB and clear races
            if prev_mode is None and len(RaceContext.rhdata.get_savedRaceMetas()) > 0:
                logger.info("Making database autoBkp and clearing races on split timer")
                RaceContext.rhdata.backup_db_file(True, "autoBkp_")
                RaceContext.rhdata.clear_race_data()
                RaceContext.race.reset_current_laps()
                RaceContext.rhui.emit_current_laps()
                RaceContext.rhui.emit_result_data()
                RaceContext.rhdata.delete_old_db_autoBkp_files(RaceContext.serverconfig.get_item('GENERAL', 'DB_AUTOBKP_NUM_KEEP'), \
                                                   "autoBkp_", "DB_AUTOBKP_NUM_KEEP")
        except:
            logger.exception("Error making db-autoBkp / clearing races on split timer")
        RaceContext.race.format = RaceContext.serverstate.secondary_race_format
        RaceContext.rhui.emit_current_laps()
        RaceContext.rhui.emit_race_status()
    Events.trigger(Evt.CLUSTER_JOIN, {
                'message': __('Joined cluster')
                })
    auth_ok = AdminAuth.socketio_auth_ok(RaceContext)
    if not auth_ok:
        if request.authorization:
            logger.warning("Primary timer at {} supplied admin credentials that do not match this timer's; its race commands will be rejected".format(request.remote_addr))
        else:
            logger.info("Primary timer at {} joined without admin credentials, which this timer requires".format(request.remote_addr))
    RaceContext.cluster.emit_join_cluster_response(SOCKET_IO, RaceContext.serverstate.info_dict, auth_ok)

@SOCKET_IO.on('check_secondary_query')
@catchLogExceptionsWrapper
def on_check_secondary_query(_data):
    ''' Check-query received from primary; return response. '''
    payload = {
        'timestamp': RaceContext.serverstate.monotonic_to_epoch_millis(monotonic())
    }
    SOCKET_IO.emit('check_secondary_response', payload)

# plugin registration events, which a secondary triggers itself at startup; not re-run when sent from the primary
CLUSTER_UNFORWARDED_EVENTS = (
    Evt.ACTIONS_INITIALIZE,
    Evt.CLASS_RANK_INITIALIZE,
    Evt.DATA_EXPORT_INITIALIZE,
    Evt.DATA_IMPORT_INITIALIZE,
    Evt.HEAT_GENERATOR_INITIALIZE,
    Evt.LED_INITIALIZE,
    Evt.POINTS_INITIALIZE,
    Evt.VRX_INITIALIZE,
)

@SOCKET_IO.on('cluster_event_trigger')
@catchLogExcWithDBWrapper
def on_cluster_event_trigger(data):
    ''' Received event trigger from primary. '''

    evtName = data['evt_name']
    if evtName in CLUSTER_UNFORWARDED_EVENTS:
        return
    evtArgs = json.loads(data['evt_args']) if 'evt_args' in data else None

    # set mirror timer state
    if Server_secondary_mode == SecondaryNode.MIRROR_MODE:
        if evtName == Evt.RACE_STAGE:
            RaceContext.race.results = None
            # use the primary's seat colors, and this timer's own seat colors for any seats beyond them
            RaceContext.race.external_flag = False
            RaceContext.race.updateSeatColors(mode_override=0)
            if 'race_node_colors' in evtArgs and isinstance(evtArgs['race_node_colors'], list):
                own_colors = RaceContext.race.seat_colors
                primary_colors = evtArgs['race_node_colors'][:len(own_colors)]
                RaceContext.race.seat_colors = primary_colors + own_colors[len(primary_colors):]
            RaceContext.race.external_flag = True

            start_race_args = {
                'secondary_format': True,
                'start_time_epoch_ms': evtArgs['server_start_epoch_ms'],
                'correction_ms': data['correction_ms'] if 'correction_ms' in data else 0,
            }
            RaceContext.race.stage(start_race_args)

        elif evtName == Evt.RACE_STOP:
            RaceContext.race.stop()
        elif evtName == Evt.LAPS_CLEAR:
            RaceContext.race.discard_laps()
        elif evtName == Evt.RACE_LAP_RECORDED:
            RaceContext.race.results = evtArgs['results']

    evtArgs.pop('RACE', None) # remove race if exists

    if evtName not in [Evt.STARTUP,  Evt.RACE_START, Evt.LED_SET_MANUAL, Evt.NODES_CHANGE]:
        Events.trigger(evtName, evtArgs)
    # special handling for LED Control via primary timer
    elif 'effect' in evtArgs and RaceContext.led_manager.isEnabled():
        RaceContext.led_manager.setEventEffect(Evt.LED_MANUAL, evtArgs['effect'])

@SOCKET_IO.on('cluster_message_ack')
@catchLogExceptionsWrapper
def on_cluster_message_ack(data):
    ''' Received message acknowledgement from primary. '''
    messageType = str(data.get('messageType')) if data else None
    messagePayload = data.get('messagePayload') if data else None
    RaceContext.cluster.emit_cluster_ack_to_primary(messageType, messagePayload)

@SOCKET_IO.on('dispatch_event')
@catchLogExceptionsWrapper
def dispatch_event(evtArgs):
    '''Dispatch generic event.'''
    Events.trigger(Evt.UI_DISPATCH, evtArgs)

@SOCKET_IO.on('load_data')
@catchLogExcWithDBWrapper
def on_load_data(data):
    '''Allow pages to load needed data'''
    load_types = data['load_types']
    for load_type in load_types:
        if isinstance(load_type, dict):
            if load_type['type'] == 'ui':
                RaceContext.rhui.emit_ui(load_type['value'], nobroadcast=True)
            if load_type['type'] == 'config':
                RaceContext.rhui.emit_config_update(load_type['value'], nobroadcast=True)
        elif load_type == 'node_data':
            RaceContext.rhui.emit_node_data(nobroadcast=True)
        elif load_type == 'environmental_data':
            RaceContext.rhui.emit_environmental_data(nobroadcast=True)
        elif load_type == 'frequency_data':
            RaceContext.rhui.emit_frequency_data(nobroadcast=True)
            heartbeat_thread_function.imdtabler_flag = True
        elif load_type == 'heat_list':
            RaceContext.rhui.emit_heat_list(nobroadcast=True)
        elif load_type == 'heat_data':
            RaceContext.rhui.emit_heat_data(nobroadcast=True)
        elif load_type == 'heat_attribute_types':
            RaceContext.rhui.emit_heat_attribute_types(nobroadcast=True)
        elif load_type == 'seat_data':
            RaceContext.rhui.emit_seat_data(nobroadcast=True)
        elif load_type == 'class_list':
            RaceContext.rhui.emit_class_list(nobroadcast=True)
        elif load_type == 'class_data':
            RaceContext.rhui.emit_class_data(nobroadcast=True)
        elif load_type == 'format_data':
            RaceContext.rhui.emit_format_data(nobroadcast=True)
        elif load_type == 'pilot_list':
            RaceContext.rhui.emit_pilot_list(nobroadcast=True)
        elif load_type == 'pilot_data':
            RaceContext.rhui.emit_pilot_data(nobroadcast=True)
        elif load_type == 'result_data':
            RaceContext.rhui.emit_result_data(nobroadcast=True)
        elif load_type == 'node_tuning':
            RaceContext.rhui.emit_node_tuning(nobroadcast=True)
        elif load_type == 'enter_and_exit_at_levels':
            RaceContext.rhui.emit_enter_and_exit_at_levels(nobroadcast=True)
        elif load_type == 'start_thresh_lower_amount':
            RaceContext.rhui.emit_start_thresh_lower_amount(nobroadcast=True)
        elif load_type == 'start_thresh_lower_duration':
            RaceContext.rhui.emit_start_thresh_lower_duration(nobroadcast=True)
        elif load_type == 'min_lap':
            RaceContext.rhui.emit_min_lap(nobroadcast=True)
        elif load_type == 'action_setup':
            RaceContext.rhui.emit_action_setup(EventActionsObj, nobroadcast=True)
        elif load_type == 'event_actions':
            RaceContext.rhui.emit_event_actions(nobroadcast=True)
        elif load_type == 'leaderboard':
            RaceContext.rhui.emit_current_leaderboard(nobroadcast=True)
        elif load_type == 'current_laps':
            RaceContext.rhui.emit_current_laps(nobroadcast=True)
        elif load_type == 'race_status':
            RaceContext.rhui.emit_race_status(nobroadcast=True)
        elif load_type == 'current_heat':
            RaceContext.rhui.emit_current_heat(nobroadcast=True)
        elif load_type == 'race_list':
            RaceContext.rhui.emit_race_list(nobroadcast=True)
        elif load_type == 'language':
            RaceContext.rhui.emit_language(nobroadcast=True)
        elif load_type == 'all_languages':
            if 'voice_language' in data:  # send only the languages needed by the page
                RaceContext.rhui.emit_all_languages(nobroadcast=True, voice_language=data['voice_language'])
            else:
                RaceContext.rhui.emit_all_languages(nobroadcast=True)
        elif load_type == 'led_effect_setup':
            emit_led_effect_setup()
        elif load_type == 'led_effects':
            emit_led_effects()
        elif load_type == 'callouts':
            RaceContext.rhui.emit_callouts()
        elif load_type == 'imdtabler_page':
            RaceContext.rhui.emit_imdtabler_page(nobroadcast=True)
        elif load_type == 'vrx_list':
            RaceContext.rhui.emit_vrx_list(nobroadcast=True)
        elif load_type == 'backups_list':
            on_list_backups()
        elif load_type == 'upd_cfg_files_list':
            RaceContext.rhui.emit_upd_cfg_files_list()
        elif load_type == 'exporter_list':
            RaceContext.rhui.emit_exporter_list()
        elif load_type == 'importer_list':
            RaceContext.rhui.emit_importer_list()
        elif load_type == 'heatgenerator_list':
            RaceContext.rhui.emit_heatgenerator_list()
        elif load_type == 'raceclass_rank_method_list':
            RaceContext.rhui.emit_raceclass_rank_method_list()
        elif load_type == 'race_points_method_list':
            RaceContext.rhui.emit_race_points_method_list()
        elif load_type == 'plugin_list':
            RaceContext.rhui.emit_plugin_list(nobroadcast=True)
        elif load_type == 'plugin_repo':
            RaceContext.rhui.emit_plugin_repo(nobroadcast=True)
        elif load_type == 'cluster_status':
            RaceContext.rhui.emit_cluster_status()
        elif load_type == 'hardware_log_init':
            if AdminAuth.socketio_auth_ok(RaceContext):  # log contents and forwarding are admin-only
                log.emit_current_log_file_to_socket(Current_log_path_name, SOCKET_IO)
            else:
                logger.warning("Ignoring 'hardware_log_init' request from unauthenticated client")
        else:
            logger.warning('Called undefined load type: {}'.format(load_type))

@SOCKET_IO.on('broadcast_message')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_broadcast_message(data):
    RaceContext.rhui.emit_priority_message(data['message'], data['interrupt'])

# Settings socket io events

@SOCKET_IO.on('set_frequency')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_frequency(data):
    '''Set node frequency.'''
    if RaceContext.cluster:
        RaceContext.cluster.emitToSplits('set_frequency', data)
    if isinstance(data, str): # LiveTime compatibility
        data = json.loads(data)
    node_index = data['node']
    frequency = int(data['frequency'])
    band = str(data['band']) if 'band' in data and data['band'] != None else None
    channel = int(data['channel']) if 'channel' in data and data['channel'] != None else None
    if band is None and channel is None:
        band, channel = frequencies.band_channel_for(frequency)

    if node_index < 0 or node_index >= RaceContext.race.num_nodes:
        logger.info('Unable to set frequency ({0}) on node {1}; node index out of range'.format(frequency, node_index+1))
        return

    profile = RaceContext.race.profile
    freqs = json.loads(profile.frequencies)

    # handle case where more nodes were added
    while node_index >= len(freqs["f"]):
        freqs["b"].append(None)
        freqs["c"].append(None)
        freqs["f"].append(RHUtils.FREQUENCY_ID_NONE)

    freqs["b"][node_index] = band
    freqs["c"][node_index] = channel
    freqs["f"][node_index] = frequency
    logger.info('Frequency set: Node {0} B:{1} Ch:{2} Freq:{3}'.format(node_index+1, band, channel, frequency))

    profile = RaceContext.rhdata.alter_profile({
        'profile_id': profile.id,
        'frequencies': freqs
        })
    RaceContext.race.profile = profile

    RaceContext.interface.set_frequency(node_index, frequency, band, channel)

    RaceContext.race.clear_results()

    Events.trigger(Evt.FREQUENCY_SET, {
        'nodeIndex': node_index,
        'frequency': frequency,
        'band': band,
        'channel': channel
        })

    RaceContext.rhui.emit_frequency_data()
    heartbeat_thread_function.imdtabler_flag = True

@SOCKET_IO.on('set_frequency_preset')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_frequency_preset(data):
    ''' Apply preset frequencies '''
    if RaceContext.cluster:
        RaceContext.cluster.emitToSplits('set_frequency_preset', data)
    bands = []
    channels = []
    freqs = []
    if data['preset'] == 'All-N1':
        profile_freqs = json.loads(RaceContext.race.profile.frequencies)
        for _idx in range(RaceContext.race.num_nodes):
            bands.append(profile_freqs["b"][0])
            channels.append(profile_freqs["c"][0])
            freqs.append(profile_freqs["f"][0])
    else:
        if data['preset'] == 'RB-4':
            bands = ['R', 'R', 'R', 'R']
            channels = [1, 3, 6, 7]
            freqs = [5658, 5732, 5843, 5880]
        elif data['preset'] == 'RB-8':
            bands = ['R', 'R', 'R', 'R', 'R', 'R', 'R', 'R']
            channels = [1, 2, 3, 4, 5, 6, 7, 8]
            freqs = [5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917]
        elif data['preset'] == 'IMD5C':
            bands = ['R', 'R', 'F', 'F', 'E']
            channels = [1, 2, 2, 4, 5]
            freqs = [5658, 5695, 5760, 5800, 5885]
        else: #IMD6C is default
            bands = ['R', 'R', 'F', 'F', 'R', 'R']
            channels = [1, 2, 2, 4, 7, 8]
            freqs = [5658, 5695, 5760, 5800, 5880, 5917]
        while RaceContext.race.num_nodes > len(bands):
            bands.append(RHUtils.FREQUENCY_ID_NONE)
        while RaceContext.race.num_nodes > len(channels):
            channels.append(RHUtils.FREQUENCY_ID_NONE)
        while RaceContext.race.num_nodes > len(freqs):
            freqs.append(RHUtils.FREQUENCY_ID_NONE)

    payload = {
        "b": bands,
        "c": channels,
        "f": freqs
    }

    set_all_frequencies(payload)
    RaceContext.rhui.emit_frequency_data()
    heartbeat_thread_function.imdtabler_flag = True
    RaceContext.interface.set_all_frequencies(payload)

def set_all_frequencies(freqs):
    ''' Set frequencies for all nodes (but do not update hardware) '''
    # Set DB
    profile = RaceContext.race.profile
    profile_freqs = json.loads(profile.frequencies)

    for idx in range(RaceContext.race.num_nodes):
        profile_freqs["b"][idx] = freqs["b"][idx]
        profile_freqs["c"][idx] = freqs["c"][idx]
        profile_freqs["f"][idx] = freqs["f"][idx]
        logger.info('Frequency set: Node {0} B:{1} Ch:{2} Freq:{3}'.format(idx+1, freqs["b"][idx], freqs["c"][idx], freqs["f"][idx]))

    profile = RaceContext.rhdata.alter_profile({
        'profile_id': profile.id,
        'frequencies': profile_freqs
        })
    RaceContext.race.profile = profile

@catchLogExcWithDBWrapper
def restore_node_frequency(node_index):
    ''' Restore frequency for given node index (update hardware) '''
    gevent.sleep(0.250)  # pause to get clear of heartbeat actions for scanner
    profile_freqs = json.loads(RaceContext.race.profile.frequencies)
    freq = profile_freqs["f"][node_index]
    band = profile_freqs["b"][node_index]
    channel = profile_freqs["c"][node_index]
    RaceContext.interface.set_frequency(node_index, freq, band, channel)
    logger.info('Frequency restored: Node {0} Frequency {1}'.format(node_index+1, freq))

@SOCKET_IO.on('set_enter_at_level')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_enter_at_level(data):
    '''Set node enter-at level.'''
    seat_index = data['node']
    enter_at_level = int(data['enter_at_level'] or 0)
    RaceContext.calibration.set_enter_at_level(seat_index, enter_at_level)

@SOCKET_IO.on('set_exit_at_level')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_exit_at_level(data):
    '''Set node exit-at level.'''
    seat_index = data['node']
    exit_at_level = int(data['exit_at_level'] or 0)
    RaceContext.calibration.set_exit_at_level(seat_index, exit_at_level)

@SOCKET_IO.on("set_start_thresh_lower_amount")
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_start_thresh_lower_amount(data):
    start_thresh_lower_amount = data['start_thresh_lower_amount']
    RaceContext.serverconfig.set_item('TIMING', 'startThreshLowerAmount', start_thresh_lower_amount)
    logger.info("set start_thresh_lower_amount to %s percent" % start_thresh_lower_amount)
    RaceContext.rhui.emit_start_thresh_lower_amount(noself=True)

@SOCKET_IO.on("set_start_thresh_lower_duration")
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_start_thresh_lower_duration(data):
    start_thresh_lower_duration = data['start_thresh_lower_duration']
    RaceContext.serverconfig.set_item('TIMING', 'startThreshLowerDuration', start_thresh_lower_duration)
    logger.info("set start_thresh_lower_duration to %s seconds" % start_thresh_lower_duration)
    RaceContext.rhui.emit_start_thresh_lower_duration(noself=True)

@SOCKET_IO.on('set_language')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_language(data):
    '''Set interface language.'''
    RaceContext.serverconfig.set_item('UI', 'currentLanguage', data['language'])

@SOCKET_IO.on('cap_enter_at_btn')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_cap_enter_at_btn(data):
    '''Capture enter-at level.'''
    node_index = data['node_index']
    if RaceContext.interface.start_capture_enter_at_level(node_index):
        logger.info('Starting capture of enter-at level for node {0}'.format(node_index+1))

@SOCKET_IO.on('cap_exit_at_btn')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_cap_exit_at_btn(data):
    '''Capture exit-at level.'''
    node_index = data['node_index']
    if RaceContext.interface.start_capture_exit_at_level(node_index):
        logger.info('Starting capture of exit-at level for node {0}'.format(node_index+1))

@SOCKET_IO.on('set_scan')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_scan(data):
    global HEARTBEAT_DATA_RATE_FACTOR
    node_index = data['node']
    minScanFreq = data['min_scan_frequency']
    maxScanFreq = data['max_scan_frequency']
    maxScanInterval = data['max_scan_interval']
    minScanInterval = data['min_scan_interval']
    scanZoom = data['scan_zoom']
    node = RaceContext.interface.nodes[node_index]
    node.set_scan_interval(minScanFreq, maxScanFreq, maxScanInterval, minScanInterval, scanZoom)
    if node.scan_enabled:
        HEARTBEAT_DATA_RATE_FACTOR = 50
    else:
        HEARTBEAT_DATA_RATE_FACTOR = 5
        gevent.sleep(0.100)  # pause/spawn to get clear of heartbeat actions for scanner
        gevent.spawn(restore_node_frequency, node_index)

@SOCKET_IO.on('band_scan_open')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_band_scan_open(data=None):
    '''Starts band scanning for the (Band Scanner) page that sent this, until the page is closed; returns (via ack
       callback) the scanner status'''
    join_room(scanner.SOCKET_ROOM)
    RaceContext.band_scanner.open_viewer(request.sid, bool(data and data.get('paused')),
                                           (data and data.get('bands')) or scanner.VIEW_BANDS, data and data.get('freq'))
    return RaceContext.band_scanner.get_status()

@SOCKET_IO.on('band_scan_pause')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_band_scan_pause(data):
    '''Pauses or resumes band scanning for a page'''
    RaceContext.band_scanner.set_paused(request.sid, bool(data.get('paused')))

@SOCKET_IO.on('band_scan_bands')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_band_scan_bands(data):
    '''Sets the band(s) shown on a page: 'L', 'R' or 'LR', or 'freq' for only the frequency given as 'freq' '''
    RaceContext.band_scanner.set_bands(request.sid, data.get('bands'), data.get('freq'))

@SOCKET_IO.on('band_scan_sample_mode')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_band_scan_sample_mode(data):
    '''Sets the sample mode for band scanning: 'scanner' or 'race' '''
    RaceContext.band_scanner.set_sample_mode(data.get('mode'))

@SOCKET_IO.on('band_scan_port')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_band_scan_port(data):
    '''Selects a serial port on the server computer to use only for band scanning (blank for the nodes of the timer);
       returns (via ack callback) a dict with 'error' (None if done)'''
    port = str(data.get('port') or '').strip()
    if port:
        rh_interface = RaceContext.interface.get_rh_interface()
        used_ports = list(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or []) + \
                     [RaceContext.serverconfig.get_item('LED', 'SERIAL_CTRLR_PORT')] + \
                     list(rh_interface.get_serial_port_names() if hasattr(rh_interface, 'get_serial_port_names') else [])
        if SerialPortInfo._norm_key(port) in [SerialPortInfo._norm_key(used_port) for used_port in used_ports if used_port]:
            return {'error': __("Serial port {0} is in use by the timer").format(port)}
        denied_msg = getPortAccessDeniedMsg(port)
        if denied_msg:
            logger.warning(denied_msg)
            return {'error': denied_msg}
    try:
        RaceContext.band_scanner.set_port(port or None)
    except IOError as ex:
        logger.warning("Port not selected for band scanner: {}".format(ex))
        return {'error': __("Unable to connect to a node on serial port {0}").format(port)}
    return {'error': None}

@SOCKET_IO.on('band_scan_node')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_band_scan_node(data):
    '''Selects the node used for band scanning'''
    RaceContext.band_scanner.select_node(data.get('node'))

@SOCKET_IO.on('expand_heat')
@catchLogExcWithDBWrapper
def on_expand_heat(data):
    if data and 'heat' in data:
        RaceContext.rhui.emit_expanded_heat(data['heat'])

@SOCKET_IO.on('get_class_recents')
@catchLogExcWithDBWrapper
def on_get_class_recents(data):
    if data and 'class_id' in data:
        RaceContext.rhui.emit_recent_heats(data['class_id'], 6) # TODO: Place var in UI Config

@SOCKET_IO.on('add_heat')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_add_heat(data=None):
    '''Adds the next available heat number to the database.'''
    if data and 'class' in data:
        init = {
            'class_id': data['class']
        }
        if 'group' in data and data['group']:
            init['group_id'] = data['group']
        RaceContext.rhdata.add_heat(init=init)
    else:
        RaceContext.rhdata.add_heat()
    RaceContext.rhui.emit_heat_data()
    RaceContext.rhui.emit_race_status()

@SOCKET_IO.on('duplicate_heat')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_duplicate_heat(data):
    RaceContext.rhdata.duplicate_heat(data['heat'])
    RaceContext.rhui.emit_heat_data()

@SOCKET_IO.on('deactivate_heat')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_deactivate_heat(data):
    RaceContext.rhdata.alter_heat({
        'heat': data['heat'],
        'active': False
    })
    RaceContext.rhui.emit_heat_data()

@SOCKET_IO.on('activate_heat')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_activate_heat(data):
    RaceContext.rhdata.alter_heat({
        'heat': data['heat'],
        'active': True
    })
    RaceContext.rhui.emit_heat_data()

@SOCKET_IO.on('alter_heat')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_alter_heat(data):
    '''Update heat.'''
    heat, altered_race_list = RaceContext.rhdata.alter_heat(data)
    if not data.get('coop_data_flag', False):  # if only co-op data modified then skip rest of heat-data handling
        if RaceContext.race.current_heat == heat.id:  # if current heat was altered then update heat data
            RaceContext.race.set_heat(heat.id, silent=True)
        RaceContext.rhui.emit_heat_data(noself=True)
        if ('name' in data or 'pilot' in data or 'class' in data) and len(altered_race_list):
            RaceContext.rhui.emit_result_data() # live update rounds page
            message = __('Alterations made to heat: {0}').format(heat.display_name)
            RaceContext.rhui.emit_priority_message(message, False)
    else:        # keep time fields in the current race in sync with the current race format
        RaceContext.race.set_race_format_time_fields(RaceContext.race.format, RaceContext.race.current_heat)
        RaceContext.rhui.emit_heat_data()
        if RaceContext.race.current_heat == heat.id:  # send the new co-op values shown on the Run page
            RaceContext.rhui.emit_current_heat()
    RaceContext.rhui.emit_race_status()

@SOCKET_IO.on('delete_heat')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_heat(data):
    '''Delete heat.'''
    heat_id = data['heat']
    result = RaceContext.rhdata.delete_heat(heat_id)
    if result:
        if RaceContext.last_race and RaceContext.last_race.current_heat == heat_id:
            RaceContext.last_race = None  # if last-race heat deleted then clear last race
        if RaceContext.race.current_heat == heat_id:  # if current heat was deleted then drop to practice mode (avoids dynamic heat calculation)
            RaceContext.race.set_heat(RHUtils.HEAT_ID_NONE)
        RaceContext.rhui.emit_heat_data()
        RaceContext.rhui.emit_race_status()

@SOCKET_IO.on('add_race_class')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_add_race_class(*args):
    '''Adds the next available pilot id number in the database.'''
    RaceContext.rhdata.add_raceClass()
    RaceContext.rhui.emit_class_data()
    RaceContext.rhui.emit_heat_data() # Update class selections in heat displays

@SOCKET_IO.on('duplicate_race_class')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_duplicate_race_class(data):
    '''Adds new race class by duplicating an existing one.'''
    RaceContext.rhdata.duplicate_raceClass(data['class'])
    RaceContext.rhui.emit_class_data()
    RaceContext.rhui.emit_heat_data()

@SOCKET_IO.on('alter_race_class')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_alter_race_class(data):
    '''Update race class.'''
    race_class, altered_race_list = RaceContext.rhdata.alter_raceClass(data)

    if ('class_format' in data or \
        'class_name' in data or \
        'win_condition' in data or \
        'round_type' in data or \
        'rank_settings' in data) and len(altered_race_list):
        RaceContext.rhui.emit_result_data() # live update rounds page
        message = __('Alterations made to race class: {0}').format(race_class.display_name)
        RaceContext.rhui.emit_priority_message(message, False)

    RaceContext.rhui.emit_class_data(noself=True)
    if 'class_name' in data or 'round_type' in data or 'rounds' in data:
        RaceContext.rhui.emit_heat_data() # Update class names in heat displays
    if 'class_format' in data:
        RaceContext.rhui.emit_current_heat(noself=True) # in case race operator is a different client, update locked format dropdown

@SOCKET_IO.on('delete_class')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_class(data):
    '''Delete class.'''
    result = RaceContext.rhdata.delete_raceClass(data['class'])
    if result:
        RaceContext.rhui.emit_class_data()
        RaceContext.rhui.emit_heat_data()

@SOCKET_IO.on('add_pilot')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_add_pilot(*args):
    '''Adds the next available pilot id number in the database.'''
    RaceContext.rhdata.add_pilot()
    RaceContext.rhui.emit_pilot_data()
    RaceContext.rhui.emit_heat_data()

@SOCKET_IO.on('alter_pilot')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_alter_pilot(data):
    '''Update pilot.'''
    _pilot, race_list = RaceContext.rhdata.alter_pilot(data)

    RaceContext.rhui.emit_pilot_data(noself=True) # Settings page, new pilot settings
    RaceContext.rhui.emit_heat_data()

    if 'callsign' in data or 'team_name' in data:
        RaceContext.rhui.emit_heat_data() # Settings page, new pilot callsign in heats
        if len(race_list):
            RaceContext.rhui.emit_result_data() # live update rounds page
    if 'phonetic' in data:
        RaceContext.rhui.emit_heat_data() # Settings page, new pilot phonetic in heats. Needed?

    RaceContext.race.clear_results() # refresh current leaderboard

@SOCKET_IO.on('delete_pilot')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_pilot(data):
    '''Delete pilot.'''
    result = RaceContext.rhdata.delete_pilot(data['pilot'])

    if result:
        RaceContext.rhui.emit_pilot_data()
        RaceContext.rhui.emit_heat_data()

@SOCKET_IO.on('set_seat_color')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_seat_color(data):
    '''Update seat color.'''
    seat_id = data['seat_id']
    color = data['color']

    seat_color_opt = RaceContext.serverconfig.get_item('LED', 'seatColors')
    if seat_color_opt:
        seat_colors = seat_color_opt
    else:
        seat_colors = RaceContext.serverstate.seat_color_defaults

    seat_colors[seat_id] = color

    RaceContext.serverconfig.set_item('LED', 'seatColors', seat_colors)
    RaceContext.race.updateSeatColors()
    RaceContext.rhui.emit_pilot_data()
    RaceContext.rhui.emit_heat_data()
    RaceContext.rhui.emit_seat_data()

    Events.trigger(Evt.CONFIG_SET, {
        'section': 'LED',
        'key': 'seatColors',
        'value': seat_colors,
        })

@SOCKET_IO.on('reset_seat_color')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_reset_seat_color(*args):
    '''Update seat color.'''
    RaceContext.serverconfig.set_item('LED', 'seatColors', [])
    RaceContext.race.updateSeatColors()
    RaceContext.rhui.emit_pilot_data()
    RaceContext.rhui.emit_heat_data()
    RaceContext.rhui.emit_seat_data()

    Events.trigger(Evt.CONFIG_SET, {
        'section': 'LED',
        'key': 'seatColors',
        'value': [],
        })

@SOCKET_IO.on('add_profile')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_add_profile(*args):
    '''Adds new profile (frequency set) in the database.'''
    source_profile = RaceContext.race.profile
    new_profile = RaceContext.rhdata.duplicate_profile(source_profile)

    on_set_profile({ 'profile': new_profile.id })

@SOCKET_IO.on('alter_profile')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_alter_profile(data):
    ''' update profile '''
    profile = RaceContext.race.profile
    data['profile_id'] = profile.id
    profile = RaceContext.rhdata.alter_profile(data)
    RaceContext.race.profile = profile

    RaceContext.rhui.emit_node_tuning(noself=True)

@SOCKET_IO.on('delete_profile')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_profile(*args):
    '''Delete profile'''
    profile = RaceContext.race.profile
    result = RaceContext.rhdata.delete_profile(profile)

    if result:
        first_profile_id = RaceContext.rhdata.get_first_profile().id
        RaceContext.rhdata.set_option("currentProfile", first_profile_id)
        on_set_profile({ 'profile': first_profile_id })

@SOCKET_IO.on("set_profile")
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_profile(data, emit_vals=True):
    ''' set current profile '''
    profile_val = int(data['profile'])
    profile = RaceContext.rhdata.get_profile(profile_val)
    if profile:
        RaceContext.rhdata.set_option("currentProfile", data['profile'])
        logger.info("Set Profile to '%s'" % profile_val)
        RaceContext.race.profile = profile
        # set freqs, enter_ats, and exit_ats
        freqs = json.loads(profile.frequencies)
        moreNodesFlag = False
        if RaceContext.race.num_nodes > len(freqs["b"]) or RaceContext.race.num_nodes > len(freqs["c"]) or \
                                        RaceContext.race.num_nodes > len(freqs["f"]):
            moreNodesFlag = True
            while RaceContext.race.num_nodes > len(freqs["b"]):
                freqs["b"].append(RHUtils.FREQUENCY_ID_NONE)
            while RaceContext.race.num_nodes > len(freqs["c"]):
                freqs["c"].append(RHUtils.FREQUENCY_ID_NONE)
            while RaceContext.race.num_nodes > len(freqs["f"]):
                freqs["f"].append(RHUtils.FREQUENCY_ID_NONE)

        if profile.enter_ats:
            enter_ats_loaded = json.loads(profile.enter_ats)
            enter_ats = enter_ats_loaded["v"]
            if RaceContext.race.num_nodes > len(enter_ats):
                moreNodesFlag = True
                while RaceContext.race.num_nodes > len(enter_ats):
                    enter_ats.append(None)
        else: #handle null data by copying in hardware values
            enter_at_levels = {}
            enter_at_levels["v"] = [node.enter_at_level for node in RaceContext.interface.nodes]
            RaceContext.rhdata.alter_profile({'profile_id': profile_val, 'enter_ats': enter_at_levels})
            enter_ats = enter_at_levels["v"]

        if profile.exit_ats:
            exit_ats_loaded = json.loads(profile.exit_ats)
            exit_ats = exit_ats_loaded["v"]
            if RaceContext.race.num_nodes > len(exit_ats):
                moreNodesFlag = True
                while RaceContext.race.num_nodes > len(exit_ats):
                    exit_ats.append(None)
        else: #handle null data by copying in hardware values
            exit_at_levels = {}
            exit_at_levels["v"] = [node.exit_at_level for node in RaceContext.interface.nodes]
            RaceContext.rhdata.alter_profile({'profile_id': profile_val,'exit_ats': exit_at_levels})
            exit_ats = exit_at_levels["v"]

        # if added nodes detected then update profile values in database
        if moreNodesFlag:
            logger.info("Updating profile '%s' in DB to account for added nodes" % profile_val)
            RaceContext.rhdata.alter_profile({'profile_id': profile_val, 'frequencies': freqs,
                                  'enter_ats': enter_ats_loaded, 'exit_ats': exit_ats_loaded})

        RaceContext.race.profile = profile
        Events.trigger(Evt.PROFILE_SET, {
            'profile_id': profile_val,
            })

        if emit_vals:
            RaceContext.rhui.emit_node_tuning()
            RaceContext.rhui.emit_enter_and_exit_at_levels()
            RaceContext.rhui.emit_frequency_data()
            heartbeat_thread_function.imdtabler_flag = True

        RaceContext.interface.set_all_frequencies(freqs)
        RaceContext.calibration.hardware_set_all_enter_ats(enter_ats)
        RaceContext.calibration.hardware_set_all_exit_ats(exit_ats)
        if RaceContext.cluster:
            RaceContext.cluster.resendFrequencies()

    else:
        logger.warning('Invalid set_profile value: ' + str(profile_val))

@SOCKET_IO.on('alter_race')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_alter_race(data):
    '''Update race (retroactively via marshaling).'''

    race_meta, new_heat = RaceContext.rhdata.reassign_savedRaceMeta_heat(data['race_id'], data['heat_id'])

    if race_meta or new_heat:
        message = __('A race has been reassigned to {0}').format(new_heat.display_name)
        RaceContext.rhui.emit_priority_message(message, False)

        RaceContext.rhui.emit_heat_data()
        RaceContext.rhui.emit_race_list(nobroadcast=True)
        RaceContext.rhui.emit_result_data()
    else:
        message = __('No reassignment made: destination heat same as source')
        RaceContext.rhui.emit_priority_message(message, False, nobroadcast=True)

def get_race_round_label(heat_id, round_id):
    '''Heat and round of a race for messages; heat names in grouped classes already include the round.'''
    heat = RaceContext.rhdata.get_heat(heat_id)
    if not heat:
        return '{0} {1}, {2} {3}'.format(__('Heat'), heat_id, __('Round'), round_id)
    race_class = RaceContext.rhdata.get_raceClass(heat.class_id)
    if race_class and race_class.round_type == Database.RoundType.GROUPED:
        return heat.display_name
    return '{0}, {1} {2}'.format(heat.display_name, __('Round'), round_id)

@SOCKET_IO.on('delete_race_round')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_race_round(data):
    '''Delete a saved race round, keeping a copy that can be restored.'''
    race_id = data.get('race_id')
    race = RaceContext.rhdata.get_savedRaceMeta(race_id) if race_id is not None else None

    if not race:
        message = __('That round no longer exists; it may already have been deleted')
        RaceContext.rhui.emit_priority_message(message, False, nobroadcast=True)
        emit('race_round_deleted', {'ok': False, 'race_id': race_id})
        return

    label = get_race_round_label(race.heat_id, race.round_id)

    if RaceContext.rhdata.heat_race_in_progress(race.heat_id):
        message = __('Cannot delete {0} while a race in that heat is in progress').format(html.escape(label))
        RaceContext.rhui.emit_priority_message(message, False, nobroadcast=True)
        emit('race_round_deleted', {'ok': False, 'race_id': race_id})
        return

    race_db_id = race.id
    if RaceContext.rhdata.delete_savedRaceMeta(race):
        # the message links to restoring the copy just made of the race
        deleted_race = next((d for d in RaceContext.rhdata.get_deletedRaces() if d.race_id == race_db_id), None)
        if deleted_race:
            restore_link = '<a href="#" class="restore-deleted-race-link" data-id="{0}" data-label="{1}">{2}</a>'.format(
                deleted_race.id, html.escape(label), __('click here'))
            message = __('Deleted {0} (to restore this round, {1})').format(html.escape(label), restore_link)
        else:
            message = __('Deleted {0}').format(html.escape(label))
        RaceContext.rhui.emit_priority_message(message, False)

        RaceContext.rhui.emit_heat_data()
        RaceContext.rhui.emit_race_list()
        RaceContext.rhui.emit_result_data()
        emit('race_round_deleted', {'ok': True, 'race_id': race_id})
    else:
        message = __('Unable to delete {0}').format(html.escape(label))
        RaceContext.rhui.emit_priority_message(message, False, nobroadcast=True)
        emit('race_round_deleted', {'ok': False, 'race_id': race_id})

def get_deleted_race_restore_problem(deleted_race_id):
    '''The deleted race, its label, and a message saying why it cannot be restored (None when it can).'''
    deleted_race = RaceContext.rhdata.get_deletedRace(deleted_race_id) if deleted_race_id is not None else None
    if not deleted_race:
        return None, None, __('That deleted race is no longer available to restore')

    label = get_race_round_label(deleted_race.heat_id, deleted_race.round_id)
    conflicts = RaceContext.rhdata.get_deletedRace_conflicts(deleted_race)
    if conflicts:
        return deleted_race, label, __('Cannot restore {0}: {1}').format(html.escape(label), '; '.join(conflicts))
    return deleted_race, label, None

@SOCKET_IO.on('check_deleted_race')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_check_deleted_race(data):
    '''Replies whether a deleted race can be restored, with a message to the caller when it cannot.'''
    _deleted_race, _label, problem = get_deleted_race_restore_problem(data.get('id'))
    if problem:
        RaceContext.rhui.emit_priority_message(problem, False, nobroadcast=True)
    return {'ok': not problem}

@SOCKET_IO.on('restore_deleted_race')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_restore_deleted_race(data):
    '''Restore a deleted race, unless anything conflicts with it.'''
    deleted_race_id = data.get('id')
    deleted_race, label, problem = get_deleted_race_restore_problem(deleted_race_id)
    if problem:
        RaceContext.rhui.emit_priority_message(problem, False, nobroadcast=True)
        emit('deleted_race_restored', {'ok': False, 'id': deleted_race_id})
        return

    heat_id = deleted_race.heat_id
    round_id = deleted_race.round_id
    if RaceContext.rhdata.restore_deletedRace(deleted_race):
        message = __('Restored {0}').format(html.escape(label))
        RaceContext.rhui.emit_priority_message(message, False)

        RaceContext.rhui.emit_heat_data()
        RaceContext.rhui.emit_race_list()
        RaceContext.rhui.emit_result_data()
        emit('deleted_race_restored', {'ok': True, 'id': deleted_race_id, 'heat_id': heat_id, 'round_id': round_id})
    else:
        message = __('Unable to restore {0}; see the server log').format(html.escape(label))
        RaceContext.rhui.emit_priority_message(message, False, nobroadcast=True)
        emit('deleted_race_restored', {'ok': False, 'id': deleted_race_id})


@SOCKET_IO.on('backup_database')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_backup_database(*args):
    '''Backup database.'''
    bkp_name = RaceContext.rhdata.backup_db_file(True)  # make copy of DB file
    if bkp_name:
        download_database(bkp_name)
        Events.trigger(Evt.DATABASE_BACKUP, {
            'file_name': os.path.basename(bkp_name),
            })
    on_list_backups()

def get_db_bkp_file_path(file_name):
    '''Returns the path to the given file in the database-backup directory, or None if the name is not a plain file name.'''
    if not file_name or file_name in ('.', '..') or os.path.basename(file_name) != file_name:
        logger.warning("Ignoring database-backup file name that is not a plain file name: {0}".format(file_name))
        return None
    return os.path.join(DB_BKP_DIR_NAME, file_name)

@SOCKET_IO.on('download_database')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_download_database(data):
    '''Download selected event database file.'''
    if type(data) is dict:
        db_file = data.get('event_file')
        if db_file and db_file!= '-':
            bkp_path = get_db_bkp_file_path(db_file)
            if bkp_path:
                download_database(bkp_path)

def download_database(db_file):
    # read DB data and convert to Base64
    with open(db_file, mode='rb') as file_obj:
        file_content = file_obj.read()
    file_content = base64.encodebytes(file_content).decode()

    emit_payload = {
        'file_name': os.path.basename(db_file),
        'file_data' : file_content
    }

    emit('database_bkp_done', emit_payload)

@SOCKET_IO.on('list_backups')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_list_backups(*args):
    '''List database files in db_bkp'''
    emit('backups_list', {
        'backup_files': list_backup_files()
    })

def list_backup_files():
    '''Returns sorted list of database files in db_bkp, or None if the directory does not exist'''
    return RaceContext.rhdata.list_backup_files()

def restore_database_file(db_file_name):
    with RaceContext.rhdata.get_db_session_handle():  # make sure DB session/connection is cleaned up
        stop_background_threads()
        gevent.sleep(0.1)
        try:
            RaceContext.rhdata.close()
            RaceContext.race = RHRace.RHRace(RaceContext) # Reset all RACE values
            RaceContext.race.num_nodes = len(RaceContext.interface.nodes)  # restore number of nodes
            RaceContext.last_race = None
            try:
                RaceContext.rhdata.recover_database(db_file_name)
                gevent.sleep(1)  # pause/yield to allow changes to be committed
                RaceContext.race.reset_current_laps()
                clean_results_cache()
                RaceContext.race.current_heat = RaceContext.rhdata.get_optionInt('currentHeat')
                expand_heats()
                raceformat_id = RaceContext.rhdata.get_optionInt('currentFormat')
                RaceContext.race.format = RaceContext.rhdata.get_raceFormat(raceformat_id)
                RaceContext.rhui.emit_current_laps()
                success = True
            except Exception as ex:
                logger.warning('Clearing all data after recovery failure:  ' + str(ex))
                db_reset()
                success = False
            init_race_state()
            init_interface_state()
        except Exception:
            logger.exception("Unexpected error in 'restore_database_file()'")
            success = False
        start_background_threads(True)
        return success

@SOCKET_IO.on('restore_database')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_restore_database(data):
    '''Restore database.'''
    success = None
    if 'backup_file' in data:
        backup_file = data['backup_file']
        backup_path = get_db_bkp_file_path(backup_file)

        if backup_path and os.path.exists(backup_path):
            logger.info('Found {0}: starting restoration...'.format(backup_file))
            success = restore_database_file(backup_path)
            Events.trigger(Evt.DATABASE_RESTORE, {
                'file_name': backup_file,
                })

            SOCKET_IO.emit('database_restore_done')
        else:
            logger.warning('Unable to restore {0}: File does not exist'.format(backup_file))
            success = False

    if success == False:
        message = __('Database recovery failed for: {0}').format(backup_file)
        RaceContext.rhui.emit_priority_message(message, False, nobroadcast=True)

@SOCKET_IO.on('delete_database')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_database_file(data):
    '''Restore database.'''
    if 'backup_file' in data:
        backup_file = data['backup_file']
        backup_path = get_db_bkp_file_path(backup_file)

        if backup_path and os.path.exists(backup_path):
            logger.info('Deleting backup file {0}'.format(backup_file))
            os.remove(backup_path)

            emit_payload = {
                'file_name': backup_file
            }

            Events.trigger(Evt.DATABASE_DELETE_BACKUP, {
                'file_name': backup_file,
                })

            SOCKET_IO.emit('database_delete_done', emit_payload)
            on_list_backups()
        else:
            logger.warning('Unable to delete {0}: File does not exist'.format(backup_file))

DB_UPLOAD_MAX_NAME_LEN = 120
DB_UPLOAD_FREE_SPACE_RESERVE = 50 * 1024 * 1024  # keep free after upload, so live database and logs can still grow

def validate_uploaded_database_file(db_path):
    '''Checks that the given file is an intact SQLite database containing RotorHazard event data
       which can be restored by this server. Returns None if valid, otherwise an error message.'''
    import sqlite3
    conn = None
    try:
        # open read-only so validation never modifies the uploaded file
        conn = sqlite3.connect('file:{}?mode=ro'.format(Path(db_path).resolve().as_posix()), uri=True)
        result = conn.execute('PRAGMA quick_check').fetchone()
        if not result or str(result[0]).lower() != 'ok':
            return __('Database file is damaged')
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'global_settings', 'pilot', 'heat', 'race_format'}.issubset(tables):
            return __('File is not a RotorHazard event database')
        db_api = 0
        row = conn.execute("SELECT option_value FROM global_settings WHERE option_name='server_api'").fetchone()
        if row and row[0] is not None:
            try:
                db_api = int(row[0])
            except (TypeError, ValueError):
                return __('File is not a RotorHazard event database')
        if db_api > SERVER_API:
            return __('Database was created by a newer RotorHazard version (API {0}, this server supports {1})').\
                        format(db_api, SERVER_API)
    except sqlite3.DatabaseError as ex:
        logger.info('Uploaded database failed validation: {}'.format(ex))
        return __('File is not a valid database')
    finally:
        if conn:
            conn.close()
    return None

@SOCKET_IO.on('upload_database')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_upload_database(data):
    '''Upload an event database file (e.g. from another timer) into the event archive (does not restore it).'''

    def upload_failed(msg):
        logger.warning('Event database upload rejected: {}'.format(msg))
        RaceContext.rhui.emit_priority_message(__('Event upload failed: {0}').format(msg), False, nobroadcast=True)
        emit('database_upload_done', {'ok': False, 'message': msg})

    if not isinstance(data, dict):
        return upload_failed(__('No file received'))

    file_data = data.get('file_data')
    if isinstance(file_data, bytearray):
        file_data = bytes(file_data)
    if not isinstance(file_data, bytes) or not file_data:
        return upload_failed(__('No file received'))

    # sanitize file name: strip any path, remove problematic characters, enforce '.db' extension
    raw_name = str(data.get('file_name') or '')
    raw_name = raw_name.replace('\\', '/').split('/')[-1]
    (stem, ext) = os.path.splitext(raw_name)
    if ext.lower() != '.db':
        return upload_failed(__('Only database files (.db) can be uploaded'))
    stem = RHUtils.cleanFileName(stem)
    if not stem:
        return upload_failed(__('Invalid file name'))
    if len(stem) > DB_UPLOAD_MAX_NAME_LEN:
        return upload_failed(__('File name is too long'))
    file_name = stem + '.db'

    # quick content check: SQLite header
    if len(file_data) < 512 or not file_data.startswith(b'SQLite format 3\x00'):
        return upload_failed(__('File is not a valid database'))

    # check for existing file of same name (case-insensitive, for case-insensitive filesystems)
    if os.path.exists(DB_BKP_DIR_NAME):
        for existing in os.listdir(DB_BKP_DIR_NAME):
            if existing.casefold() == file_name.casefold():
                return upload_failed(__('An archived event named "{0}" already exists. Rename the file and try again.').\
                                        format(html.escape(file_name)))
    else:
        os.makedirs(DB_BKP_DIR_NAME)
        RHUtils.checkSetFileOwnerPi(DB_BKP_DIR_NAME)

    # check free disk space: temp file is renamed (not copied), so only the file itself plus
    #  small SQLite side files (journal/-shm while validating) are needed, plus a safety reserve
    try:
        import shutil
        free_bytes = shutil.disk_usage(DB_BKP_DIR_NAME).free
    except Exception as ex:
        logger.warning('Unable to determine free disk space: {}'.format(ex))
        free_bytes = None
    if free_bytes is not None:
        required_bytes = len(file_data) + 1024 * 1024 + DB_UPLOAD_FREE_SPACE_RESERVE
        if free_bytes < required_bytes:
            logger.warning('Insufficient disk space for event upload: {} bytes free, {} bytes required'.\
                           format(free_bytes, required_bytes))
            return upload_failed(__('Not enough free disk space (required: {0} MB, available: {1} MB)').\
                                    format(round(required_bytes / 1048576, 1), round(free_bytes / 1048576, 1)))

    target_path = os.path.join(DB_BKP_DIR_NAME, file_name)
    # write to temporary file (not ending in '.db', so it never appears in the archive list), validate, then move
    tmp_path = os.path.join(DB_BKP_DIR_NAME, '.upload_{}_{}.tmp'.format(os.getpid(), random.randint(0, 999999)))
    try:
        with open(tmp_path, 'wb') as file_obj:
            file_obj.write(file_data)

        err_msg = validate_uploaded_database_file(tmp_path)
        if err_msg:
            return upload_failed(html.escape(err_msg))

        if os.path.exists(target_path):  # re-check in case of concurrent upload
            return upload_failed(__('An archived event named "{0}" already exists. Rename the file and try again.').\
                                    format(html.escape(file_name)))
        os.rename(tmp_path, target_path)
        RHUtils.checkSetFileOwnerPi(target_path)
    except OSError as ex:
        import errno
        logger.exception('Error saving uploaded event database')
        if getattr(ex, 'errno', None) == errno.ENOSPC:
            return upload_failed(__('Not enough free disk space'))
        return upload_failed(__('Unable to save file (see log)'))
    except Exception:
        logger.exception('Error saving uploaded event database')
        return upload_failed(__('Unable to save file (see log)'))
    finally:
        for path in (tmp_path, tmp_path + '-journal', tmp_path + '-wal', tmp_path + '-shm'):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                logger.warning('Unable to remove temporary upload file {}'.format(path))

    logger.info('Uploaded event database saved as {0} ({1} bytes)'.format(target_path, len(file_data)))
    Events.trigger(Evt.DATABASE_UPLOAD_BACKUP, {
        'file_name': file_name,
        })

    on_list_backups()
    emit('database_upload_done', {'ok': True, 'file_name': file_name})
    RaceContext.rhui.emit_priority_message(__('Event uploaded: {0}').format(html.escape(file_name)), False, nobroadcast=True)

@SOCKET_IO.on('reset_database')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_reset_database(data):
    '''Reset database.'''
    with_archive = data.get('with_archive')
    reset_type = data.get('reset_type')
    logger.debug('Resetting database, with_archive={}, reset_type={}'.format(with_archive, reset_type))
    RaceContext.pagecache.set_valid(False)

    on_stop_race()

    if with_archive:
        # if this is not a secondary/split timer then try to use event name for backup filename
        bkp_filename = RaceContext.rhdata.get_option('eventName') \
                    if RaceContext.race.format is not RaceContext.serverstate.secondary_race_format else None
        if not RaceContext.rhdata.backup_db_file(True, use_filename=bkp_filename):
            # leave the data in place if it could not be archived
            RaceContext.rhui.emit_priority_message(__('Database reset cancelled: unable to archive current data'), True)
            return
        on_list_backups()

    on_discard_laps()
    RaceContext.rhdata.clear_lapSplits()

    if reset_type == 'races':
        RaceContext.race.reset_current_laps()
        RaceContext.rhdata.clear_race_data()
    elif reset_type == 'heats':
        RaceContext.race.reset_current_laps()
        RaceContext.rhdata.clear_race_data()
        RaceContext.rhdata.reset_heats()
    elif reset_type == 'classes':
        RaceContext.race.reset_current_laps()
        RaceContext.rhdata.clear_race_data()
        RaceContext.rhdata.reset_heats()
        RaceContext.rhdata.reset_raceClasses()
    elif reset_type == 'pilots':
        RaceContext.race.reset_current_laps()
        RaceContext.rhdata.clear_race_data()
        RaceContext.rhdata.reset_heats()
        RaceContext.rhdata.reset_pilots()
    elif reset_type == 'all':
        RaceContext.race.reset_current_laps()
        RaceContext.rhdata.clear_race_data()
        RaceContext.rhdata.reset_heats()
        RaceContext.rhdata.reset_raceClasses()
        RaceContext.rhdata.reset_pilots()
    elif reset_type == 'formats':
        RaceContext.rhdata.clear_race_data()
        RaceContext.race.reset_current_laps()
        RaceContext.rhdata.reset_raceFormats()
        RaceContext.race.format = RaceContext.rhdata.get_first_raceFormat()
    RaceContext.race.set_heat(RaceContext.rhdata.get_initial_heat_id(), force=True)
    RaceContext.rhui.emit_heat_data()
    RaceContext.rhui.emit_pilot_data()
    RaceContext.rhui.emit_format_data()
    RaceContext.rhui.emit_class_data()
    RaceContext.rhui.emit_current_laps()
    RaceContext.rhui.emit_result_data()

    # if secondary/split timers connected then backup and clear their races
    if RaceContext.cluster:
        cl_data = { 'with_archive': True, 'reset_type': 'races' }
        RaceContext.cluster.emitToSplits('reset_database', cl_data)

    if with_archive:
        RaceContext.rhdata.set_option('eventName', RaceContext.rhdata.generate_new_event_name())
        RaceContext.rhdata.set_option('eventDescription', "")
        RaceContext.rhui.emit_option_update(['eventName', 'eventDescription'])

    # Add plugin-registered setting defaults to DB
    RaceContext.rhui.init_setting_defaults()

    emit('reset_confirm')

    Events.trigger(Evt.DATABASE_RESET)

@SOCKET_IO.on('export_database')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_export_database_file(data):
    '''Run the selected Exporter'''
    exporter = data['exporter']

    if exporter in RaceContext.export_manager.exporters:
        # do export
        logger.info('Exporting data via {0}'.format(exporter))
        export_result = RaceContext.export_manager.export(exporter)

        if export_result:
            try:
                emit_payload = {
                    'filename': 'RotorHazard Export ' + datetime.now().strftime('%Y%m%d_%H%M%S') + ' ' + exporter + '.' + export_result['ext'],
                    'encoding': export_result['encoding'],
                    'data' : export_result['data']
                }
                emit('exported_data', emit_payload)

            except Exception:
                logger.exception("Error downloading export file")
                RaceContext.rhui.emit_priority_message(__('Data export failed. (See log)'), False, nobroadcast=True)
        else:
            RaceContext.rhui.emit_priority_message(__('Data export failed. (See log)'), False, nobroadcast=True)

        return

    logger.error('Data exporter "{0}" not found'.format(exporter))
    RaceContext.rhui.emit_priority_message(__('Data export failed. (See log)'), False, nobroadcast=True)

@SOCKET_IO.on('import_data')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_import_file(data):
    '''Run the selected Importer'''
    importer = data['importer']

    if importer in RaceContext.import_manager.importers:
        if 'source_data' in data and data['source_data']:
            import_args = {}
            if 'params' in data:
                for param, value in data['params'].items():
                    import_args[param] = value

            # do import
            logger.info('Importing data via {0}'.format(importer))
            import_result = RaceContext.import_manager.run_import(importer, data['source_data'], import_args)

            if import_result != False:
                clean_results_cache()
                SOCKET_IO.emit('database_restore_done')
            else:
                RaceContext.rhui.emit_priority_message(__('Data import failed. (See log)'), True, nobroadcast=True)

            return
        else:
            RaceContext.rhui.emit_priority_message(__('Data import failed. No source data.'), True, nobroadcast=True)

    logger.error('Data importer "{0}" not found'.format(importer))
    RaceContext.rhui.emit_priority_message(__('Data import failed. (See log)'), True, nobroadcast=True)

@SOCKET_IO.on('generate_heats_v2')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_generate_heats_v2(data):
    '''Run the selected Generator'''
    available_seats = 0
    profile_freqs = json.loads(RaceContext.race.profile.frequencies)
    for node_index in range(RaceContext.race.num_nodes):
        if profile_freqs["f"][node_index] != RHUtils.FREQUENCY_ID_NONE:
            available_seats += 1

    generate_args = {
        'input_class': data['input_class'],
        'output_class': data['output_class'],
        'available_seats': available_seats
        }
    if 'params' in data:
        for param, value in data['params'].items():
            generate_args[param] = value

    generator = data['generator']

    if generator in RaceContext.heat_generate_manager.generators:
        generatorObj = RaceContext.heat_generate_manager.generators[generator]

        # do generation
        logger.info('Generating heats via {0}'.format(generatorObj.label))
        generate_result = RaceContext.heat_generate_manager.generate(generator, generate_args)

        if generate_result != False:
            RaceContext.rhui.emit_priority_message(__('Generated heats via {0}'.format(generatorObj.label)), False, nobroadcast=True)
            RaceContext.rhui.emit_heat_data()
            RaceContext.rhui.emit_class_data()
        else:
            RaceContext.rhui.emit_priority_message(__('Heat generation failed. (See log)'), False, nobroadcast=True)

        return

    logger.error('Heat generator "{0}" not found'.format(generator))
    RaceContext.rhui.emit_priority_message(__('Heat generation failed. (See log)'), False, nobroadcast=True)

def stop_for_system_power(reboot_flag):
    '''Sends out notifications of system shutdown (or reboot) and stops background threads.'''
    if RaceContext.cluster:
        RaceContext.cluster.emit('reboot_pi' if reboot_flag else 'shutdown_pi')
    RaceContext.rhui.emit_priority_message(__('Server is rebooting.') if reboot_flag else __('Server has shut down.'), \
                                           True, caller='shutdown')
    Events.trigger(Evt.SHUTDOWN)
    if not reboot_flag:
        RaceContext.interface.send_shutdown_started_message()
    gevent.sleep(0.25)  # give messages a chance to transmit to secondary timers and node
    stop_background_threads()
    gevent.sleep(0.5)

def do_system_power_command(reboot_flag=False):
    '''Shuts down (or reboots) the system and stops the server. If the command fails then a dict is
    returned with 'error' message, and 'stopped' flag set if background threads have been stopped.'''
    action_str = 'reboot' if reboot_flag else 'shutdown'
    system_cmd = system_power.get_command(RaceContext.serverconfig, reboot_flag)
    stopped_flag = False
    if system_cmd:
        # if known to be allowed then stop things first, as system may end the server right after the command
        if system_power.is_command_allowed(system_cmd, reboot_flag):
            stop_for_system_power(reboot_flag)
            stopped_flag = True
        logger.info("Performing system {}".format(action_str))
        logger.debug("Executing system command:  {}".format(system_cmd))
        log.wait_for_queue_empty()
        error_str = system_power.run_command(system_cmd)
    else:
        error_str = __('Not enabled on this system')
    if error_str:
        logger.warning("Unable to perform system {}: {}".format(action_str, error_str))
        return {'error': error_str, 'stopped': stopped_flag}
    if not stopped_flag:
        stop_for_system_power(reboot_flag)
    gevent.spawn(SOCKET_IO.stop)  # shut down flask http server
    return None

@SOCKET_IO.on('shutdown_pi')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_shutdown_pi(*args):
    '''Shutdown the system.'''
    return do_system_power_command()

@SOCKET_IO.on('reboot_pi')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_reboot_pi(*args):
    '''Reboot the system.'''
    return do_system_power_command(True)

@SOCKET_IO.on('restart_server')
@requires_socketio_auth
def on_restart_server():
    '''Re-execute the current process.'''
    RaceContext.rhui.emit_server_restarting()
    if isinstance(RaceContext.serverstate.restart_sleep_secs, (int,float)):
        gevent.sleep(RaceContext.serverstate.restart_sleep_secs)
    global SERVER_PROCESS_RESTART_FLAG
    SERVER_PROCESS_RESTART_FLAG = True
    if RaceContext.cluster:
        RaceContext.cluster.emit('restart_server')
    if not RaceContext.serverstate.do_rhdata_migrate_flag:
        RaceContext.rhui.emit_priority_message(__('Server is restarting.'), True, caller='shutdown')
    logger.info('Restarting server process')
    Events.trigger(Evt.SHUTDOWN)
    stop_background_threads()
    gevent.sleep(0.5)
    if RaceContext.serverstate.do_rhdata_migrate_flag:
        Database.close_database()
        log.close_logging()
        migrate_result = RHUtils.migrate_data_dir(PROGRAM_DIR, os.path.expanduser('~/rh-data'))
        if migrate_result is True:
            RaceContext.rhui.emit_priority_message("{0} {1}".format(
                    __('Migration Successful.'),
                    __('Server is restarting.')
                ), True, caller='shutdown')
        else:
            SERVER_PROCESS_RESTART_FLAG = False
            RaceContext.rhui.emit_priority_message('{0}<br /><br /><small>{1}: {2}<small>'.format(
                    __('Errors encountered during migration. Please reset RotorHazard with a clean installation.'),
                    __('Debug'),
                    migrate_result
                ), True, caller='shutdown')
    gevent.spawn(SOCKET_IO.stop)  # shut down flask http server

@SOCKET_IO.on('cancel_restart_required')
@requires_socketio_auth
def on_cancel_restart_required():
    '''Cancels the pending-restart-required condition.'''
    RaceContext.serverstate.clear_restart_required()

@SOCKET_IO.on('clear_errors_logged')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_clear_errors_logged():
    '''Clears the errors-logged notice; a later error sets it again.'''
    RaceContext.rhui.clear_ui_message('errors-logged')
    log.set_log_level_callback(logging.ERROR, log_error_callback_fn)
    SOCKET_IO.emit('update_server_messages', RaceContext.rhui.get_ui_server_messages_str())

@SOCKET_IO.on('kill_server')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_kill_server(*args):
    '''Shutdown this server.'''
    if RaceContext.cluster:
        RaceContext.cluster.emit('kill_server')
    RaceContext.rhui.emit_priority_message(__('Server has stopped.'), True, caller='shutdown')
    logger.info('Killing RotorHazard server')
    Events.trigger(Evt.SHUTDOWN)
    stop_background_threads()
    gevent.sleep(0.5)
    gevent.spawn(SOCKET_IO.stop)  # shut down flask http server

@SOCKET_IO.on('set_log_level')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_set_log_level(data):
    '''Set minimum log level shown on Server Log page.'''
    log_lvl_num = log.get_logging_level_value(data.get('log_level_str'))
    if log_lvl_num < 0:
        log_lvl_num = logging.NOTSET
    log.set_socket_min_log_level(log_lvl_num)
    # use spawned thread to allow initial log-page load to happen first
    if not data.get('refresh_page_flag'):
        gevent.spawn_later(0.05, log.emit_current_log_file_to_socket, Current_log_path_name, SOCKET_IO)
    else:  # if flag then do page refresh (to remove keyboard focus from selector widget)
        gevent.spawn_later(0.05, SOCKET_IO.emit, 'do_log_page_refresh')

@SOCKET_IO.on('download_logs')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_download_logs(data):
    '''Download logs (as .zip file).'''
    zip_path_name = log.create_log_files_zip(logger, RaceContext.serverconfig.config_file_name, DB_FILE_NAME, PROGRAM_DIR, data)
    RHUtils.checkSetFileOwnerPi(log.LOGZIP_DIR_NAME)
    if zip_path_name:
        RHUtils.checkSetFileOwnerPi(zip_path_name)
        try:
            # read logs-zip file data and convert to Base64
            with open(zip_path_name, mode='rb') as file_obj:
                file_content = file_obj.read()
            file_content = base64.encodebytes(file_content).decode()

            emit_payload = {
                'file_name': os.path.basename(zip_path_name),
                'file_data' : file_content
            }

            SOCKET_IO.emit(data['emit_fn_name'], emit_payload)
        except Exception:
            logger.exception("Error downloading logs-zip file")

@SOCKET_IO.on('backup_settings')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_backup_settings(*args):
    '''Make backup copy of config-settings file.'''
    bkp_file_name = RaceContext.serverconfig.check_backup_config_file()
    if bkp_file_name:
        RaceContext.rhui.emit_upd_cfg_files_list(bkp_file_name)
        RaceContext.rhui.emit_priority_message(__('Current settings saved to backup file: ') + str(bkp_file_name))
    else:
        RaceContext.rhui.emit_upd_cfg_files_list()

@SOCKET_IO.on('download_settings')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_download_settings(*args):
    '''Make backup copy of config-settings file and download it.'''
    bkp_file_name = RaceContext.serverconfig.check_backup_config_file()
    RaceContext.rhui.emit_upd_cfg_files_list()
    if bkp_file_name:
        bkp_file_path = os.path.join(CFG_BKP_DIR_NAME, bkp_file_name)
        # read configuration data and convert to Base64
        with open(bkp_file_path, mode='rb') as file_obj:
            file_content = file_obj.read()
        file_content = base64.encodebytes(file_content).decode()
        emit_payload = {
            'file_name': bkp_file_name,
            'file_data' : file_content
        }
        emit('send_config_file', emit_payload)

@SOCKET_IO.on('reset_settings_to_defaults')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_reset_settings_to_defaults(*args):
    '''Reset settings to default values.'''
    on_backup_settings()
    logger.info("Deleting settings file to reset to defaults")
    os.remove(RaceContext.serverconfig.config_file_name)
    logger.info("Restarting server to activate default settings file")
    on_restart_server()

@SOCKET_IO.on('restore_cfg_file')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_restore_cfg_file(data):
    '''Restore config-settings-backup file.'''
    if 'cfg_file' in data:
        cfg_file = data['cfg_file']
        cfg_path = os.path.join(CFG_BKP_DIR_NAME, cfg_file)
        if os.path.exists(cfg_path):
            RaceContext.serverconfig.check_backup_config_file()
            try:  # check if file contains parsable data
                with open(cfg_path, 'r') as f:
                    config_obj = json.load(f)
                if (not config_obj) or len(config_obj) <= 0:
                    raise RuntimeError("No settings data found in file")
            except Exception as ex:
                logger.info("Error restoring settings file: {}".format(ex))
                msg_str = __('Error restoring settings file: ') + str(ex)
                RaceContext.rhui.emit_priority_message(msg_str, True)
                return
            RaceContext.serverconfig.restore_config_file(cfg_path)
            logger.info("Restarting server to activate restored settings file")
            on_restart_server()
        else:
            logger.warning("Unable to restore cfg file '{0}': File does not exist".format(cfg_path))

@SOCKET_IO.on('rename_cfg_file')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_rename_cfg_file(data):
    '''Rename config-settings-backup file.'''
    if 'cfg_file' in data and 'new_name' in data:
        cfg_file = data['cfg_file']
        new_name = data['new_name']
        if new_name and new_name != cfg_file:
            cfg_path = os.path.join(CFG_BKP_DIR_NAME, cfg_file)
            logger.info("Renaming cfg file '{}' to '{}'".format(cfg_path, new_name))
            try:
                os.rename(cfg_path, os.path.join(CFG_BKP_DIR_NAME, new_name))
                RaceContext.rhui.emit_upd_cfg_files_list(new_name)
            except FileNotFoundError as ex:
                logger.warning("Unable to rename cfg file: {}".format(ex))
                msg_str = __('Error renaming settings file; new name may be invalid')
                RaceContext.rhui.emit_priority_message(msg_str, True)
                RaceContext.rhui.emit_upd_cfg_files_list()
            except Exception as ex:
                logger.warning("Unable to rename cfg file: {}".format(ex))
                msg_str = __('Error renaming settings file: ') + str(ex)
                RaceContext.rhui.emit_priority_message(msg_str, True)
                RaceContext.rhui.emit_upd_cfg_files_list()

@SOCKET_IO.on('delete_cfg_file')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_cfg_file(data):
    '''Delete config-settings-backup file.'''
    if 'cfg_file' in data:
        cfg_file = data['cfg_file']
        cfg_path = os.path.join(CFG_BKP_DIR_NAME, cfg_file)
        logger.info("Deleting cfg file '{0}'".format(cfg_path))
        try:
            os.remove(cfg_path)
        except Exception as ex:
            logger.warning("Unable to delete cfg file: {}".format(ex))
            msg_str = __('Error deleting settings file: ') + str(ex)
            RaceContext.rhui.emit_priority_message(msg_str, True)
        RaceContext.rhui.emit_upd_cfg_files_list()

@SOCKET_IO.on('load_cfg_file')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_load_cfg_file(data):
    '''Load config-settings-backup file.'''
    if 'file_data' in data:
        RaceContext.serverconfig.check_backup_config_file()
        try:
            logger.info("Loading settings file: {}".format(data.get('file_name')))
            config_obj = json.loads(data['file_data'])
            if (not config_obj) or len(config_obj) <= 0:
                raise RuntimeError("No settings data found in file")
            with open(RaceContext.serverconfig.config_file_name, 'w') as f:
                f.write(json.dumps(config_obj, indent=2))
            logger.info("Restarting server to activate loaded settings file")
            on_restart_server()
        except Exception as ex:
            logger.warning("Error loading settings file: {}".format(ex))
            msg_str = __('Error loading settings file: ') + str(ex)
            RaceContext.rhui.emit_priority_message(msg_str, True)

@SOCKET_IO.on("set_min_lap")
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_min_lap(data):
    min_lap = data['min_lap']
    RaceContext.rhdata.set_option("MinLapSec", data['min_lap'])

    Events.trigger(Evt.MIN_LAP_TIME_SET, {
        'min_lap': min_lap,
        })

    logger.info("set min lap time to %s seconds" % min_lap)
    RaceContext.rhui.emit_min_lap(noself=True)

@SOCKET_IO.on("set_min_first_crossing")
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_min_first_crossing(data):
    min_first_crossing = data['min_first_crossing']
    RaceContext.rhdata.set_option("MinFirstCrossingSec", data['min_first_crossing'])

    Events.trigger(Evt.MIN_FIRST_CROSSING_SET, {
        'min_first_crossing': min_first_crossing,
        })

    logger.info("set min first crossing to %s seconds" % min_first_crossing)
    RaceContext.rhui.emit_min_lap(noself=True)

@SOCKET_IO.on("set_min_lap_behavior")
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_min_lap_behavior(data):
    min_lap_behavior = int(data['min_lap_behavior'])
    RaceContext.serverconfig.set_item('TIMING', 'MinLapBehavior', min_lap_behavior)

    Events.trigger(Evt.MIN_LAP_BEHAVIOR_SET, {
        'min_lap_behavior': min_lap_behavior,
        })

    logger.info("set min lap behavior to %s" % min_lap_behavior)
    RaceContext.rhui.emit_min_lap(noself=True)

@SOCKET_IO.on("set_race_format")
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_race_format(data):
    ''' set current race_format '''
    if RaceContext.race.race_status == RaceStatus.READY: # prevent format change if race running
        race_format_val = data['race_format']
        RaceContext.race.format = RaceContext.rhdata.get_raceFormat(race_format_val)

        # keep time fields in the current race in sync with the current race format
        RaceContext.race.set_race_format_time_fields(RaceContext.race.format, RaceContext.race.current_heat)

        Events.trigger(Evt.RACE_FORMAT_SET, {
            'race_format': race_format_val,
            })

        if request:
            RaceContext.rhui.emit_current_laps()
            RaceContext.rhui.emit_current_leaderboard() # Run page, to update leaderboard if changing to/from team racing
            RaceContext.rhui.emit_race_status()
        logger.info("set race format to '%s' (%s)" % (RaceContext.race.format.name, RaceContext.race.format.id))
    else:
        if request:
            RaceContext.rhui.emit_priority_message(__('Format change prevented by active race: Stop and save/discard laps'), False, nobroadcast=True)
            RaceContext.rhui.emit_race_status()
        logger.info("Format change prevented by active race")

@SOCKET_IO.on('add_race_format')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_add_race_format(data):
    '''Adds new format in the database by duplicating an existing one.'''
    source_format_id = data['source_format_id']
    _new_format = RaceContext.rhdata.duplicate_raceFormat(source_format_id)
    RaceContext.rhui.emit_format_data()

@SOCKET_IO.on('alter_race_format')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_alter_race_format(data):
    ''' update race format '''
    race_format, race_list = RaceContext.rhdata.alter_raceFormat(data)

    if race_format != False:
        RaceContext.race.format = race_format
        # keep time fields in the current race in sync with the current race format
        RaceContext.race.set_race_format_time_fields(RaceContext.race.format, RaceContext.race.current_heat)
        RaceContext.rhui.emit_format_data()
        RaceContext.rhui.emit_heat_data()
        RaceContext.rhui.emit_race_status()
        RaceContext.rhui.emit_current_laps()

        if 'format_name' in data:
            RaceContext.rhui.emit_class_data()

        if len(race_list):
            RaceContext.rhui.emit_result_data()
            message = __('Alterations made to race format: {0}').format(RaceContext.race.format.name)
            RaceContext.rhui.emit_priority_message(message, False)
    else:
        RaceContext.rhui.emit_priority_message(__('Format alteration prevented by active race: Stop and save/discard laps'), False, nobroadcast=True)

@SOCKET_IO.on('delete_race_format')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_delete_race_format(data):
    '''Delete race format'''
    format_id = data.get('format_id', 0)
    if RaceContext.rhdata.delete_raceFormat(format_id):
        # if current race format was deleted then select previous race format in list, or first if not found
        if RaceContext.race.format and hasattr(RaceContext.race.format, 'id') and \
                                        RaceContext.race.format.id == format_id:
            new_raceFormat = RaceContext.rhdata.get_raceFormat(format_id - 1 if format_id > 0 else 0)
            if not new_raceFormat:
                new_raceFormat = RaceContext.rhdata.get_first_raceFormat()
            RaceContext.race.format = new_raceFormat
        # keep time fields in the current race in sync with the current race format
        RaceContext.race.set_race_format_time_fields(RaceContext.race.format, RaceContext.race.current_heat)
        RaceContext.rhui.emit_heat_data()
        RaceContext.rhui.emit_race_status()
        RaceContext.rhui.emit_current_laps()
        RaceContext.rhui.emit_format_data()
    else:
        if RaceContext.race.race_status == RaceStatus.READY:
            RaceContext.rhui.emit_priority_message(__('Format deletion prevented: saved race exists with this format'), False, nobroadcast=True)
        else:
            RaceContext.rhui.emit_priority_message(__('Format deletion prevented by active race: Stop and save/discard laps'), False, nobroadcast=True)

# LED Effects

def emit_led_effect_setup(**_params):
    '''Emits LED event/effect wiring options.'''
    if RaceContext.led_manager.isEnabled():
        effects = RaceContext.led_manager.getRegisteredEffects()

        emit_payload = {
            'events': []
        }

        for event in LEDEvent.configurable_events:
            selectedEffect = RaceContext.led_manager.getEventEffect(event['event'])

            effect_list_recommended = []
            effect_list_normal = []

            for effect in effects:

                if event['event'] in effects[effect].valid_events.get('include', []) or (
                    event['event'] not in [Evt.SHUTDOWN, LEDEvent.IDLE_DONE, LEDEvent.IDLE_RACING, LEDEvent.IDLE_READY]
                    and event['event'] not in effects[effect].valid_events.get('exclude', [])
                    and Evt.ALL not in effects[effect].valid_events.get('exclude', [])):

                    if event['event'] in effects[effect].valid_events.get('recommended', []) or \
                        Evt.ALL in effects[effect].valid_events.get('recommended', []):
                        effect_list_recommended.append({
                            'name': effect,
                            'label': '* ' + __(effects[effect].label)
                        })
                    else:
                        effect_list_normal.append({
                            'name': effect,
                            'label': __(effects[effect].label)
                        })

            effect_list_recommended.sort(key=lambda x: x['label'])
            effect_list_normal.sort(key=lambda x: x['label'])

            emit_payload['events'].append({
                'event': event['event'],
                'label': __(event['label']),
                'selected': selectedEffect,
                'effects': effect_list_recommended + effect_list_normal
            })

        # never broadcast
        emit('led_effect_setup_data', emit_payload)

def emit_led_effects(**_params):
    if RaceContext.led_manager.isEnabled() or (RaceContext.cluster and RaceContext.cluster.hasRecEventsSecondaries()):
        effects = RaceContext.led_manager.getRegisteredEffects()

        effect_list = []
        if effects:
            for effect in effects:
                if effects[effect].valid_events.get('manual', True):
                    effect_list.append({
                        'name': effect,
                        'label': __(effects[effect].label)
                    })

        emit_payload = {
            'effects': effect_list
        }

        # never broadcast
        emit('led_effects', emit_payload)

@SOCKET_IO.on('set_led_event_effect')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_led_effect(data):
    '''Set effect for event.'''
    if 'event' in data and 'effect' in data:
        if RaceContext.led_manager.isEnabled():
            RaceContext.led_manager.setEventEffect(data['event'], data['effect'])

        effect_opt = RaceContext.serverconfig.get_item('LED', 'ledEffects')
        if effect_opt:
            effects = json.loads(effect_opt)
        else:
            effects = {}

        effects[data['event']] = data['effect']
        RaceContext.serverconfig.set_item('LED', 'ledEffects', json.dumps(effects))

        Events.trigger(Evt.LED_EFFECT_SET, {
            'effect': data['event'],
            })

        logger.info('Set LED event {0} to effect {1}'.format(data['event'], data['effect']))

@SOCKET_IO.on('use_led_effect')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_use_led_effect(data):
    '''Activate arbitrary LED Effect.'''
    if 'effect' in data:
        if RaceContext.led_manager.isEnabled():
            RaceContext.led_manager.setEventEffect(Evt.LED_MANUAL, data['effect'])
        Events.trigger(Evt.LED_SET_MANUAL, data)  # setup manual effect on mirror timers

        args = {}
        if 'args' in data:
            args = data['args']
        if 'color' in data:
            args['color'] = RHUtils.hexToColor(data['color'])

        Events.trigger(Evt.LED_MANUAL, args)

# Race management socket io events

# TODO: Remove
@SOCKET_IO.on('get_pi_time')
@catchLogExceptionsWrapper
def on_get_pi_time(*args):
    # never broadcasts to all (client must make request)
    emit('pi_time', {
        'pi_time_s': monotonic()
    })

@SOCKET_IO.on('get_server_time')
@catchLogExceptionsWrapper
def on_get_server_time(*args):
    return {'server_time_s': monotonic()}

@SOCKET_IO.on('schedule_race')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_schedule_race(data):
    RaceContext.race.schedule(data['s'], data['m'])

@SOCKET_IO.on('cancel_schedule_race')
@requires_socketio_auth
@catchLogExceptionsWrapper
def cancel_schedule_race(*args):
    RaceContext.race.schedule(None)

@SOCKET_IO.on('stage_race')
@requires_socketio_auth
def on_stage_race(*args):
    result = RaceContext.race.stage(*args)
    if not result:
        RaceContext.rhui.emit_race_status()

@SOCKET_IO.on('stop_race')
@requires_socketio_auth
def on_stop_race(*args):
    RaceContext.race.stop(*args)

@SOCKET_IO.on('current_race_marshal')
def on_current_race_marshal(*args):
    RaceContext.rhui.emit_race_marshal_data(nobroadcast=True)

@SOCKET_IO.on('save_laps')
@requires_socketio_auth
def on_save_race(*args):
    RaceContext.race.save(*args)

@SOCKET_IO.on('resave_laps')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_resave_laps(data):
    heat_id = data['heat_id']
    round_id = data['round_id']
    callsign = data['callsign']

    race_id = data['race_id']
    pilotrace_id = data['pilotrace_id']
    seat = data['seat']
    pilot_id = data['pilot_id']
    laps = data['laps']
    enter_at = data['enter_at']
    exit_at = data['exit_at']

    new_racedata = {
            'race_id': race_id,
            'pilotrace_id': pilotrace_id,
            'node_index': seat,
            'pilot_id': pilot_id,
            'laps': []
        }

    for lap in laps:
        tmp_lap_time_formatted = lap['lap_time']
        if isinstance(lap['lap_time'], float) or isinstance(lap['lap_time'], int):
            tmp_lap_time_formatted = RHUtils.format_time_to_str(lap['lap_time'], RaceContext.serverconfig.get_item('UI', 'timeFormat'))

        new_racedata['laps'].append({
            'lap_time_stamp': lap['lap_time_stamp'],
            'lap_time': lap['lap_time'],
            'lap_time_formatted': tmp_lap_time_formatted,
            'peak_rssi': lap.get('peak_rssi', None),
            'source': lap['source'],
            'deleted': lap['deleted']
            })

    if not RaceContext.rhdata.resave_pilotrun(pilotrace_id, enter_at, exit_at, new_racedata['laps']):
        logger.warning('resave_laps: unable to resave pilotrace_id={0} (not found)'.format(pilotrace_id))
        return

    message = __('Race times adjusted for: Heat {0} Round {1} / {2}').format(heat_id, round_id, callsign)
    RaceContext.rhui.emit_priority_message(message, False)
    logger.info(message)

    # run adaptive calibration
    if RaceContext.serverconfig.get_item_int('TIMING', 'calibrationMode'):
        RaceContext.calibration.auto_calibrate()

    # spawn thread for updating results caches
    params = {
        'race_id': race_id,
        'heat_id': heat_id,
        'round_id': round_id,
    }
    gevent.spawn(build_atomic_result_caches, params)

    Events.trigger(Evt.LAPS_RESAVE, {
        'race_id': race_id,
        'pilot_id': pilot_id,
        })

def get_seat_index_from_data(data):
    '''Returns the seat index given by 'node'/'seat', or resolved from 'pilot_id' '''
    seat_index = data.get('node', data.get('seat'))
    if seat_index is None:
        pilot_id = data.get('pilot_id')
        if pilot_id is not None:
            node_pilots = RaceContext.race.node_pilots or {}
            seat_index = next((idx for idx, pid in node_pilots.items()
                               if pid == pilot_id), None)
    return seat_index

@SOCKET_IO.on('replace_current_laps')
@requires_socketio_auth
def replace_current_laps(data):
    seat_index = get_seat_index_from_data(data)
    on_set_enter_at_level({
        'node': seat_index,
        'enter_at_level': data['enter_at']
    })
    on_set_exit_at_level({
        'node': seat_index,
        'exit_at_level': data['exit_at']
    })
    RaceContext.race.replace_laps(data)

@catchLogExcWithDBWrapper
def build_atomic_result_caches(params):
    RaceContext.pagecache.set_valid(False)
    Results.build_atomic_results(RaceContext.rhdata, params)
    RaceContext.rhui.emit_result_data()

@SOCKET_IO.on('discard_laps')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_discard_laps(**kwargs):
    RaceContext.race.discard_laps(**kwargs)

@SOCKET_IO.on('calc_pilots')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_calc_pilots(data):
    heat_id = data['heat']
    assignments = {} # convert indexes to ints
    if 'preassignments' in data:
        for slot, seat in data['preassignments'].items():
            assignments[int(slot)] = seat
    RaceContext.heatautomator.calc_heat(heat_id, preassignments=assignments)

@SOCKET_IO.on('calc_reset')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_calc_reset(data):
    data['status'] = Database.HeatStatus.PLANNED
    on_alter_heat(data)

@SOCKET_IO.on('confirm_heat_plan')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_confirm_heat(data):
    if 'heat_id' in data:
        RaceContext.rhdata.alter_heat({
            'heat': data['heat_id'],
            'status': Database.HeatStatus.CONFIRMED
            }
        )
        RaceContext.rhdata.resolve_slot_unset_nodes(data['heat_id'])
        RaceContext.rhui.emit_heat_data()

        if data.get('source') == 'run' and RaceContext.race.race_status == RaceStatus.READY:
            RaceContext.race.set_heat(data['heat_id'], force=True)

@SOCKET_IO.on('set_current_heat')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_current_heat(data):
    '''Update the current heat variable and data.'''
    RaceContext.race.set_heat(data['heat'])
    RaceContext.rhui.emit_race_status()

@SOCKET_IO.on('delete_lap')
@requires_socketio_auth
def on_delete_lap(data):
    node_index = get_seat_index_from_data(data)
    lap_index = data.get('lap_index')

    if node_index is None or lap_index is None:
        logger.error("Bad parameter in 'on_delete_lap()':  node_index={0}, lap_index={1}".format(node_index, lap_index))
        return

    RaceContext.race.delete_lap(node_index, lap_index)

@SOCKET_IO.on('restore_deleted_lap')
@requires_socketio_auth
def on_restore_deleted_lap(data):
    node_index = get_seat_index_from_data(data)
    lap_index = data.get('lap_index')

    if node_index is None or lap_index is None:
        logger.error(
            "Bad parameter in 'on_restore_deleted_lap()':  node_index={0}, lap_index={1}".format(node_index, lap_index))
        return

    RaceContext.race.restore_deleted_lap(node_index, lap_index)

@SOCKET_IO.on('delete_last_lap')
@requires_socketio_auth
def on_delete_last_lap(data):
    '''Deletes the seat's most recent lap, resolved here so a crossing cannot slip in between.'''
    node_index = get_seat_index_from_data(data)
    lap_number = None
    if node_index is None:
        logger.warning("Bad parameter in 'on_delete_last_lap()':  node_index={0}".format(node_index))
    else:
        lap_index = RaceContext.race.get_last_lap_index(node_index)
        if lap_index is None:
            logger.info("No lap to delete in 'on_delete_last_lap()':  node_index={0}".format(node_index))
        else:
            # read before the delete renumbers the laps
            lap_number = RaceContext.race.get_displayed_lap_number(
                RaceContext.race.node_laps[node_index][lap_index].lap_number)
            RaceContext.race.delete_lap(node_index, lap_index)
    emit_lap_edited('deleted', data, node_index, lap_number)

@SOCKET_IO.on('restore_last_deleted_lap')
@requires_socketio_auth
def on_restore_last_deleted_lap(data):
    '''Restores the seat's most recently deleted lap; the undo for 'delete_last_lap'.'''
    node_index = get_seat_index_from_data(data)
    lap_number = None
    if node_index is None:
        logger.warning("Bad parameter in 'on_restore_last_deleted_lap()':  node_index={0}".format(node_index))
    else:
        lap_index = RaceContext.race.get_last_deleted_lap_index(node_index)
        if lap_index is None:
            logger.info("No lap to restore in 'on_restore_last_deleted_lap()':  node_index={0}".format(node_index))
        else:
            RaceContext.race.restore_deleted_lap(node_index, lap_index)
            # read after the restore renumbers the laps
            lap_number = RaceContext.race.get_displayed_lap_number(
                RaceContext.race.node_laps[node_index][lap_index].lap_number)
    emit_lap_edited('restored', data, node_index, lap_number)

def emit_lap_edited(action, data, node_index, lap_number):
    '''Replies to the requesting client only; 'lap_number' is None when nothing was done.'''
    pilot_id = data.get('pilot_id')
    if pilot_id is None and node_index is not None:
        pilot_id = (RaceContext.race.node_pilots or {}).get(node_index)
    emit('lap_edited', {'action': action, 'pilot_id': pilot_id,
                        'node_index': node_index, 'lap_number': lap_number})

@SOCKET_IO.on('auto_adjust_laps')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_auto_adjust_laps(data):
    '''Applies Auto Adjust to a saved pilot run, or to a seat of the current race while running or stopped.'''
    emit_laps_auto_adjusted('adjusted', data, RaceContext.calibration.auto_adjust_pilotrun,
                            RaceContext.calibration.auto_adjust_seat)

@SOCKET_IO.on('undo_auto_adjust')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_undo_auto_adjust(data):
    '''Restores a saved pilot run or a seat of the current race to before its last Auto Adjust.'''
    emit_laps_auto_adjusted('undone', data, RaceContext.calibration.undo_auto_adjust_pilotrun,
                            RaceContext.calibration.undo_auto_adjust_seat)

def emit_laps_auto_adjusted(action, data, pilotrun_fn, seat_fn):
    '''Runs the pilot run or seat function and replies to the requesting client only; 'enter_at' is None when nothing was done.'''
    pilotrace_id = data.get('pilotrace_id')
    pilot_id = data.get('pilot_id')
    node_index = None
    if pilotrace_id is not None:
        result, reason = pilotrun_fn(pilotrace_id)
        pilotrace = RaceContext.rhdata.get_savedPilotRace(pilotrace_id)
        if pilotrace:
            node_index = pilotrace.node_index
            pilot_id = pilotrace.pilot_id
    else:
        node_index = get_seat_index_from_data(data)
        if not isinstance(node_index, int) or node_index < 0 or node_index >= RaceContext.race.num_nodes:
            logger.warning("Bad parameter in 'emit_laps_auto_adjusted()':  node_index={0}".format(node_index))
            result, reason = None, calibration.NoSuggestion.NOT_FOUND
        else:
            result, reason = seat_fn(node_index)
            if pilot_id is None:
                pilot_id = (RaceContext.race.node_pilots or {}).get(node_index)
    emit('laps_auto_adjusted', {
        'action': action,
        'mode': result.mode if result else None,
        'pilotrace_id': pilotrace_id,
        'node_index': node_index,
        'pilot_id': pilot_id,
        'enter_at': result.enter_at if result else None,
        'exit_at': result.exit_at if result else None,
        'lap_count': result.lap_count if result else None,
        'laps_added': result.laps_added if result else None,
        'recovered_laps': result.recovered_laps if result else [],
        'reason': reason,
    })

@SOCKET_IO.on('simulate_lap')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_simulate_lap(data):
    '''Simulates a lap (for debug testing).'''
    node_index = data['node']
    logger.info('Simulated lap: Node {0}'.format(node_index+1))
    Events.trigger(Evt.CROSSING_EXIT, {
        'nodeIndex': node_index,
        'color': RaceContext.race.get_seat_color(node_index)
        })
    RaceContext.interface.intf_simulate_lap(node_index, 0)

@SOCKET_IO.on('LED_solid')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_LED_solid(data):
    '''LED Solid Color'''
    if 'off' in data and data['off']:
        RaceContext.led_manager.clear()
    else:
        led_red = data['red']
        led_green = data['green']
        led_blue = data['blue']

        on_use_led_effect({
            'effect': "stripColor",
            'args': {
                'color': Color(led_red,led_green,led_blue),
                'pattern': ColorPattern.SOLID,
                'preventIdle': True
            }
        })

@SOCKET_IO.on('LED_brightness')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_LED_brightness(data):
    '''Change LED Brightness'''
    brightness = data['brightness']
    if LedStripObj:
        LedStripObj.setBrightness(brightness)
        LedStripObj.show()
    RaceContext.serverconfig.set_item('LED', 'ledBrightness', brightness)
    Events.trigger(Evt.LED_BRIGHTNESS_SET, {
        'level': brightness,
        })

@SOCKET_IO.on('set_option')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_option(data):
    RaceContext.rhdata.set_option(data['option'], data['value'])
    Events.trigger(Evt.OPTION_SET, {
        'option': data['option'],
        'value': data['value'],
        })

# applies and saves the serial ports in 'data'; returns the result of 'apply_serial_ports_change()'
def set_serial_ports_config(old_serial_ports, data):
    try:
        serial_ports_result = apply_serial_ports_change(old_serial_ports, data['value'])
    except Exception:
        logger.exception("Error applying serial-ports change")
        # an added port that was not opened is handled as a failure; one that was opened is kept and needs a restart
        added_ports = [port for port in data['value'] if port not in old_serial_ports]
        rh_interface = RaceContext.interface.get_rh_interface()
        try:
            open_ports = rh_interface.get_serial_port_names() if rh_interface else set()
        except Exception:
            open_ports = set()
        opened_ports = [port for port in added_ports if port in open_ports]
        removed_flag = any(port not in data['value'] for port in old_serial_ports)
        serial_ports_result = {'restart': len(opened_ports) > 0 or len(added_ports) == 0 or removed_flag,
                               'attempted': added_ports,
                               'failed': [port for port in added_ports if port not in open_ports],
                               'restart_ports': opened_ports, 'error': True}
    if serial_ports_result['failed']:  # an added port that yielded no node is not put in the configuration
        data['value'] = [port for port in data['value'] if port not in serial_ports_result['failed']]
    RaceContext.serverconfig.set_item(data['section'], data['key'], data['value'])
    return serial_ports_result

@SOCKET_IO.on('set_config')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_set_config(data):
    if data['section'] == 'GENERAL' and data['key'] == 'SECONDARIES' and isinstance(data['value'], list):
        restore_secondary_passwords(data['value'], RaceContext.serverconfig.get_item('GENERAL', 'SECONDARIES'))
    old_serial_ports = list(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or [])
    if data['section'] == 'GENERAL' and data['key'] == 'SERIAL_PORTS' and data.get('add_flag'):
        # given ports are added to the configured ones
        data['value'] = old_serial_ports + [port for port in data['value'] if port not in old_serial_ports]
    elif data['section'] == 'GENERAL' and data['key'] == 'SERIAL_PORTS' and data.get('remove_flag'):
        # given ports are removed from the configured ones
        data['value'] = [port for port in old_serial_ports if port not in data['value']]
    if data['section'] == 'GENERAL' and data['key'] == 'SERIAL_PORTS' and \
            RaceContext.race.race_status != RaceStatus.READY and \
            set(data['value'] or []) != set(old_serial_ports):
        logger.info("Serial ports change rejected because a race is in progress or not yet saved")
        return {'rejected': 'race'}  # (returned via ack callback)
    mock_nodes_flag = (data['section'] == 'GENERAL' and data['key'] == 'MOCK_NODES')
    if mock_nodes_flag:
        try:
            new_count = RaceContext.serverstate.get_num_mock_nodes(int(data['value'] or 0))
        except (TypeError, ValueError):
            new_count = None
        mock_interface = RaceContext.interface.get_mock_interface()
        if new_count is not None and RaceContext.race.race_status != RaceStatus.READY and \
                new_count != (len(mock_interface.nodes) if mock_interface else 0):
            logger.info("Mock nodes change rejected because a race is in progress or not yet saved")
            RaceContext.rhui.emit_priority_message(__('Mock nodes cannot be added or removed while a race is running or not yet saved. Save or discard the race first, then try again.'), \
                                                   False, nobroadcast=True)
            return {'rejected': 'race'}  # (returned via ack callback)
    serial_ports_flag = (data['section'] == 'GENERAL' and data['key'] == 'SERIAL_PORTS')
    if not serial_ports_flag:  # (serial ports are saved after the connection check below)
        RaceContext.serverconfig.set_item(data['section'], data['key'], data['value'])
    serial_ports_result = None
    if serial_ports_flag:
        with SERIAL_PORTS_LOCK:
            # if the ports were changed while waiting (by another request) then make the requested change to the current ports
            current_ports = list(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or [])
            if current_ports != old_serial_ports:
                removed_ports = [port for port in old_serial_ports if port not in data['value']]
                data['value'] = [port for port in current_ports if port not in removed_ports] + \
                                [port for port in data['value'] if port not in old_serial_ports and port not in current_ports]
                old_serial_ports = current_ports
            serial_ports_result = set_serial_ports_config(old_serial_ports, data)
            for port in serial_ports_result['attempted']:
                if port not in serial_ports_result['failed']:
                    selectFwupdAddedPort(port)
        if serial_ports_result['restart']:
            RaceContext.serverstate.set_restart_required()
    if mock_nodes_flag:
        with SERIAL_PORTS_LOCK:
            num_mocks = apply_mock_nodes_change(request.sid)  # refreshes the other pages
        if num_mocks != RaceContext.serverconfig.get_item_int('GENERAL', 'MOCK_NODES'):
            RaceContext.rhui.emit_priority_message(__('The number of mock nodes is {0}, the minimum set when the server was started.').format(num_mocks), \
                                                   False, nobroadcast=True)
    if data['section'] == 'GENERAL' and data['key'] == 'ADMIN_SOCKET_AUTH':
        AdminAuth.set_admin_socket_auth_enabled(data['value'])
    if data['section'] == 'GENERAL' and data['key'] == 'DEBUG' and data['value'] is False:
        apply_default_admin_creds_if_blank()
    elif data['section'] == 'SECRETS' and not RaceContext.serverconfig.get_item('GENERAL', 'DEBUG'):
        apply_default_admin_creds_if_blank()
    if data['section'] in ('SECRETS', 'GENERAL'):
        check_default_admin_creds_warning()
    if data['section'] == 'GENERAL' and data['key'] == 'AUDIO_SINGLE_TAB':
        refresh_audio_owners()
    event_value = data['value']
    if data['section'] == 'GENERAL' and data['key'] == 'SECONDARIES' and isinstance(event_value, list):
        event_value = mask_secondary_passwords(event_value)
    Events.trigger(Evt.CONFIG_SET, {
        'section': data['section'],
        'key': data['key'],
        'value': event_value,
        })
    if serial_ports_result is not None:  # (returned via ack callback)
        return {'attempted': serial_ports_result['attempted'], 'failed': serial_ports_result['failed'],
                'restart_ports': serial_ports_result.get('restart_ports', []),
                'esp32_ports': serial_ports_result.get('esp32_ports', []),
                'denied_msgs': serial_ports_result.get('denied_msgs', []),
                'error': serial_ports_result.get('error', False)}

@SOCKET_IO.on('setup_esp32_fwupd_port')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_setup_esp32_fwupd_port(data):
    '''Adds the given ESP32 serial port to the configuration and selects it for node firmware update;
       returns (via ack callback) a dict with 'ok' (True if done)'''
    port = data.get('port') if data else None
    if not port or not Esp32Fwupd.is_module_port(port):
        logger.info("Serial port '{}' not set up for ESP32 firmware update, as no ESP32 module found there".format(port))
        return {'ok': False}
    denied_msg = getPortAccessDeniedMsg(port)
    if denied_msg:
        logger.warning(denied_msg)
        return {'ok': False, 'message': denied_msg}
    if RaceContext.race.race_status != RaceStatus.READY:
        return {'ok': False, 'rejected': 'race'}
    RaceContext.band_scanner.release_ports([port])
    serial_ports = list(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or [])
    if port not in serial_ports:
        serial_ports.append(port)
        RaceContext.serverconfig.set_item('GENERAL', 'SERIAL_PORTS', serial_ports)
        Events.trigger(Evt.CONFIG_SET, {
            'section': 'GENERAL',
            'key': 'SERIAL_PORTS',
            'value': serial_ports,
            })
    RaceContext.interface.set_mock_fwupd_serial_obj(port)
    setFwupdSelection(port, FWUPD_TYPE_ESP32)
    logger.info("Serial port '{}' added and selected for ESP32 node firmware update".format(port))
    return {'ok': True}

# returns a message for a serial port that the server process lacks permission to open (None if not so)
def getPortAccessDeniedMsg(port):
    info = SerialPortInfo.port_access_denied_info(port)
    if info is None:
        return None
    if not info:  # adding the user to a group would not give access
        return __("Permission denied for serial port {0}").format(port)
    return __("Permission denied for serial port {0}; add the server user ({1}) to the '{2}' group (for example: sudo usermod -aG {2} {1}), then log out and back in and restart the server").\
                format(port, info['user'], info['group'])

# returns True if the given node is an ESP32 node that is flash-updated via esptool
def isEsp32FwNode(node):
    from RHInterface import is_esp32_fw_node  #pylint: disable=import-error
    return is_esp32_fw_node(node)

# returns the type of node board for firmware update (ESP32 or S32_BPill) that the given node is on
def getFwupdTypeForNode(node):
    if (node.firmware_proctype_str or '').upper().startswith('STM32'):
        return FWUPD_TYPE_S32BPILL
    return FWUPD_TYPE_ESP32 if isEsp32FwNode(node) else None

# returns the node on the given port if open for nodes (or the info node if no receiver modules), else None
def getOpenNodeOnPort(rh_interface, port):
    port_key = SerialPortInfo._norm_key(port)
    for node in list(rh_interface.nodes) + [getattr(rh_interface, 'info_node_obj', None)]:
        serial_obj = getattr(node, 'serial', None)
        if serial_obj is not None and SerialPortInfo._norm_key(serial_obj.port) == port_key:
            return node
    return None

# selects the node board on the given newly added port for firmware update (if it can be flash-updated)
def selectFwupdAddedPort(port):
    rh_interface = RaceContext.interface.get_rh_interface()
    node = getOpenNodeOnPort(rh_interface, port) if rh_interface and not SerialPortInfo.is_url_port(port) else None
    typeStr = getFwupdTypeForNode(node) if node else None
    if typeStr:
        rh_interface.set_fwupd_serial_obj(node.serial)
        setFwupdSelection(node.serial.name, typeStr, node.firmware_version_str, node.firmware_proctype_str, True)
        logger.info("Serial port '{}' selected for node firmware update ({}, added node)".format(port, typeStr))

@SOCKET_IO.on('select_fwupd_port')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_select_fwupd_port(data):
    '''Selects the given serial port for node firmware update if a node board (ESP32 or S32_BPill) is
       validated there; returns (via ack callback) a dict with 'ok' (True if selected) and 'type' '''
    port = data.get('port') if data else None
    rh_interface = RaceContext.interface.get_rh_interface()
    if not port or not rh_interface:
        return {'ok': False}
    if SerialPortInfo.is_url_port(port):
        logger.info("Network node port '{}' not selected for node firmware update (not supported)".format(port))
        return {'ok': False, 'message': __('Flashing of network nodes is not supported.')}
    # port already open for nodes: use the node there
    node = getOpenNodeOnPort(rh_interface, port)
    if node:
        typeStr = getFwupdTypeForNode(node)
        if not typeStr:
            logger.info("Node on serial port '{}' (type={}) is not a node board that can be flash-updated".\
                        format(port, node.firmware_proctype_str))
            return {'ok': False}
        rh_interface.set_fwupd_serial_obj(node.serial)
        setFwupdSelection(node.serial.name, typeStr, node.firmware_version_str, node.firmware_proctype_str)
        logger.info("Serial port '{}' selected for node firmware update ({}, open node)".format(port, typeStr))
        return {'ok': True, 'type': typeStr}
    # port not open: attempt connection to a node there, then close the port
    RaceContext.band_scanner.release_ports([port])
    denied_msg = getPortAccessDeniedMsg(port)
    if denied_msg:
        logger.warning(denied_msg)
        return {'ok': False, 'message': denied_msg}
    import serial_node  #pylint: disable=import-error
    info_nodes = []
    probe_nodes = []
    try:
        with SERIAL_PORTS_LOCK:
            probe_nodes = serial_node.discover(len(rh_interface.nodes), None, False, ports=[port], \
                                               set_info_node_obj_fn=info_nodes.append)
    except Exception as ex:
        logger.info("Error connecting to serial port '{}': {}".format(port, ex))
    found_node = (probe_nodes or info_nodes or [None])[0]
    for node in probe_nodes + info_nodes:
        try:
            node.serial.close()
        except Exception:
            pass
    typeStr = getFwupdTypeForNode(found_node) if found_node else None
    if typeStr:
        versionStr = found_node.firmware_version_str
        proctypeStr = found_node.firmware_proctype_str
    elif (not found_node) and Esp32Fwupd.is_module_port(port):
        typeStr = FWUPD_TYPE_ESP32  # ESP32 module without timer firmware
        versionStr = proctypeStr = None
    else:
        logger.info("Unable to connect to or validate node board on serial port '{}'{}; no port selected".format(port, \
                    (" (type={})".format(found_node.firmware_proctype_str) if found_node else "")))
        return {'ok': False}
    RaceContext.interface.set_mock_fwupd_serial_obj(port)
    setFwupdSelection(port, typeStr, versionStr, proctypeStr)
    logger.info("Serial port '{}' selected for node firmware update ({}{})".format(port, typeStr, \
                (", version=" + versionStr) if versionStr else ""))
    return {'ok': True, 'type': typeStr}

# returns the given node-module data (from 'read()') with its labels translated
def translateNodeModuleData(data):
    data['info'] = [[__(label), value] for label, value in data['info']]
    for spec in data['settings_spec']:
        spec['label'] = __(spec['label'])
        if spec.get('desc'):
            spec['desc'] = __(spec['desc'])
        if spec.get('options'):
            spec['options'] = [[value, __(text)] for value, text in spec['options']]
    return data

@SOCKET_IO.on('get_node_module')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_get_node_module(data):
    '''Returns (via ack callback) the info and settings read from the node module on the given serial port:
       a dict with 'ok' and either 'info', 'settings' and 'settings_spec', or 'error' '''
    port = data.get('port') if data else None
    module = node_modules.get_node_module(RaceContext.interface.get_rh_interface(), port)
    if not module:
        return {'ok': False, 'error': __("No node module found on serial port {}").format(port)}
    try:
        result = translateNodeModuleData(module.read())
    except RuntimeError as ex:
        logger.info("Unable to read node module on port '{}': {}".format(port, ex))
        return {'ok': False, 'error': str(ex)}
    result['ok'] = True
    result['race_ready'] = (RaceContext.race.race_status == RaceStatus.READY)  # (changes allowed)
    result['defaults_available'] = isinstance(module, node_modules.Widscan58Module) and \
                                   os.path.isfile(getWidscan58DefaultsPathname())
    result['reboot_available'] = isinstance(module, node_modules.Widscan58Module)
    return result

@SOCKET_IO.on('set_node_module')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_set_node_module(data):
    '''Applies the given settings to the node module on the given serial port (and saves them on the module if
       'save' is true); returns (via ack callback) a dict with 'ok', and 'errors' or 'rejected' if not done'''
    port = data.get('port') if data else None
    if RaceContext.race.race_status != RaceStatus.READY:
        return {'ok': False, 'rejected': 'race'}
    module = node_modules.get_node_module(RaceContext.interface.get_rh_interface(), port)
    if not module:
        return {'ok': False, 'errors': [__("No node module found on serial port {}").format(port)]}
    try:
        errors = module.apply(data.get('settings'), bool(data.get('save')))
    except RuntimeError as ex:
        errors = [str(ex)]
    if errors:
        logger.warning("Unable to update node module on port '{}': {}".format(port, "; ".join(errors)))
        return {'ok': False, 'errors': errors}
    logger.info("Node module on port '{}' updated{}".format(port, " and saved" if data.get('save') else ""))
    return {'ok': True}

# returns the pathname of the Widscan58 settings-defaults file in the server's firmware directory
def getWidscan58DefaultsPathname():
    return os.path.abspath(os.path.join(PROGRAM_DIR, os.pardir, os.pardir, "firmware", \
                                        esp32flasher.FW_DEFAULTS_NAME_WIDSCAN58))

@SOCKET_IO.on('load_node_module_defaults')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_load_node_module_defaults(data):
    '''Applies the values in the Widscan58 settings-defaults file to the node module on the given serial port
       (not saved on the module); returns (via ack callback) a dict with 'ok', and 'errors' or 'rejected' if not done'''
    port = data.get('port') if data else None
    if RaceContext.race.race_status != RaceStatus.READY:
        return {'ok': False, 'rejected': 'race'}
    module = node_modules.get_node_module(RaceContext.interface.get_rh_interface(), port)
    if not isinstance(module, node_modules.Widscan58Module):
        return {'ok': False, 'errors': [__("No node module found on serial port {}").format(port)]}
    defaults_path = getWidscan58DefaultsPathname()
    try:
        values = esp32flasher.load_fw_defaults(defaults_path)
    except RuntimeError as ex:
        logger.warning("Unable to read node settings-defaults file '{}': {}".format(defaults_path, ex))
        return {'ok': False, 'errors': [str(ex)]}
    try:
        errors = module.apply(values, False)
    except RuntimeError as ex:
        errors = [str(ex)]
    if errors:
        logger.warning("Unable to load defaults to node module on port '{}': {}".format(port, "; ".join(errors)))
        return {'ok': False, 'errors': errors}
    logger.info("Node module on port '{}' loaded with defaults: {}".format(port, json.dumps( \
                {key: values[key] for key in node_modules.Widscan58Module.SETTINGS_KEYS if key in values})))
    return {'ok': True}

@SOCKET_IO.on('reboot_node_module')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_reboot_node_module(data):
    '''Reboots the Widscan58 node module on the given serial port; returns (via ack callback) a dict with 'ok',
       and 'errors' or 'rejected' if not done'''
    port = data.get('port') if data else None
    if RaceContext.race.race_status != RaceStatus.READY:
        return {'ok': False, 'rejected': 'race'}
    module = node_modules.get_node_module(RaceContext.interface.get_rh_interface(), port)
    if not isinstance(module, node_modules.Widscan58Module):
        return {'ok': False, 'errors': [__("No node module found on serial port {}").format(port)]}
    errors = module.reboot()
    if errors:
        logger.warning("Unable to reboot node module on port '{}': {}".format(port, "; ".join(errors)))
        return {'ok': False, 'errors': errors}
    logger.info("Node module on port '{}' rebooted".format(port))
    return {'ok': True}

@SOCKET_IO.on('list_serial_ports')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_list_serial_ports(*args):
    '''Returns (via ack callback) the serial ports visible to the server process.'''
    configured = list(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or [])
    led_port = RaceContext.serverconfig.get_item('LED', 'SERIAL_CTRLR_PORT')
    if led_port:
        configured.append(led_port)
    rh_interface = RaceContext.interface.get_rh_interface()
    open_ports = rh_interface.get_open_serial_ports() if rh_interface and hasattr(rh_interface, 'get_open_serial_ports') else {}
    return SerialPortInfo.list_serial_ports(configured, open_ports)

@SOCKET_IO.on('get_serial_port_status')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_get_serial_port_status(*args):
    '''Returns (via ack callback) the connection state of each configured serial port:
       'connected', 'not_responding' or 'not_connected', plus the seat numbers of its nodes.'''
    rh_interface = RaceContext.interface.get_rh_interface()
    open_status = rh_interface.get_serial_port_status(port_present_fn=SerialPortInfo.port_present) \
                  if rh_interface and hasattr(rh_interface, 'get_serial_port_status') else {}
    result = {}
    for port in RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or []:
        info = open_status.get(port)
        if info is None:
            result[port] = {'state': 'not_connected', 'nodes': []}
        else:
            result[port] = {'state': 'not_responding' if info['responding'] is False else 'connected',
                            'nodes': info['nodes']}
    return result

@SOCKET_IO.on('get_admin_password')
@requires_socketio_credential_auth
@catchLogExceptionsWrapper
def on_get_admin_password():
    '''Sends the stored admin password to the requesting client only.
    Used by the Settings page 'show password' control, so the value is sent only when
    asked for rather than rendered into the page. The bare 'emit()' replies to the
    requesting SocketIO session alone; do not change it to a broadcast. No event is
    triggered, to keep the value out of the event log.
    '''
    emit('admin_password',
         {'password': RaceContext.serverconfig.get_item('SECRETS', 'ADMIN_PASSWORD')})

@SOCKET_IO.on('get_secondary_password')
@requires_socketio_credential_auth
@catchLogExceptionsWrapper
def on_get_secondary_password(data):
    '''Sends a secondary timer's stored password to the requesting client only, as for 'get_admin_password'.'''
    secondaries = RaceContext.serverconfig.get_item('GENERAL', 'SECONDARIES') or []
    index = RHUtils.getNumericEntry(data, 'index', -1)
    info = secondaries[index] if 0 <= index < len(secondaries) and isinstance(secondaries[index], dict) else {}
    emit('secondary_password', {'index': index, 'password': info.get('password') or ''})

@SOCKET_IO.on('set_config_section')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_set_config_section(data):
    RaceContext.serverconfig.set_section(data['section'], data['value'])
    if data['section'] == 'GENERAL' and data['value'].get('DEBUG') is False:
        apply_default_admin_creds_if_blank()
    elif data['section'] == 'SECRETS' and not RaceContext.serverconfig.get_item('GENERAL', 'DEBUG'):
        apply_default_admin_creds_if_blank()
    if data['section'] in ('SECRETS', 'GENERAL'):
        check_default_admin_creds_warning()
    if data['section'] == 'GENERAL':
        refresh_audio_owners()
    event_value = data['value']
    if data['section'] == 'GENERAL' and isinstance(event_value, dict) and isinstance(event_value.get('SECONDARIES'), list):
        event_value = dict(event_value, SECONDARIES=mask_secondary_passwords(event_value['SECONDARIES']))
    Events.trigger(Evt.CONFIG_SET, {
        'section': data['section'],
        'value': event_value,
        })

@SOCKET_IO.on('set_ui_binding_value')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_ui_binding_value(data):
    for var in RaceContext.rhui.ui_fn_bindings:
        if data['name'] == var.name:
            if var.client_context:
                var.setter_fn(data['value'], var.args, client=RaceContext.rhui.client_context())
            else:
                var.setter_fn(data['value'], var.args)
            break

@SOCKET_IO.on('set_consecutives_count')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_set_consecutives_count(data):
    RaceContext.rhdata.set_option('consecutivesCount', data['count'])
    RaceContext.rhdata.clear_results_all()
    RaceContext.pagecache.set_valid(False)
    Events.trigger(Evt.OPTION_SET, {
        'option': 'consecutivesCount',
        'value': data['count'],
        })

@SOCKET_IO.on('get_race_scheduled')
@catchLogExceptionsWrapper
def get_race_scheduled(*args):
    # get current race status; never broadcasts to all
    emit('race_scheduled', {
        'scheduled': RaceContext.race.scheduled,
        'scheduled_at': RaceContext.race.scheduled_time
    })

@SOCKET_IO.on('save_callouts')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def save_callouts(data):
    # save callouts to Options
    callouts = json.dumps(data['callouts'])
    RaceContext.serverconfig.set_item('USER', 'voiceCallouts', callouts)
    logger.info('Set all voice callouts')
    logger.debug('Voice callouts set to: {0}'.format(callouts))
    # sends the new list to the other pages and clients, not the page that saved it
    emit('callouts', data['callouts'], broadcast=True, include_self=False)

@SOCKET_IO.on('reload_callouts')
@catchLogExcWithDBWrapper
def reload_callouts(*args):
    RaceContext.rhui.emit_callouts()

@SOCKET_IO.on('pause_speaking_queue')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_pause_speaking_queue(*args):
    '''Holds client speak-queue processing'''
    RaceContext.rhui.emit_pause_speaking_queue(SPEAK_QUEUE_PAUSE_TIMEOUT_SECS)

@SOCKET_IO.on('resume_speaking_queue')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_resume_speaking_queue(*args):
    '''Resumes client speak-queue processing paused by 'pause_speaking_queue'.'''
    RaceContext.rhui.emit_resume_speaking_queue()

@SOCKET_IO.on('claim_audio')
@catchLogExceptionsWrapper
def on_claim_audio(data=None):
    '''Registers the tab as an audio claimant for its machine; an active claim makes it the owner.'''
    active = bool(data.get('active')) if isinstance(data, dict) else False
    addr = request.remote_addr
    claimants = AudioClaimants.setdefault(addr, [])
    if request.sid in claimants:
        if active:
            claimants.remove(request.sid)
            claimants.append(request.sid)
    elif active:
        claimants.append(request.sid)
    else:
        claimants.insert(0, request.sid)
    if active:
        AudioHandoffPending.discard(addr)
    update_audio_owner(addr, request.sid)

@SOCKET_IO.on('release_audio')
@catchLogExceptionsWrapper
def on_release_audio(*args):
    '''Removes the tab from its machine's audio claimants.'''
    release_audio_claim(request.remote_addr, request.sid, False)

def release_audio_claim(addr, sid, grace_flag):
    '''Removes a tab from its machine's audio claimants, handing ownership on if it was the owner.'''
    claimants = AudioClaimants.get(addr)
    if not claimants or sid not in claimants:
        return
    claimants.remove(sid)
    if AudioOwners.get(addr) == sid:
        AudioOwners.pop(addr)
        if grace_flag and claimants:
            AudioHandoffPending.add(addr)
            gevent.spawn_later(AUDIO_HANDOFF_GRACE_SECS, finish_audio_handoff, addr)
            return
    update_audio_owner(addr)

@catchLogExceptionsWrapper
def finish_audio_handoff(addr):
    '''Promotes the most recent remaining claimant once the hand-off grace period ends.'''
    AudioHandoffPending.discard(addr)
    update_audio_owner(addr)

def update_audio_owner(addr, reply_sid=None, notify_all=False):
    '''Makes the machine's most recent claimant its audio owner, telling the tabs whose state changed.'''
    claimants = AudioClaimants.get(addr)
    if not claimants:
        AudioClaimants.pop(addr, None)
        AudioOwners.pop(addr, None)
        AudioHandoffPending.discard(addr)
        return
    single_flag = RaceContext.serverconfig.get_item('GENERAL', 'AUDIO_SINGLE_TAB')
    prev_owner = AudioOwners.get(addr)
    told_sids = set()
    if addr not in AudioHandoffPending and claimants[-1] != prev_owner:
        AudioOwners[addr] = claimants[-1]
        if single_flag:
            RaceContext.rhui.emit_audio_owner(claimants[-1], True)
            told_sids.add(claimants[-1])
            if prev_owner in claimants:
                RaceContext.rhui.emit_audio_owner(prev_owner, False)
                told_sids.add(prev_owner)
    notify_sids = list(claimants) if notify_all else [reply_sid] if reply_sid else []
    for sid in notify_sids:
        if sid not in told_sids:
            RaceContext.rhui.emit_audio_owner(sid, (not single_flag) or sid == AudioOwners.get(addr))

def refresh_audio_owners():
    '''Tells every claiming tab on every machine whether it plays audio, after the mode changes.'''
    for addr in list(AudioClaimants.keys()):
        update_audio_owner(addr, notify_all=True)

def get_callout_pilot_args(data):
    '''Builds the doReplace args naming a pilot, from a client-supplied callout'''
    try:
        try:
            node_index = data.get('node_index')
            node_index = int(node_index) if node_index is not None else None
        except Exception:
            node_index = None
        try:
            pilot_id = data.get('pilot_id')
            pilot_id = int(pilot_id) if pilot_id is not None else None
        except Exception:
            pilot_id = None
        if node_index is None:
            if pilot_id is None:
                return {}
            node_pilots = RaceContext.race.node_pilots or {}
            node_index = next((idx for idx, pid in node_pilots.items() if pid == pilot_id), None)
            if node_index is None:
                return {'pilot_id': pilot_id}
        elif pilot_id is None:
            node_pilots = RaceContext.race.node_pilots or {}
            pilot_id = node_pilots.get(node_index)
            if pilot_id is None:
                return {'node_index': node_index}
        # we want to have both items specified, to help with 'doReplace' substitutions
        return {'node_index': node_index, 'pilot_id': pilot_id}
    except Exception as ex:
        logger.warning("Error in 'get_callout_pilot_args': {}".format(ex))
        return {}

@SOCKET_IO.on('play_callout_text')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def play_callout_text(data):
    priority = data.get('priority', False)  # if set then put at front of client speak queue
    args = get_callout_pilot_args(data)  # names a pilot, for the per-pilot substitutions
    delay_sec_holder = []  # will be filled if "%DELAY_#_SECS%" or %PILOTS_INTERVAL_#_SECS% provided
    message = RHData.doReplace(RHAPI, data.get('callout'), args, True, delay_sec_holder)
    if len(delay_sec_holder) <= 0 or not isinstance(delay_sec_holder[0], float):
        RaceContext.rhui.emit_phonetic_text(message, priority=priority, resume_queue=priority)
    else:
        if not isinstance(message, list):
            gevent.spawn_later(delay_sec_holder[0], RaceContext.rhui.emit_phonetic_text, message,
                               priority=priority, resume_queue=priority)
        else:
            for i, piece in enumerate(message):
                gevent.spawn_later(delay_sec_holder[0]*(i+1), RaceContext.rhui.emit_phonetic_text, piece,
                                   priority=priority, resume_queue=priority)

@SOCKET_IO.on('get_callout_text')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def get_callout_text(data):
    '''Expands a callout and returns it to the caller instead of speaking it.'''
    callout_str = data.get('callout')
    args = get_callout_pilot_args(data)  # names a pilot, for the per-pilot substitutions
    # supplied so %DELAY_#_SECS% and %PILOTS_INTERVAL_#_SECS% behave; a fetch never delays
    delay_sec_holder = []
    message = RHData.doReplace(RHAPI, callout_str, args, True, delay_sec_holder)
    # send to the requesting socket only; 'text' is a list for '%PILOTS_INTERVAL_#_SECS%'
    emit('callout_text', {'callout': callout_str, 'text': message})

@SOCKET_IO.on('imdtabler_update_freqs')
@catchLogExceptionsWrapper
def imdtabler_update_freqs(data):
    ''' Update IMDTabler page with new frequencies list '''
    RaceContext.rhui.emit_imdtabler_data(data['freq_list'].replace(',',' ').split(), nobroadcast=True)

@SOCKET_IO.on('clean_cache')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def clean_results_cache(*args):
    ''' wipe all results caches '''
    Events.trigger(Evt.CACHE_CLEAR)
    RaceContext.rhdata.clear_results_all()
    RaceContext.pagecache.set_valid(False)

@SOCKET_IO.on('retry_secondary')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_retry_secondary(data):
    '''Retry connection to secondary timer.'''
    RaceContext.cluster.retrySecondary(data['secondary_id'])
    RaceContext.rhui.emit_cluster_status()

@SOCKET_IO.on('suggest_calibration')
@catchLogExcWithDBWrapper
def on_suggest_calibration(data):
    '''Replies to the requester with suggested EnterAt/ExitAt for a saved pilot run, or a seat of the current race.'''
    pilotrace_id = data.get('pilotrace_id')
    node = data.get('node')
    if pilotrace_id is not None:
        result, reason = RaceContext.calibration.suggest_for_pilotrun(pilotrace_id)
    else:
        node = get_seat_index_from_data(data)
        result, reason = RaceContext.calibration.suggest_for_seat(RHUtils.getNumericEntry({'node': node}, 'node', -1))
    emit('calibration_suggestion', {
        'pilotrace_id': pilotrace_id,
        'node': node,
        'enter_at': result.enter_at if result else None,
        'exit_at': result.exit_at if result else None,
        'lap_count': result.lap_count if result else None,
        'reason': reason,
    })

@SOCKET_IO.on('get_pilotrace')
@catchLogExcWithDBWrapper
def get_pilotrace(data):
    # get single race detail
    if 'pilotrace_id' in data:
        pilotrace = RaceContext.rhdata.get_savedPilotRace(data['pilotrace_id'])

        if pilotrace:
            laps = []
            for lap in RaceContext.rhdata.get_savedRaceLaps_by_savedPilotRace(pilotrace.id):
                laps.append({
                        'id': lap.id,
                        'lap_time_stamp': lap.lap_time_stamp,
                        'lap_time': lap.lap_time,
                        'lap_time_formatted': lap.lap_time_formatted,
                        'source': lap.source,
                        'deleted': lap.deleted,
                        'peak_rssi': lap.peak_rssi
                    })

            pilot_data = RaceContext.rhdata.get_pilot(pilotrace.pilot_id)
            if pilot_data:
                nodepilot = pilot_data.callsign
            else:
                nodepilot = None

            emit('race_details', {
                'pilotrace_id': data['pilotrace_id'],
                'callsign': nodepilot,
                'pilot_id': pilotrace.pilot_id,
                'node_index': pilotrace.node_index,
                'history_values': json.loads(pilotrace.history_values),
                'history_times': json.loads(pilotrace.history_times),
                'laps': laps,
                'enter_at': pilotrace.enter_at,
                'exit_at': pilotrace.exit_at,
                'marshal_type': pilotrace.marshal_type
            })

# when a different port was selected for the update, removes configured serial ports that are not in use by nodes
#  (non-operational), then adds the given firmware-update port to the configuration if no serial ports are
#  configured and there are no nodes
def configureFwupdPortIfNone(portStr):
    fwupdSelection = getFwupdSelection()
    if portStr and fwupdSelection and not fwupdSelection['added']:
        rh_interface = RaceContext.interface.get_rh_interface()
        open_ports = rh_interface.get_serial_port_names() if rh_interface else set()
        configured = list(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or [])
        port_key = SerialPortInfo._norm_key(portStr)
        kept = [port for port in configured if port in open_ports or SerialPortInfo._norm_key(port) == port_key]
        if kept != configured:
            RaceContext.serverconfig.set_item('GENERAL', 'SERIAL_PORTS', kept)
            Events.trigger(Evt.CONFIG_SET, {
                'section': 'GENERAL',
                'key': 'SERIAL_PORTS',
                'value': kept,
                })
            logger.info("Non-operational serial port(s) {} removed from configuration (port '{}' selected for update)".\
                        format([port for port in configured if port not in kept], portStr))
    if portStr and not RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') and \
            len(RaceContext.interface.nodes) <= 0:
        check_serial_ports_appeared.seen_present.add(portStr)  # not opened as a node port while being updated
        RaceContext.serverconfig.set_item('GENERAL', 'SERIAL_PORTS', [portStr])
        Events.trigger(Evt.CONFIG_SET, {
            'section': 'GENERAL',
            'key': 'SERIAL_PORTS',
            'value': [portStr],
            })
        logger.info("Serial port '{}' added to configuration (no serial ports were configured)".format(portStr))

# returns (version, processor type) of firmware on the node board selected for update (None if unknown)
def getFwupdCurrentVersionType(rhInterfaceObj):
    fwupdSelection = getFwupdSelection()
    if fwupdSelection:
        return fwupdSelection['version'], fwupdSelection['proctype']
    info_node = rhInterfaceObj.get_info_node_obj() if rhInterfaceObj else None
    if info_node:
        return info_node.firmware_version_str, info_node.firmware_proctype_str
    return None, None

# checks and runs ESP32 node firmware updates
Esp32FwupdObj = Esp32Fwupd(RaceContext, SOCKET_IO.emit, __, log.wait_for_queue_empty, getFwupdSelection, \
                           getFwupdPortStr, getFwupdCurrentVersionType, getPortAccessDeniedMsg, \
                           stop_background_threads, configureFwupdPortIfNone)

@SOCKET_IO.on('check_bpillfw_file')
@requires_socketio_auth
@catchLogExceptionsWrapper
def check_bpillfw_file(data):
    fileStr = data['src_file_str']
    if not (fileStr and fileStr.strip()):  # no file given; no file access
        SOCKET_IO.emit('upd_set_info_text', "<br><br><br><br>")
        return
    if Esp32FwupdObj.handles_src(fileStr):
        Esp32FwupdObj.check_src(fileStr)
        return
    logger.debug("Checking node firmware file: " + fileStr)
    dataStr = None
    try:
        dataStr = stm32loader.load_source_file(fileStr, False)
    except Exception as ex:
        SOCKET_IO.emit('upd_set_info_text', "Error reading firmware file: {}<br><br><br><br>".format(ex))
        logger.debug("Error reading file '{}' in 'check_bpillfw_file()': {}".format(fileStr, ex))
        return
    try:  # find version, processor-type and build-timestamp strings in firmware '.bin' file
        rhInterfaceObj = RaceContext.interface.get_rh_interface()
        rhIntfAccessObj = rhInterfaceObj
        if not rhIntfAccessObj:
            import MockInterface  #pylint: disable=import-error
            rhIntfAccessObj = MockInterface  # fall back to MockInterface so firmware-file parse will still work
        rStr = RHUtils.findPrefixedSubstring(dataStr, rhIntfAccessObj.FW_VERSION_PREFIXSTR, \
                                             rhIntfAccessObj.FW_TEXT_BLOCK_SIZE)
        fwVerStr = rStr if rStr else "({})".format(__("(unknown)"))
        fwRTypStr = RHUtils.findPrefixedSubstring(dataStr, rhIntfAccessObj.FW_PROCTYPE_PREFIXSTR, \
                                                  rhIntfAccessObj.FW_TEXT_BLOCK_SIZE)
        fwTypStr = (fwRTypStr + ", ") if fwRTypStr else ""
        rStr = RHUtils.findPrefixedSubstring(dataStr, rhIntfAccessObj.FW_BUILDDATE_PREFIXSTR, \
                                             rhIntfAccessObj.FW_TEXT_BLOCK_SIZE)
        if rStr:
            fwTimStr = rStr
            rStr = RHUtils.findPrefixedSubstring(dataStr, rhIntfAccessObj.FW_BUILDTIME_PREFIXSTR, \
                                                 rhIntfAccessObj.FW_TEXT_BLOCK_SIZE)
            if rStr:
                fwTimStr += " " + rStr
        else:
            fwTimStr = "({})".format(__("(unknown)"))
        fileSize = len(dataStr)
        logger.debug("Node update firmware file size={}, version={}, {}build timestamp: {}". \
                     format(fileSize, fwVerStr, fwTypStr, fwTimStr))
        infoStr = "{} = {} bytes<br>".format(__("Firmware update file size"), fileSize) + \
                  "{}: {} ({}{}: {})<br><br>". \
                      format(__("Firmware update version"), fwVerStr, fwTypStr, __("Build timestamp"), fwTimStr)

        if not rhInterfaceObj:
            infoStr = infoStr + "No updatable interfaces are available on this device";
            SOCKET_IO.emit('upd_set_info_text', infoStr)
        elif not getFwupdPortStr():
            infoStr += __("No serial port is selected for the update; use 'Select Port' to select one")
            SOCKET_IO.emit('upd_set_info_text', infoStr)
        else:
            fwupdSelection = getFwupdSelection()
            info_node = rhInterfaceObj.get_info_node_obj() if not fwupdSelection else None
            curNodeStr = info_node.firmware_version_str if info_node else None
            curRTypStr = None
            if fwupdSelection and fwupdSelection['version']:  # node board selected via 'Select Port'
                curRTypStr = fwupdSelection['proctype']
                curNodeStr = fwupdSelection['version'] + ((" (" + curRTypStr + ")") if curRTypStr else "")
            elif curNodeStr:
                tsStr = info_node.firmware_timestamp_str
                if tsStr:
                    curRTypStr = info_node.firmware_proctype_str
                    ptStr = (curRTypStr + ", ") if curRTypStr else ""
                    curNodeStr += " ({}{}: {})".format(ptStr, __("Build timestamp"), tsStr)
            else:
                curNodeStr = "({})".format(__("(unknown)"))
            infoStr += __("Current firmware version: ") + curNodeStr
            if fwRTypStr and curRTypStr and fwRTypStr != curRTypStr:
                infoStr += "<br><br><b>{}</b>: ".format(__("Warning")) + \
                            __("Firmware file processor type ({}) does not match current ({})").\
                            format(fwRTypStr, curRTypStr)
            SOCKET_IO.emit('upd_set_info_text', infoStr)
            SOCKET_IO.emit('upd_enable_update_button')
    except Exception as ex:
        SOCKET_IO.emit('upd_set_info_text', "Error processing firmware file: {}<br><br><br><br>".format(ex))
        logger.exception("Error processing file '{}' in 'check_bpillfw_file()'".format(fileStr))

@SOCKET_IO.on('do_bpillfw_update')
@requires_socketio_auth
@catchLogExceptionsWrapper
def do_bpillfw_update(data):
    srcStr = data['src_file_str']
    if not (srcStr and srcStr.strip()):  # no file given (the loader would otherwise use its default URL)
        logger.info("Node update not started, as no firmware file was specified")
        return
    if Esp32FwupdObj.handles_src(srcStr):
        Esp32FwupdObj.run_update(srcStr, data.get('install_esptool', False))
        return
    portStr = RaceContext.interface.get_fwupd_serial_name()
    if portStr and not getFwupdPortStr():  # update port is set but not present
        logger.info("Node update not started, as serial port '{}' is not present".format(portStr))
        return
    msgStr = __("Performing S32_BPill update, port='{}', file: {}").format(portStr, srcStr)
    logger.info(msgStr)
    SOCKET_IO.emit('upd_messages_init', (msgStr + "\n"))
    stop_background_threads()
    gevent.sleep(0.1)
    try:
        configureFwupdPortIfNone(portStr)
        rhInterfaceObj = RaceContext.interface.get_rh_interface()
        # node board selected on a port not open for nodes is not sent the jump command (it would go to the open nodes)
        if not (getFwupdSelection() and rhInterfaceObj and portStr not in rhInterfaceObj.get_serial_port_names()):
            jump_to_node_bootloader()
        RaceContext.interface.close_fwupd_serial_port()
        s32Logger = logging.getLogger("stm32loader")
        def doS32Log(msgStr):  # send message to update-messages window and log file
            SOCKET_IO.emit('upd_messages_append', msgStr)
            gevent.idle()  # do thread yield to allow display updates
            s32Logger.info(msgStr)
            gevent.idle()  # do thread yield to allow display updates
            log.wait_for_queue_empty()
        stm32loader.set_console_output_fn(doS32Log)
        successFlag = stm32loader.flash_file_to_stm32(portStr, srcStr)
        msgStr = "Node update " + ("succeeded" if successFlag else "failed")
        logger.info(msgStr)
        msgStr = __("Node update") + " " + (__("succeeded") \
                                           if successFlag else __("failed"))
        SOCKET_IO.emit('upd_messages_append', ("\n" + msgStr))
    except:
        logger.exception("Error in 'do_bpillfw_update()'")
    stm32loader.set_console_output_fn(None)
    gevent.sleep(0.2)
    RaceContext.serverstate.set_restart_required(1.0)
    SOCKET_IO.emit('upd_messages_finish')  # show 'Close and Restart' button

@SOCKET_IO.on('set_vrx_node')
@requires_socketio_auth
@catchLogExceptionsWrapper
def set_vrx_node(data):
    vrx_id = data['vrx_id']
    node = data['node']

    if RaceContext.vrx_manager and RaceContext.vrx_manager.isEnabled():
        # TODO: RaceContext.vrx_manager.setDeviceMethod(device_id, method)
        # TODO: RaceContext.vrx_manager.setDevicePilot(device_id, pilot_id)

        RaceContext.vrx_manager.setDeviceSeat(vrx_id, node)

        # vrx_controller.set_seat_number(serial_num=vrx_id, desired_seat_num=node)
        logger.info("Set VRx {0} to node {1}".format(vrx_id, node))
    else:
        logger.error("Can't set VRx {0} to node {1}: Controller unavailable".format(vrx_id, node))

@SOCKET_IO.on('plugin_install')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_plugin_install(data):
    plugin_id = 'unknown'
    try:
        if data['method'] == 'domain':
            plugin_id = data['domain']
            if ('tag' in data):
                RaceContext.plugin_manager.download_plugin(data['domain'], data['tag'])
            else:
                RaceContext.plugin_manager.download_plugin(data['domain'])
        elif data['method'] == 'upload':
            plugin_id = '(uploaded file)'
            RaceContext.plugin_manager.install_from_upload(data['source_data'])
        RaceContext.serverstate.set_restart_required()
        # TODO: update local plugin list & remote status
        RaceContext.rhui.emit_plugin_repo()
        RaceContext.rhui.emit_priority_message(__("Plugin installation succeeded. Please restart."))
        logger.info("Installed plugin {}".format(plugin_id))
    except Exception as ex:
        RaceContext.rhui.emit_priority_message(f'{__("Plugin install failed")}: {__(ex)}')
        logger.info("Failed to install plugin {}".format(plugin_id))

@SOCKET_IO.on('plugin_delete')
@requires_socketio_auth
@catchLogExceptionsWrapper
def on_plugin_delete(data):
    if 'domain' in data and data['domain']:
        try:
            RaceContext.plugin_manager.delete_plugin_dir(data['domain'])
            RaceContext.serverstate.set_restart_required()
            # TODO: update local plugin list
            RaceContext.rhui.emit_priority_message(__("Plugin deletion succeeded. Please restart."))
            logger.info("Removed plugin {}".format(data['domain']))
        except Exception as ex:
            RaceContext.rhui.emit_priority_message(f'{__("Plugin deletion failed")}: {__(ex)}')
            logger.info("Failed to delete plugin {}".format(data['domain']))

@SOCKET_IO.on('datadir_handler')
@requires_socketio_auth
@catchLogExcWithDBWrapper
def on_datadir_handler(data):
    method = data['method']
    if method:
        if method == 'migrate':
            RaceContext.serverstate.do_rhdata_migrate_flag = True
            on_restart_server()
        elif method == 'explicit_program':
            if RHUtils.write_datapath_file(PROGRAM_DIR, PROGRAM_DIR):
                RaceContext.rhui.clear_ui_message('implicit-data-dir')
                RaceContext.rhui.emit_refresh_page()


#
# Program Functions
#

def do_kill_server_via_signal(signum, frame):
    try:
        sig_enum = signal.Signals(signum)
        sig_name = sig_enum.name if sig_enum and hasattr(sig_enum, 'name') else str(signum)
        logger.info("Killing RotorHazard server via signal ('{}')".format(sig_name))
        stop_background_threads()
        SOCKET_IO.stop()   # shut down flask http server
    except Exception as ex:
        print("Exception during 'kill_server_via_signal': {}".format(ex))
        sys.exit(1)

@catchLogExceptionsWrapper
def kill_server_via_signal(signum, frame):
    '''Shutdown this server via signal (like Ctrl-C or process terminate).'''
    gevent.spawn(do_kill_server_via_signal, signum, frame)

def kill_server_via_windows(reason_str):
    '''Shutdown this server because Windows is about to end it.'''
    try:
        logger.info("Killing RotorHazard server ({})".format(reason_str))
        stop_background_threads()
        SOCKET_IO.stop()   # shut down flask http server
    except Exception as ex:
        print("Exception during 'kill_server_via_windows': {}".format(ex))
        sys.exit(1)

def start_windows_exit_handler():
    global WinExitHandlerObj
    try:
        from util.win_exit_handler import WinExitHandler
        WinExitHandlerObj = WinExitHandler(kill_server_via_windows)
        WinExitHandlerObj.start()
    except Exception:
        logger.exception("Error setting up Windows exit handler")

def heartbeat_thread_function():
    '''Emits current rssi data, etc'''
    gevent.sleep(0.010)  # allow time for connection handshake to terminate before emitting data

    while True:
        try:
            node_data = RaceContext.interface.get_heartbeat_json()

            SOCKET_IO.emit('heartbeat', node_data)
            heartbeat_thread_function.iter_tracker += 1

            if RaceContext.serverstate.enable_heartbeat_event:
                Events.trigger(Evt.HEARTBEAT, {
                    'count': heartbeat_thread_function.iter_tracker,
                    'node_data': node_data
                })

            # update displayed IMD rating after freqs changed:
            if heartbeat_thread_function.imdtabler_flag and \
                    (heartbeat_thread_function.iter_tracker % HEARTBEAT_DATA_RATE_FACTOR) == 0:
                heartbeat_thread_function.imdtabler_flag = False
                RaceContext.rhui.emit_imdtabler_rating()

            # emit rest of node data, but less often:
            if (heartbeat_thread_function.iter_tracker % (4*HEARTBEAT_DATA_RATE_FACTOR)) == 0:
                RaceContext.rhui.emit_node_data()

            # emit cluster status less often:
            if (heartbeat_thread_function.iter_tracker % (4*HEARTBEAT_DATA_RATE_FACTOR)) == (2*HEARTBEAT_DATA_RATE_FACTOR):
                RaceContext.rhui.emit_cluster_status()

            # collect vrx lock status
            if (heartbeat_thread_function.iter_tracker % (10*HEARTBEAT_DATA_RATE_FACTOR)) == 0:
                if RaceContext.vrx_manager and RaceContext.vrx_manager.isEnabled():
                    RaceContext.vrx_manager.updateStatus()

            if (heartbeat_thread_function.iter_tracker % (10*HEARTBEAT_DATA_RATE_FACTOR)) == 4:
                # emit display status with offset
                if RaceContext.vrx_manager and RaceContext.vrx_manager.isEnabled():
                    RaceContext.rhui.emit_vrx_list()

            # emit environment data less often:
            if (heartbeat_thread_function.iter_tracker % (20*HEARTBEAT_DATA_RATE_FACTOR)) == 0:
                RaceContext.sensors.update_environmental_data()
                RaceContext.rhui.emit_environmental_data()

            # log environment data occasionally:
            if (heartbeat_thread_function.iter_tracker % (RaceContext.serverconfig.get_item('GENERAL', 'LOG_SENSORS_DATA_RATE')*HEARTBEAT_DATA_RATE_FACTOR)) == 0:
                if RaceContext.sensors.sensors_dict:
                    logger.info("Sensor snapshot:")
                    for name, obj in RaceContext.sensors.sensors_dict.items():
                        logger.info(f"{name}: {obj.getReadings()}")
                RaceContext.rhdata.check_log_db_conns()  # also log status of database connections

            time_now = monotonic()

            # check if configured serial ports became available (e.g. USB node plugged in)
            if time_now > heartbeat_thread_function.last_port_check_time + SERIAL_PORT_CHECK_INTERVAL_SECS:
                heartbeat_thread_function.last_port_check_time = time_now
                gevent.spawn(catchLogExceptionsWrapper(check_serial_ports_appeared))

            # check if connection to a node port was lost (e.g. USB node unplugged) or restored
            if time_now > heartbeat_thread_function.last_lost_check_time + LOST_PORT_CHECK_INTERVAL_SECS:
                heartbeat_thread_function.last_lost_check_time = time_now
                check_lost_serial_ports()

            # check if race is to be started
            if RaceContext.race.scheduled:
                if time_now > RaceContext.race.scheduled_time:
                    RaceContext.race.scheduled = False
                    RaceContext.race.stage(from_scheduler=True)

            # if any comm errors then log them (at defined intervals; faster if debug mode)
            if time_now > heartbeat_thread_function.last_error_rep_time + \
                        (ERROR_REPORT_INTERVAL_SECS if not RaceContext.serverconfig.get_item('GENERAL', 'DEBUG') \
                        else ERROR_REPORT_INTERVAL_SECS/10):
                heartbeat_thread_function.last_error_rep_time = time_now
                rep_str = RaceContext.interface.get_intf_error_report_str()
                if rep_str:
                    logger.info(rep_str)

            gevent.sleep(0.500/HEARTBEAT_DATA_RATE_FACTOR)

        except KeyboardInterrupt:
            logger.info("Heartbeat thread terminated by keyboard interrupt")
            raise
        except SystemExit:
            raise
        except Exception:
            logger.exception('Exception in Heartbeat thread loop')
            gevent.sleep(0.500)

# declare/initialize variables for heartbeat functions
heartbeat_thread_function.iter_tracker = 0
heartbeat_thread_function.imdtabler_flag = False
heartbeat_thread_function.last_error_rep_time = monotonic()
heartbeat_thread_function.last_port_check_time = monotonic()
heartbeat_thread_function.last_lost_check_time = monotonic()
SERIAL_PORT_CHECK_INTERVAL_SECS = 2.0
LOST_PORT_CHECK_INTERVAL_SECS = 1.0
LOST_PORT_WARN_SECS = 3.0  # time a node port is lost before warning and displaying zero RSSI

@catchLogExceptionsWrapper
def clock_check_thread_function():
    ''' Monitor system clock and adjust 'program_start_epoch_time' if significant jump detected.
        (This can happen if NTP synchronization occurs after server starts up.) '''
    try:
        while True:
            gevent.sleep(10)
            if RaceContext.race.any_races_started:  # stop monitoring after any race started
                break
            epoch_now = int((RHTimeFns.getUtcDateTimeNow() - EPOCH_START).total_seconds() * 1000)
            diff_ms = epoch_now - RaceContext.serverstate.monotonic_to_epoch_millis(monotonic())
            if abs(diff_ms) > 30000:
                _epoch1 = (RHTimeFns.getUtcDateTimeNow() - EPOCH_START).total_seconds()
                time_now = monotonic()
                # do average of before and after to exact timing match
                _epoch2 = (RHTimeFns.getUtcDateTimeNow() - EPOCH_START).total_seconds()
                # current time, in milliseconds since 1970-01-01
                epoch_now = int((_epoch1 + _epoch2) * 500.0 + 0.5)   # *1000/2.0
                diff_ms = epoch_now - RaceContext.serverstate.monotonic_to_epoch_millis(time_now)
                RaceContext.serverstate.program_start_epoch_time += diff_ms
                RaceContext.serverstate.mtonic_to_epoch_millis_offset = RaceContext.serverstate.program_start_epoch_time - \
                                                                        1000.0*RaceContext.serverstate.program_start_mtonic
                logger.info("Adjusting 'program_start_epoch_time' for shift in system clock ({:.1f} secs) to: {:.0f}, time={}".\
                            format(diff_ms/1000, RaceContext.serverstate.program_start_epoch_time, \
                                   RHTimeFns.epochMsToFormattedStr(RaceContext.serverstate.program_start_epoch_time)))
                # update values that will be reported if running as cluster timer
                if RaceContext.cluster.has_joined_cluster():
                    logger.debug("Emitting 'join_cluster_response' message with updated 'prog_start_epoch'")
                    RaceContext.cluster.emit_join_cluster_response(SOCKET_IO, RaceContext.serverstate.info_dict)
    except KeyboardInterrupt:
        logger.info("clock_check_thread terminated by keyboard interrupt")
        raise
    except SystemExit:
        raise
    except Exception:
        logger.exception('Exception in clock_check_thread')

def ms_from_race_start():
    '''Return milliseconds since race start.'''
    delta_time = monotonic() - RaceContext.race.start_time_monotonic
    milli_sec = delta_time * 1000.0
    return milli_sec

def ms_to_race_start():
    '''Return milliseconds since race start.'''
    if RaceContext.race.scheduled:
        delta_time = monotonic() - RaceContext.race.scheduled_time
        milli_sec = delta_time * 1000.0
        return milli_sec
    else:
        return None

def ms_from_program_start():
    '''Returns the elapsed milliseconds since the start of the program.'''
    delta_time = monotonic() - RaceContext.serverstate.program_start_mtonic
    milli_sec = delta_time * 1000.0
    return milli_sec

def pass_record_callback(node, lap_timestamp_absolute, source, **kwargs):
    RaceContext.race.pass_invoke_func_queue_obj.put(RaceContext.race.add_lap, node, lap_timestamp_absolute, source, **kwargs)

@catchLogExcWithDBWrapper
def new_enter_or_exit_at_callback(node, is_enter_at_flag):
    gevent.sleep(0.025)  # delay to avoid potential I/O error
    if is_enter_at_flag:
        logger.info('Finished capture of enter-at level for node {0}, level={1}, count={2}'.format(node.index+1, node.enter_at_level, node.cap_enter_at_count))
        RaceContext.calibration.set_enter_at_level(node.index, node.enter_at_level)
        RaceContext.rhui.emit_enter_at_level(node)
    else:
        logger.info('Finished capture of exit-at level for node {0}, level={1}, count={2}'.format(node.index+1, node.exit_at_level, node.cap_exit_at_count))
        RaceContext.calibration.set_exit_at_level(node.index, node.exit_at_level)
        RaceContext.rhui.emit_exit_at_level(node)

@catchLogExcWithDBWrapper
def node_crossing_callback(node):
    RaceContext.rhui.emit_node_crossing_change(node)
    # handle LED gate-status indicators:

    if RaceContext.race.race_status == RaceStatus.RACING:  # if race is in progress
        # if pilot assigned to node and first crossing is complete
        if RaceContext.race.format is RaceContext.serverstate.secondary_race_format or (
            node.current_pilot_id != RHUtils.PILOT_ID_NONE and node.first_cross_flag):
            # first crossing has happened; if 'enter' then show indicator,
            #  if first event is 'exit' then ignore (because will be end of first crossing)
            if node.crossing_flag:
                Events.trigger(Evt.CROSSING_ENTER, {
                    'nodeIndex': node.index,
                    'color': RaceContext.race.get_seat_color(node.index)
                    })
                node.show_crossing_flag = True
            else:
                if node.show_crossing_flag:
                    Events.trigger(Evt.CROSSING_EXIT, {
                        'nodeIndex': node.index,
                        'color': RaceContext.race.get_seat_color(node.index)
                        })
                else:
                    node.show_crossing_flag = True

def default_frequencies():
    '''Set node frequencies, R1367 for 4, IMD6C+ for 5+.'''
    if RaceContext.race.num_nodes < 5:
        freqs = {
            'b': ['R', 'R', 'R', 'R', None, None, None, None],
            'c': [1, 3, 6, 7, None, None, None, None],
            'f': [5658, 5732, 5843, 5880, RHUtils.FREQUENCY_ID_NONE, RHUtils.FREQUENCY_ID_NONE, RHUtils.FREQUENCY_ID_NONE, RHUtils.FREQUENCY_ID_NONE]
        }
    else:
        freqs = {
            'b': ['R', 'R', 'F', 'F', 'R', 'R', None, None],
            'c': [1, 2, 2, 4, 7, 8, None, None],
            'f': [5658, 5695, 5760, 5800, 5880, 5917, RHUtils.FREQUENCY_ID_NONE, RHUtils.FREQUENCY_ID_NONE]
        }

        while RaceContext.race.num_nodes > len(freqs['f']):
            freqs['b'].append(None)
            freqs['c'].append(None)
            freqs['f'].append(RHUtils.FREQUENCY_ID_NONE)

    return freqs

def assign_frequencies():
    '''Assign frequencies to nodes'''
    profile = RaceContext.race.profile
    freqs = json.loads(profile.frequencies)

    for idx in range(RaceContext.race.num_nodes):
        RaceContext.interface.set_frequency(idx, freqs["f"][idx], freqs["b"][idx], freqs["c"][idx])
        RaceContext.race.clear_results()
        Events.trigger(Evt.FREQUENCY_SET, {
            'nodeIndex': idx,
            'frequency': freqs["f"][idx],
            'band': freqs["b"][idx],
            'channel': freqs["c"][idx]
            })

        logger.info('Frequency set: Node {0} B:{1} Ch:{2} Freq:{3}'.format(idx+1, freqs["b"][idx], freqs["c"][idx], freqs["f"][idx]))

def db_init(nofill=False):
    '''Initialize database.'''
    RaceContext.rhdata.db_init(nofill)
    RaceContext.race.reset_current_laps()
    RaceContext.race.format = RaceContext.rhdata.get_first_raceFormat()
    RaceContext.rhui.emit_current_laps()
    assign_frequencies()
    Events.trigger(Evt.DATABASE_INITIALIZE)
    logger.info('Database initialized')

def db_reset():
    '''Resets database.'''
    RaceContext.rhdata.reset_all()
    RaceContext.race.reset_current_laps()
    RaceContext.race.format = RaceContext.rhdata.get_first_raceFormat()
    RaceContext.rhui.emit_current_laps()
    assign_frequencies()
    logger.info('Database reset')

def expand_heats():
    ''' ensure loaded data includes enough slots for current nodes '''
    for heat in RaceContext.rhdata.get_heats():
        heatNodes = RaceContext.rhdata.get_heatNodes_by_heat(heat.id)
        while len(heatNodes) < RaceContext.race.num_nodes:
            heatNodes = RaceContext.rhdata.get_heatNodes_by_heat(heat.id)
            RaceContext.rhdata.add_heatNode(heat.id, None)

def init_race_state():
    expand_heats()

    # Send profile values to nodes
    on_set_profile({'profile': RaceContext.race.profile.id}, False)

    # Init laps
    RaceContext.race.reset_current_laps()

    # Set current heat
    RaceContext.race.set_heat(RaceContext.rhdata.get_initial_heat_id(), force=True)

    # Normalize results caches
    RaceContext.pagecache.set_valid(False)

def init_interface_state(startup=False):
    # Cancel current race
    if startup:
        RaceContext.race.race_status = RaceStatus.READY # Go back to ready state
        RaceContext.interface.set_race_status(RaceStatus.READY)
        Events.trigger(Evt.LAPS_CLEAR)
        RaceContext.race.timer_running = False # indicate race timer not running
        RaceContext.race.scheduled = False # also stop any deferred start
        SOCKET_IO.emit('stop_timer')
    else:
        on_discard_laps()
    # Reset laps display
    RaceContext.race.reset_current_laps()

@catchLogExceptionsWrapper
def init_LED_effects():
    # start with defaults
    effects = {
        Evt.RACE_STAGE: "stripColor2_1",
        Evt.RACE_START: "stripColorSolid",
        Evt.RACE_FINISH: "stripColor4_4",
        Evt.RACE_STOP: "stripColorSolid",
        Evt.LAPS_CLEAR: "clear",
        Evt.CROSSING_ENTER: "stripSparkle",
        Evt.CROSSING_EXIT: "none",
        Evt.RACE_LAP_RECORDED: "none",
        Evt.RACE_WIN: "none",
        Evt.MESSAGE_STANDARD: "none",
        Evt.MESSAGE_INTERRUPT: "none",
        Evt.STARTUP: "rainbowCycle",
        Evt.SHUTDOWN: "clear",
        LEDEvent.IDLE_DONE: "clear",
        LEDEvent.IDLE_READY: "clear",
        LEDEvent.IDLE_RACING: "clear",
    }
    if "bitmapRHLogo" in RaceContext.led_manager.getRegisteredEffects() and RaceContext.serverconfig.get_item('LED', 'LED_ROWS') > 1:
        effects[Evt.STARTUP] = "bitmapRHLogo"
        effects[Evt.RACE_STAGE] = "bitmapOrangeEllipsis"
        effects[Evt.RACE_START] = "bitmapGreenArrow"
        effects[Evt.RACE_FINISH] = "bitmapCheckerboard"
        effects[Evt.RACE_STOP] = "bitmapRedX"

    # update with DB values (if any)
    effect_opt = RaceContext.serverconfig.get_item('LED', 'ledEffects')
    if effect_opt:
        effects.update(json.loads(effect_opt))
    # set effects
    RaceContext.led_manager.setEventEffect("manualColor", "stripColor")
    for item in effects:
        RaceContext.led_manager.setEventEffect(item, effects[item])


def determineHostAddress(maxRetrySecs=10):
    ''' Determines local host IP address.  Will wait and retry to get valid IP, in
        case system is starting up and needs time to connect to network and DHCP. '''
    global Server_ipaddress_str
    if Server_ipaddress_str:
        return Server_ipaddress_str  # if previously determined then return value
    sTime = monotonic()
    while True:
        try:
            ipAddrStr = RHUtils.getLocalIPAddress()
            if ipAddrStr and ipAddrStr != "127.0.0.1":  # don't accept default-localhost IP
                Server_ipaddress_str = ipAddrStr
                break
            logger.debug("Querying of host IP address returned " + ipAddrStr)
        except Exception as ex:
            logger.debug("Error querying host IP address: " + str(ex))
        if monotonic() > sTime + maxRetrySecs:
            ipAddrStr = "0.0.0.0"
            logger.warning("Unable to determine IP address for host machine")
            break
        gevent.sleep(1)
    try:
        hNameStr = socket.gethostname()
    except Exception as ex:
        logger.info("Error querying hostname: " + str(ex))
        hNameStr = "UNKNOWN"
    logger.info("Host machine is '{0}' at {1}".format(hNameStr, ipAddrStr))
    return ipAddrStr

def jump_to_node_bootloader():
    try:
        RaceContext.interface.jump_to_bootloader()
    except Exception:
        logger.error("Error executing jump to node bootloader")

def shutdown_button_thread_fn():
    try:
        logger.debug("Started shutdown-button-handler thread")
        idleCntr = 0
        while True:
            gevent.sleep(0.050)
            if not ShutdownButtonInputHandler.isEnabled():  # if button handler disabled
                break                                       #  then exit thread
            # poll button input and invoke callbacks
            bStatFlg = ShutdownButtonInputHandler.pollProcessInput(monotonic())
            # while background thread not started and button not pressed
            #  send periodic server-idle messages to node
            if (HEARTBEAT_THREAD is None) and BACKGROUND_THREADS_ENABLED and RaceContext.interface:
                idleCntr += 1
                if idleCntr >= 74:
                    if idleCntr >= 80:
                        idleCntr = 0    # show pattern on node LED via messages
                    if (not bStatFlg) and (idleCntr % 2 == 0):
                        RaceContext.interface.send_server_idle_message()
    except KeyboardInterrupt:
        logger.info("shutdown_button_thread_fn terminated by keyboard interrupt")
        raise
    except SystemExit:
        raise
    except Exception:
        logger.exception("Exception error in 'shutdown_button_thread_fn()'")
    logger.debug("Exited shutdown-button-handler thread")

def start_shutdown_button_thread():
    if ShutdownButtonInputHandler and not ShutdownButtonInputHandler.isEnabled():
        ShutdownButtonInputHandler.setEnabled(True)
        gevent.spawn(shutdown_button_thread_fn)

def stop_shutdown_button_thread():
    if ShutdownButtonInputHandler:
        ShutdownButtonInputHandler.setEnabled(False)

def shutdown_button_pressed():
    logger.debug("Detected shutdown button pressed")
    RaceContext.interface.send_shutdown_button_state(1)

def shutdown_button_released(longPressReachedFlag):
    logger.debug("Detected shutdown button released, longPressReachedFlag={}".\
                format(longPressReachedFlag))
    if not longPressReachedFlag:
        RaceContext.interface.send_shutdown_button_state(0)

def shutdown_button_long_press():
    logger.info("Detected shutdown button long press; performing shutdown now")
    result = on_shutdown_pi()
    if result:  # shutdown failed
        logger.error("Shutdown via button failed: {}".format(result['error']))
        RaceContext.interface.send_shutdown_button_state(0)  # stop button-pressed flashing of node LED

def _do_init_rh_interface():
    # configured serial ports present before the interface opens them
    present_before_ports = set(port for port in (RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or []) \
                               if SerialPortInfo.is_url_port(port) or SerialPortInfo.port_present(port))
    _do_init_rh_interface.late_ports = set()
    try:
        rh_interface_name = os.environ.get('RH_INTERFACE', 'RH') + "Interface"
        try:
            logger.debug("Initializing interface module: " + rh_interface_name)
            interfaceModule = importlib.import_module(rh_interface_name)
            RaceContext.interface.add_interface(interfaceModule.get_hardware_interface(config=RaceContext.serverconfig, \
                                            isS32BPillFlag=RHUtils.is_S32_BPill_board(), **HardwareHelpers), InterfaceType.RH)
            # if no nodes detected, system is RPi, not S32_BPill, and no serial port configured
            #  then check if problem is 'smbus2' or 'gevent' lib not installed
            if RaceContext.interface and ((not RaceContext.interface.nodes) or len(RaceContext.interface.nodes) <= 0) and \
                        RHUtils.is_sys_raspberry_pi() and (not RHUtils.is_S32_BPill_board()) and \
                        ((not RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS')) or len(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS')) <= 0):
                try:
                    importlib.import_module('smbus2')
                    importlib.import_module('gevent')
                except ImportError:
                    logger.warning("Unable to import libraries for I2C nodes; try:  " +\
                                   "pip install --upgrade --no-cache-dir -r requirements.txt")
                    RaceContext.rhui.set_ui_message(
                        'i2c',
                        __("Unable to import libraries for I2C nodes. Try: <code>pip install --upgrade --no-cache-dir -r requirements.txt</code>"),
                        header='Warning',
                        subclass='no-library'
                        )
                RaceContext.race.num_nodes = 0
                return True
        except (ImportError, RuntimeError, IOError) as ex:
            logger.warning('Unable to initialize nodes via ' + rh_interface_name + ':  ' + str(ex))

        if RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS'):
            try:
                importlib.import_module('serial')
                if RaceContext.interface:
                    if not (getattr(RaceContext.interface,
                                    "get_info_node_obj") and RaceContext.interface.get_info_node_obj()):
                        serial_ports = RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS')
                        logger.info("Unable to initialize serial node(s): {0}".format(serial_ports))
                        missing_ports = check_missing_serial_ports(serial_ports)
                        present_ports = [port for port in serial_ports if port not in missing_ports]
                        # ports that appeared after the interface tried to open them are opened by the periodic check
                        late_ports = [port for port in present_ports if port not in present_before_ports]
                        if late_ports:
                            logger.info("Serial port(s) {} appeared during startup; will try to open".format(late_ports))
                            _do_init_rh_interface.late_ports = set(late_ports)
                            present_ports = [port for port in present_ports if port not in late_ports]
                        if present_ports:
                            logger.info("If a node board is connected, its processor may need to be flash-updated")
                        # enter serial port name so it's available for node firmware update
                        if getattr(RaceContext.interface, "set_mock_fwupd_serial_obj"):
                            denied_msgs = [msg for msg in (getPortAccessDeniedMsg(port) for port in present_ports) if msg]
                            esp32Port, assumedFlag = (None, False) if denied_msgs else \
                                                     Esp32Fwupd.find_module_port(present_ports)
                            if not present_ports:  # (warning for missing ports already shown)
                                RaceContext.interface.set_mock_fwupd_serial_obj(serial_ports[0])
                            elif denied_msgs:  # configured port that the server process lacks permission to open
                                logger.warning(denied_msgs[0])
                                RaceContext.rhui.set_ui_message('stm32', \
                                               __("Server is unable to communicate with node processor") + ". " + \
                                               denied_msgs[0], header='Warning', subclass='no-comms')
                            elif esp32Port:  # ESP32 module (without timer firmware) on configured port
                                RaceContext.interface.set_mock_fwupd_serial_obj(esp32Port)
                                setFwupdSelection(esp32Port, FWUPD_TYPE_ESP32)
                                logger.info("ESP32 module {} on serial port '{}'; it may need to be flash-updated".\
                                            format(("assumed (not an S32_BPill board)" if assumedFlag else "found"), \
                                                   esp32Port))
                                RaceContext.rhui.set_ui_message('stm32', \
                                               __("Server is unable to communicate with node processor") + ". " + \
                                               (__("If an ESP32 module is connected, you may") if assumedFlag else \
                                                __("An ESP32 module was detected; you may")) + \
                                               " <a href=\"/updatenodes\">" + __("flash-update") + "</a> " + \
                                               __("it with timer firmware."), \
                                               header='Warning', subclass='no-comms')
                            else:
                                RaceContext.interface.set_mock_fwupd_serial_obj(present_ports[0])
                                RaceContext.rhui.set_ui_message('stm32', \
                                               __("Server is unable to communicate with node processor") + ". " + \
                                               __("If a node board is connected, you may attempt to") + \
                                               " <a href=\"/updatenodes\">" + __("flash-update") + "</a> " + \
                                               __("its processor."), \
                                               header='Warning', subclass='no-comms')
                    else:  # nodes found; log configured ports where none were found
                        rhInterfaceObj = RaceContext.interface.get_rh_interface()
                        nodePortNames = rhInterfaceObj.get_serial_port_names() if rhInterfaceObj else set()
                        missing_ports = check_missing_serial_ports(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS'))
                        for portStr in RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS'):
                            if portStr not in nodePortNames and portStr not in missing_ports:
                                logger.error("No serial node found at configured port '{}'".format(portStr))
                else:
                    logger.info("Unable to initialize specified serial node(s): {0}".format(
                        RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS')))
                    return False  # unable to open serial port
            except ImportError:
                logger.info("Unable to import library for serial node(s) - is 'pyserial' installed?")
                return False

        num_mocks = RaceContext.serverstate.get_num_mock_nodes()

        if num_mocks > 0:
            interfaceModule = importlib.import_module('MockInterface')
            RaceContext.interface.add_interface(interfaceModule.get_hardware_interface(config=RaceContext.serverconfig, num_nodes=num_mocks, **HardwareHelpers), InterfaceType.MOCK,
                {
                    'api_level': NODE_API_BEST,
                    'num_nodes': num_mocks
                })
            # set_ui_message(
            #     'mock',
            #     __("Server is using simulated (mock) nodes"),
            #     header='Notice',
            #     subclass='in-use'
            #     )


        RaceContext.race.num_nodes = len(RaceContext.interface.nodes)  # save number of nodes found
        return True
    except:
        logger.exception("Error initializing RH interface")
        return False

# returns "add nodes" message text, with a link that opens the 'Select Nodes' popup
def addNodesMsgStr():
    return __("add nodes using the") + " <a href=\"#\" class=\"select-nodes-link\">" + __("Select Nodes") + "</a> " + __("function")

def apply_mock_nodes_change(skip_sid=None):
    '''Adds or removes mock nodes to match the mock-node count, without a restart; returns the number of mock nodes.
       Other pages are refreshed to show the change, except the client with the session id 'skip_sid' (if given).'''
    target_count = RaceContext.serverstate.get_num_mock_nodes()
    mock_interface = RaceContext.interface.get_mock_interface()
    current_count = len(mock_interface.nodes) if mock_interface else 0
    if target_count == current_count:
        return current_count
    with RaceContext.rhdata.get_db_session_handle():
        new_nodes, removed_nodes = RaceContext.interface.set_mock_node_count(target_count, NODE_API_BEST, \
            lambda: importlib.import_module('MockInterface').get_hardware_interface( \
                config=RaceContext.serverconfig, num_nodes=0, **HardwareHelpers))
        apply_nodes_change(removed_nodes, new_nodes)
    logger.info("Mock nodes changed from {} to {}; number of nodes now {}".format( \
                current_count, target_count, RaceContext.race.num_nodes))
    RaceContext.rhui.emit_refresh_page(skip_sid=skip_sid)
    return target_count

def apply_nodes_change(removed_nodes, new_nodes, update_messages_fn=None):
    '''Updates the seats, race state and server info after nodes were added or removed at runtime (call within a
       database session); 'update_messages_fn' is called once the number of nodes is updated'''
    RaceContext.interface.add_callbacks()
    RaceContext.interface.reindex_nodes()
    RaceContext.race.num_nodes = len(RaceContext.interface.nodes)
    if update_messages_fn:
        update_messages_fn()
    if RaceContext.race.num_nodes > 0:
        RaceContext.rhui.clear_ui_message('node')
    elif not (RaceContext.rhui.is_ui_message_set('stm32') or RaceContext.rhui.is_ui_message_set('node-port')):
        RaceContext.rhui.set_ui_message('node', noNodesFoundMsgStr(), header='Warning', subclass='none')
    init_race_state()
    RaceContext.race.updateSeatColors()
    if BACKGROUND_THREADS_ENABLED:
        RaceContext.interface.start()
    buildServerInfo()
    RHAPI.server_info = RaceContext.serverstate.info_dict
    Events.trigger(Evt.NODES_CHANGE, {
        'num_nodes': RaceContext.race.num_nodes,
        'added': len(new_nodes),
        'removed': len(removed_nodes),
        })

# returns the "no receiver nodes found" UI message, with a link that opens the 'Select Nodes' popup
def noNodesFoundMsgStr():
    return __("No receiver nodes found") + "; " + addNodesMsgStr()

# returns which of the given node ports were lost, or have no node and are not present (a network port with no node
#  is not present); the port of an S32_BPill (on-board UART) is only included if lost
def get_missing_serial_ports(ports, wait_secs=0):
    s32_flag = RHUtils.is_S32_BPill_board()
    rh_interface = RaceContext.interface.get_rh_interface()
    open_ports = rh_interface.get_serial_port_names() if hasattr(rh_interface, 'get_serial_port_names') else set()
    return [port for port in ports if port in check_lost_serial_ports.warned_ports or (port not in open_ports and \
            (SerialPortInfo.is_url_port(port) or \
             not ((s32_flag and SerialPortInfo.is_onboard_uart_port(port)) or SerialPortInfo.port_present(port, wait_secs))))]

# sets or clears the missing-port UI message (with a link that opens the 'Remove Port' popup if there are nodes not on
#  the missing ports, or the 'Select Nodes' link if not)
def set_missing_ports_message(missing_ports):
    set_missing_ports_message.ports = missing_ports
    if missing_ports:
        msg_str = __("Port {0} cannot be accessed and may need to be reconnected") if len(missing_ports) == 1 else \
                  __("Ports {0} cannot be accessed and may need to be reconnected")
        msg_str = msg_str.replace('{0}', ', '.join(missing_ports))
        if RaceContext.race.num_nodes > 0 and any(getattr(getattr(node, 'serial', None), 'port', None) not in missing_ports \
                                                  for node in RaceContext.interface.nodes):
            msg_str += ', {} <a href="#" class="remove-ports-link" data-ports="{}">{}</a>'.format(__("or you can"), \
                        html.escape(json.dumps(missing_ports)), __("Remove Port") if len(missing_ports) == 1 else __("Remove Ports"))
        else:
            msg_str += ', ' + __("or you may") + ' ' + addNodesMsgStr()
        RaceContext.rhui.set_ui_message('node-port', msg_str, header='Warning', subclass='missing')
    else:
        RaceContext.rhui.clear_ui_message('node-port')

set_missing_ports_message.ports = []

# logs and shows a warning for the configured node ports that are missing at startup; returns the missing ports
def check_missing_serial_ports(ports):
    missing_ports = get_missing_serial_ports(ports, ESP32_PORT_WAIT_SECS)
    for port in missing_ports:
        logger.warning("Node port '{}' cannot be accessed and may need to be reconnected".format(port))
    set_missing_ports_message(missing_ports)
    return missing_ports

# updates the missing-port UI message (if shown, or if 'set_flag') after the ports change
def update_missing_ports_message(ports, set_flag=False):
    if not (set_flag or RaceContext.rhui.is_ui_message_set('node-port')):
        return
    missing_ports = get_missing_serial_ports(ports)
    set_missing_ports_message(missing_ports)
    if (not missing_ports) and RaceContext.race.num_nodes == 0 and not RaceContext.rhui.is_ui_message_set('stm32'):
        RaceContext.rhui.set_ui_message('node', noNodesFoundMsgStr(), header='Warning', subclass='none')
    SOCKET_IO.emit('update_server_messages', RaceContext.rhui.get_ui_server_messages_str())

# returns text for the seats of the nodes on the given port, such as " (seats 1-8)" (blank if none)
def get_port_seats_str(rh_interface, port):
    seats = sorted(node.index + 1 for node in rh_interface.nodes if \
                   getattr(getattr(node, 'serial', None), 'port', None) == port)
    if not seats:
        return ''
    if len(seats) > 2 and seats[-1] - seats[0] == len(seats) - 1:
        seats_str = '{}-{}'.format(seats[0], seats[-1])
    else:
        seats_str = ', '.join(str(seat) for seat in seats)
    return ' ({} {})'.format(__("seat") if len(seats) == 1 else __("seats"), seats_str)

def check_lost_serial_ports():
    '''Warns when the connection to a node port is lost (e.g. USB node unplugged) and notifies when it is restored'''
    rh_interface = RaceContext.interface.get_rh_interface()
    if not hasattr(rh_interface, 'get_open_serial_ports'):
        return
    lost_times = check_lost_serial_ports.lost_times
    warned_ports = check_lost_serial_ports.warned_ports
    port_status = rh_interface.get_open_serial_ports()
    now = monotonic()
    messages = []
    changed_flag = False
    for port in list(lost_times):  # ports removed or reconnected
        if port_status.get(port, True):
            if port in warned_ports and port in port_status and not rh_interface.is_port_restored(port):
                continue  # reconnected, but node settings not yet restored
            lost_times.pop(port)
            if port in warned_ports:
                warned_ports.discard(port)
                changed_flag = True
                if port in port_status:
                    logger.info("Node port '{}' reconnected".format(port))
                    messages.append(__("Node port '{}' reconnected").format(port))
                    SOCKET_IO.emit('node_port_reconnected', {'port': port})
    for port, connected in port_status.items():
        if connected or port in warned_ports:
            continue
        if now - lost_times.setdefault(port, now) >= LOST_PORT_WARN_SECS:
            warned_ports.add(port)
            changed_flag = True
            seats_str = get_port_seats_str(rh_interface, port)
            logger.warning("Lost connection to node port '{}'{}; it may need to be reconnected".format(port, seats_str))
            messages.append(__("Lost connection to node port '{0}'{1}; it may need to be reconnected").format(port, seats_str))
    if changed_flag:
        rh_interface.set_lost_ports(warned_ports)  # nodes on lost ports are displayed with zero RSSI
        update_missing_ports_message(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or [], True)
    for message in messages:  # (sent only to browsers; no message event is triggered)
        SOCKET_IO.emit('priority_message', {'message': message, 'interrupt': False, 'admin_only': True})

check_lost_serial_ports.lost_times = {}  # port -> time it was first seen as lost
check_lost_serial_ports.warned_ports = set()  # lost ports that were warned about

# expects the interfaces already cleared, as done at the start of 'rh_program_initialize()'
def initialize_rh_interface():
    if not _do_init_rh_interface():
        return False
    if RaceContext.rhui.is_ui_message_set('node-port'):
        set_missing_ports_message(set_missing_ports_message.ports)  # update for number of nodes
    if RaceContext.race.num_nodes == 0:
        logger.warning('*** WARNING: NO RECEIVER NODES FOUND ***')
        # (not shown with the "unable to communicate with node processor" or missing-port warning)
        if not (RaceContext.rhui.is_ui_message_set('stm32') or RaceContext.rhui.is_ui_message_set('node-port')):
            RaceContext.rhui.set_ui_message(
                'node',
                noNodesFoundMsgStr(),
                header='Warning',
                subclass='none'
                )
    RaceContext.interface.pass_record_callback = pass_record_callback
    RaceContext.interface.new_enter_or_exit_at_callback = new_enter_or_exit_at_callback
    RaceContext.interface.node_crossing_callback = node_crossing_callback
    RaceContext.interface.add_callbacks()
    RaceContext.interface.reindex_nodes()
    # ports that exist but yielded no node at startup are not tried again by the periodic check
    #  (except network ports, which are tried again whenever a node answers there)
    try:
        check_serial_ports_appeared.seen_present = (present_unopened_serial_ports(False) or set()) - \
                                                   getattr(_do_init_rh_interface, 'late_ports', set())
    except Exception:
        logger.exception("Error checking for unopened serial ports")
    return True

import gevent.lock
SERIAL_PORTS_LOCK = gevent.lock.RLock()  # serializes opening/closing of serial ports at runtime

def check_serial_ports_appeared():
    '''Opens configured serial ports that were not available so far once they appear
       (e.g. USB node plugged in after server start); a port that appears but yields
       no node is not tried again until it disappears and reappears (a network port
       is tried again whenever a node answers there)'''
    if RaceContext.race.race_status != RaceStatus.READY or not SERIAL_PORTS_LOCK.acquire(blocking=False):
        return
    try:
        present = present_unopened_serial_ports()
        if present is None:
            return
        configured = list(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or [])
        # port of ESP32 module (without timer firmware) selected for update is not opened as a node port, as
        #  opening it resets the module, unless it is reconnected (absent for a while, as a module without
        #  firmware keeps restarting) with no restart pending after an update
        fwupdSelection = getFwupdSelection()
        esp32_fwupd_port = fwupdSelection['port'] if fwupdSelection and fwupdSelection['type'] == FWUPD_TYPE_ESP32 \
                                                     and not fwupdSelection['version'] else None
        time_now = monotonic()
        if esp32_fwupd_port in present and esp32_fwupd_port not in check_serial_ports_appeared.seen_present and \
                time_now - check_serial_ports_appeared.seen_times.get(esp32_fwupd_port, 0) >= ESP32_RECONNECT_SECS and \
                not RaceContext.serverstate.restart_required:
            logger.info("Serial port '{}' of ESP32 module selected for update was reconnected".format(esp32_fwupd_port))
            esp32_fwupd_port = None
        for port in present:
            check_serial_ports_appeared.seen_times[port] = time_now
        appeared = [port for port in configured if port in present and \
                    port not in check_serial_ports_appeared.seen_present and port != esp32_fwupd_port]
        check_serial_ports_appeared.seen_present = present
        if appeared:
            logger.info("Serial port(s) {} became available; trying to open".format(appeared))
            apply_serial_ports_change([port for port in configured if port not in appeared], configured)
            if fwupdSelection and fwupdSelection['port'] in appeared and \
                    fwupdSelection['port'] in RaceContext.interface.get_rh_interface().get_serial_port_names():
                clearFwupdSelection()  # (port opened as a node port)
    finally:
        SERIAL_PORTS_LOCK.release()

check_serial_ports_appeared.seen_present = set()
check_serial_ports_appeared.seen_times = {}  # port -> time it was last seen present (and not open)
ESP32_RECONNECT_SECS = 5.0  # time an ESP32 port selected for update is absent before being seen as reconnected

def present_unopened_serial_ports(include_url_ports=True):
    '''Returns the configured serial ports that exist but are not open (None if there is no RH interface)'''
    rh_interface = RaceContext.interface.get_rh_interface()
    if not rh_interface or not hasattr(rh_interface, 'get_serial_port_names'):
        return None
    open_ports = rh_interface.get_serial_port_names()
    return set(port for port in (RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') or []) \
               if port not in open_ports and (include_url_ports or not SerialPortInfo.is_url_port(port)) and \
               SerialPortInfo.port_present(port))

def apply_serial_ports_change(old_ports, new_ports):
    '''Opens added and closes removed serial ports without a server restart; returns a dict with
       'restart' (True if restart is still needed), 'attempted' (added ports that were tried),
       'failed' (attempted ports that yielded no node) and 'esp32_ports' (failed ports on ESP32 modules)'''
    old_ports = list(old_ports or [])
    new_ports = list(new_ports or [])
    configured_ports = new_ports
    rh_interface = RaceContext.interface.get_rh_interface()
    if not rh_interface or not hasattr(rh_interface, 'add_serial_ports'):
        return {'restart': old_ports != new_ports, 'attempted': [], 'failed': []}
    open_ports = rh_interface.get_serial_port_names()
    removed_ports = [port for port in old_ports if port not in new_ports and port in open_ports]
    added_ports = [port for port in new_ports if port not in old_ports and port not in open_ports]
    # an added port naming the same device as an open port (e.g. "/dev/serial0" for "/dev/ttyAMA0") is not opened
    open_keys = set(SerialPortInfo._norm_key(port) for port in open_ports if port not in removed_ports)
    dup_ports = [port for port in added_ports if SerialPortInfo._norm_key(port) in open_keys]
    if dup_ports:
        logger.warning("Serial port(s) {} not opened, as the same device is already in use".format(dup_ports))
        added_ports = [port for port in added_ports if port not in dup_ports]
        check_serial_ports_appeared.seen_present.update(dup_ports)
    if not removed_ports and not added_ports:
        update_missing_ports_message(new_ports)
        return {'restart': False, 'attempted': dup_ports, 'failed': dup_ports}
    if RaceContext.race.race_status != RaceStatus.READY:
        logger.info("Race in progress or unsaved; serial port changes will be applied after restart")
        return {'restart': True, 'attempted': [], 'failed': []}
    RaceContext.band_scanner.release_ports(added_ports)
    removed_nodes = rh_interface.remove_serial_ports(removed_ports) if removed_ports else []
    new_nodes = rh_interface.add_serial_ports(added_ports) if added_ports else []
    # nodes on newly opened ports take the seats of nodes whose serial port was lost (e.g. node moved to another USB socket);
    #  a lost network port keeps its seats, as its address says which node it is
    replaced = []  # (lost port, its nodes, new nodes in their seats)
    if new_nodes:
        lost_ports = []
        for node in RaceContext.interface.nodes:  # (seat order)
            serial_obj = getattr(node, 'serial', None)
            if node in rh_interface.nodes and serial_obj is not None and getattr(serial_obj, 'rh_reopen_pending', False) and \
                    not getattr(serial_obj, 'rh_removed', False) and serial_obj.port not in lost_ports and \
                    not SerialPortInfo.is_url_port(serial_obj.port):
                lost_ports.append(serial_obj.port)
        new_ports = []
        for node in new_nodes:
            if node.serial.port not in new_ports:
                new_ports.append(node.serial.port)
        for lost_port, new_port in zip(lost_ports, new_ports):
            replaced.append((lost_port, [node for node in rh_interface.nodes if \
                                         getattr(getattr(node, 'serial', None), 'port', None) == lost_port],
                             [node for node in new_nodes if node.serial.port == new_port]))
        if replaced:
            rh_interface.remove_serial_ports([lost_port for lost_port, _, _ in replaced])
    # (an added port that yielded no node is not reported as missing)
    configured_ports = [port for port in configured_ports if port not in added_ports or port in rh_interface.get_serial_port_names()]
    update_missing_ports_message(configured_ports)
    if removed_nodes or new_nodes:
        with RaceContext.rhdata.get_db_session_handle():
            RaceContext.interface.remove_nodes(removed_nodes)
            for lost_port, old_nodes, seat_nodes in replaced:
                RaceContext.interface.replace_nodes(old_nodes, seat_nodes)
                logger.info("Node(s) on serial port '{}' take the seat(s) of node(s) on lost serial port '{}'".format( \
                            seat_nodes[0].serial.port, lost_port))
            RaceContext.interface.add_nodes(rh_interface, [node for node in new_nodes if \
                            not any(node is seat_node for _, _, seat_nodes in replaced for seat_node in seat_nodes)])
            if new_nodes:
                RaceContext.rhui.clear_ui_message('stm32')  # clear "unable to communicate with node processor" warning
            apply_nodes_change(removed_nodes, new_nodes, lambda: update_missing_ports_message(configured_ports))
        logger.info("Serial ports changed (removed: {}, added: {}); {} node(s) removed, {} added, number of nodes now {}".format( \
                    removed_ports, added_ports, len(removed_nodes), len(new_nodes), RaceContext.race.num_nodes))
        RaceContext.rhui.emit_refresh_page()
    # an added port that yielded no node is not tried again by the periodic check until it disappears and reappears
    failed_ports = [port for port in added_ports if port not in rh_interface.get_serial_port_names()]
    #  (except a network port, which is tried again whenever a node answers there)
    for port in failed_ports:
        if SerialPortInfo.is_url_port(port):
            check_serial_ports_appeared.seen_present.discard(port)
        else:
            check_serial_ports_appeared.seen_present.add(port)
    # failed ports that the server process lacks permission to open
    denied_ports = []
    denied_msgs = []
    for port in failed_ports:
        msg = getPortAccessDeniedMsg(port)
        if msg:
            logger.warning(msg)
            denied_ports.append(port)
            denied_msgs.append(msg)
    # failed ports on ESP32 modules (without timer firmware) can be set up for firmware update
    esp32_ports = [port for port in failed_ports if port not in denied_ports and \
                   Esp32Fwupd.is_module_port(port)]
    return {'restart': False, 'attempted': added_ports + dup_ports, 'failed': failed_ports + dup_ports,
            'esp32_ports': esp32_ports, 'denied_msgs': denied_msgs}

# Create and save server/node information
def buildServerInfo():
    RaceContext.serverstate.release_version = RELEASE_VERSION
    RaceContext.serverstate.server_api_version = SERVER_API
    RaceContext.serverstate.json_api_version = JSON_API
    RaceContext.serverstate.node_api_best = NODE_API_BEST
    RaceContext.serverstate.build_info()

# Log server/node information
def reportServerInfo():
    logger.debug("Server info:  " + json.dumps(RaceContext.serverstate.info_dict))
    if not RaceContext.serverstate.has_other_interface:
        if RaceContext.serverstate.node_api_match is False:
            logger.info('** WARNING: Node API mismatch **')
            RaceContext.rhui.set_ui_message('node-match',
                __("Node versions do not match and may not function similarly"), header='Warning')
        if RaceContext.race.num_nodes > 0:
            if RaceContext.serverstate.node_api_lowest < NODE_API_SUPPORTED:
                logger.info('** WARNING: Node firmware is out of date and may not function properly **')
                msgStr = __("Node firmware is out of date and may not function properly")
                if RaceContext.interface.get_fwupd_serial_name() != None:
                    msgStr += ". " + __("If a node board is connected, you may attempt to") + \
                              " <a href=\"/updatenodes\">" + __("flash-update") + "</a> " + \
                              __("its processor.")
                RaceContext.rhui.set_ui_message('node-obs', msgStr, header='Warning', subclass='api-not-supported')
            elif RaceContext.serverstate.node_api_lowest < NODE_API_BEST:
                logger.info('** NOTICE: Node firmware update is available **')
                msgStr = __("Node firmware update is available")
                if RaceContext.interface.get_fwupd_serial_name() != None:
                    msgStr += ". " + __("If a node board is connected, you may attempt to") + \
                              " <a href=\"/updatenodes\">" + __("flash-update") + "</a> " + \
                              __("its processor.")
                RaceContext.rhui.set_ui_message('node-old', msgStr, header='Notice', subclass='api-low')
            elif RaceContext.serverstate.node_api_lowest > NODE_API_BEST:
                logger.warning('** WARNING: Node firmware is newer than this server version supports **')
                RaceContext.rhui.set_ui_message('node-newer',
                    __("Node firmware is newer than this server version and may not function properly"),
                    header='Warning', subclass='api-high')

def check_req_entry(req_line, entry):
    try:
        if entry and len(entry) > 0:
            first_item = entry[0].lower()
            p = len(first_item) - 1
            while p > 0 and not first_item[p].isalnum():  # find trailing "=="
                p -= 1
            trailing_str = first_item[p+1 : p+3]  # trailing "=="
            if not trailing_str:
                trailing_str = "=="
            if len(entry) == 1:
                module_name = first_item[:p+1]
            else:
                module_name = entry[1]
            installed_ver = importlib.metadata.version(module_name)
            required_ver = req_line[req_line.index(trailing_str)+2 : req_line.rindex('.')]
            if not installed_ver.startswith(required_ver):
                logger.warning(__("Package '{}' version mismatch: Required {}, but {} installed").format( \
                                                        module_name, required_ver, installed_ver))
                return 1
    except ModuleNotFoundError as ex:
        logger.info("Unable to check package requirements: {}".format(ex))
    return 0

def check_requirements():
    try:
        import importlib.metadata  # @UnusedImport pylint: disable=redefined-outer-name
        chk_list = [['Flask=='], ['Flask-SocketIO==','flask_socketio'], ['Flask_SocketIO=='], \
                    ['gevent=='], ['gevent-websocket=='], ['monotonic=='], ['requests=='], \
                    ['itsdangerous=='], ['Jinja2==', 'Jinja2'], ['Werkzeug=='], ['MarkupSafe=='], \
                    ['python-socketio=='], ['python-engineio=='], ['websocket-client=='], \
                    ['SQLAlchemy=='], ['greenlet=='], ['cffi=='], ['pyserial=='] ]
        num_mismatched = 0
        num_checked = 0
        req_file_name = "requirements.txt" if RHUtils.is_sys_raspberry_pi() else "reqsNonPi.txt"
        with open(PROGRAM_DIR + "/" + req_file_name) as rf:
            for line in rf.readlines():
                for entry in chk_list:
                    if line.startswith(entry[0]):
                        num_mismatched += check_req_entry(line, entry)
                        num_checked += 1
        logger.debug("Number of required libraries checked: {}".format(num_checked))
        if num_mismatched > 0:
            logger.warning(__('Try "pip install --upgrade --no-cache-dir -r {}"'.format(req_file_name)))
            RaceContext.rhui.set_ui_message('check_reqs',
                __("Package-version mismatches detected. Try: <code>pip install --upgrade --no-cache-dir -r {}</code>").format(req_file_name),
                header='Warning', subclass='none')
    except:
        logger.exception("Error checking package requirements")


class plugin_class():
    def __init__(self, name, dir, is_bundled):
        self.name = name
        self.dir = dir
        self.module = None
        self.meta = None
        self.enabled = True #TODO: remove temporary default-enable of all plugins
        self.loaded = False
        self.load_issue = None
        self.load_issue_detail = None
        self.is_bundled = is_bundled

def load_plugin(plugin):
    if not plugin.enabled:
        plugin.load_issue = "disabled"
        return False

    if plugin.name.startswith('_'):
        plugin.load_issue = "deactivated by leading underscore"
        return False

    if plugin.is_bundled:
        plugin_base = 'bundled_plugins'
    else:
        plugin_base = 'plugins'
    try:
        with open(F'{plugin.dir}/{plugin_base}/{plugin.name}/manifest.json', 'r') as f:
            meta = json.load(f)

        if isinstance(meta, dict):
            plugin.meta = meta
    except:
        logger.info('No plugin metadata found for {}'.format(plugin.name))

    version_major = 1
    version_minor = 0

    if plugin.meta:
        try:
            version = plugin.meta.get('required_rhapi_version').split('.')
            version_major = int(version[0])
            version_minor = int(version[1])
        except:
            logger.debug("Can't parse API declaration for plugin '{}', assuming 1.0".format(plugin.name))

    if version_major > RHAPI.API_VERSION_MAJOR:
        plugin.load_issue = "required RHAPI version is newer than this server"
        return False

    if version_major == RHAPI.API_VERSION_MAJOR and version_minor > RHAPI.API_VERSION_MINOR:
        plugin.load_issue = "required RHAPI version is newer than this server"
        return False

    try:
        plugin.module = importlib.import_module(F'{plugin_base}.{plugin.name}')
        if not plugin.module.__file__:
            plugin.load_issue = "unable to load file"
            return False
    except ModuleNotFoundError as ex1:
        plugin.load_issue = str(ex1)
        return False
    except Exception as ex2:
        plugin.load_issue = "not supported or may require additional dependencies"
        plugin.load_issue_detail = ex2
        return False

    if 'initialize' not in dir(plugin.module) or not callable(getattr(plugin.module, 'initialize')):
        plugin.load_issue = "no initialize function"
        return False

    try:
        plugin.module.initialize(RHAPI)
    except Exception as ex3:
        plugin.load_issue = "error during plugin initialization"
        plugin.load_issue_detail = ex3
        return False
    return True

@catchLogExceptionsWrapper
def start(port_val=RaceContext.serverconfig.get_item('GENERAL', 'HTTP_PORT'), argv_arr=None):
    if RaceContext.serverconfig.clean_config():
        RaceContext.serverconfig.save_config()
    # enable shutdown/reboot buttons if requested by launcher and option was not set by user
    if os.environ.get('RH_SHOW_SHUTDOWN_BUTTONS') == '1' and \
                    RaceContext.serverconfig.get_item('GENERAL', 'SHOW_SHUTDOWN_BUTTONS') is None:
        RaceContext.serverconfig.set_item('GENERAL', 'SHOW_SHUTDOWN_BUTTONS', True)
    with RaceContext.rhdata.get_db_session_handle():  # make sure DB session/connection is cleaned up
        if not RaceContext.serverconfig.get_item('SECRETS', 'SECRET_KEY'):
            new_key = RHUtils.generateSecretKeyStr()
            RaceContext.serverconfig.set_item('SECRETS', 'SECRET_KEY', new_key)

        APP.config['SECRET_KEY'] = RaceContext.serverconfig.get_item('SECRETS', 'SECRET_KEY')
        check_default_admin_creds_warning()
        logger.info("Running http server at port " + str(port_val))
        init_interface_state(startup=True)
        Events.trigger(Evt.STARTUP, {
            'color': ColorVal.ORANGE,
            'message': 'RotorHazard ' + RELEASE_VERSION
            })

        # handle launch-browser arguments ("... [pagename] [browsercmd]")
        if argv_arr and len(argv_arr) > 0:
            launchbIdx = 0
            if CMDARG_VIEW_DB_STR in argv_arr:
                vArgIdx = argv_arr.index(CMDARG_VIEW_DB_STR) + 1
                if len(argv_arr) > vArgIdx + 1 and (not argv_arr[vArgIdx+1].startswith("--")):
                    launchbIdx = vArgIdx         # if 'pagename' arg given then launch browser (below)
            if launchbIdx == 0 and CMDARG_LAUNCH_B_STR in argv_arr:
                launchbIdx = argv_arr.index(CMDARG_LAUNCH_B_STR)
            if launchbIdx > 0:
                if len(argv_arr) > launchbIdx + 1 and (not argv_arr[launchbIdx+1].startswith("--")):
                    pageStr = argv_arr[launchbIdx+1]
                    if not pageStr.startswith('/'):
                        pageStr = '/' +  pageStr
                else:
                    pageStr = None
                cmdStr = argv_arr[launchbIdx+2] if len(argv_arr) > launchbIdx+2 and \
                                (not argv_arr[launchbIdx+2].startswith("--")) else None
                start_background_threads(True)
                RaceContext.pagecache.update_cache()
                gevent.spawn_later(2, RHUtils.launchBrowser, "http://localhost", \
                                   port_val, pageStr, cmdStr)

    try:
        # the following fn does not return until the server is shutting down
        SOCKET_IO.run(APP, host='0.0.0.0', port=port_val, \
                      debug=RaceContext.serverconfig.get_item('GENERAL', 'DEBUG'), use_reloader=False)
        logger.info("Server is shutting down")
    except KeyboardInterrupt:
        logger.info("Server terminated by keyboard interrupt")
    except SystemExit:
        logger.info("Server terminated by system exit")
    except Exception:
        logger.exception("Server exception")

    Events.trigger(Evt.SHUTDOWN, {
        'color': ColorVal.RED
        })
    rep_str = RaceContext.interface.get_intf_error_report_str(True)
    if rep_str:
        logger.log((logging.INFO if RaceContext.interface.get_intf_total_error_count() else logging.DEBUG), rep_str)
    logger.info("Logged message counts:  " + log.get_log_level_counts_str())
    stop_background_threads()
    log.wait_for_queue_empty()
    if not (WinExitHandlerObj and WinExitHandlerObj.ending_flag):  # (time is limited if Windows is ending the server)
        gevent.sleep(2)  # allow system shutdown command to run before program exit
    log.close_logging()

    if SERVER_PROCESS_RESTART_FLAG:
        try:
            args = []
            for arg in sys.argv:
                if len(args) > 0 and arg == CMDARG_LAUNCH_B_STR:
                    break    # don't include "--launchb" arguments
                args.append(arg)
            if len(args) > 0:
                arg0_new = os.path.join(PROGRAM_DIR, os.path.basename(args[0]))  # path for 'server.py'
                if os.path.exists(arg0_new):
                    args[0] = arg0_new
                elif not os.path.exists(args[0]):                  # if not finding "server.py" then
                    args[0] = os.path.join(PROGRAM_DIR, args[0])   # prepend program-dir path
            args.insert(0, sys.executable)
            if sys.platform == 'win32':
                args = ['"%s"' % arg for arg in args]
            print('Respawning %s' % ' '.join(args))
            os.execv(sys.executable, args)
        except Exception as ex:
            print("Error restarting server: " + str(ex))

@catchLogExceptionsWrapper
def rh_program_initialize(reg_endpoints_flag=True):
    with RaceContext.rhdata.get_db_session_handle():  # make sure DB session/connection is cleaned up

        RaceContext.server_start_background_threads_fn = start_background_threads_delayed  # setup RHAPI access to function

        logger.info('Release: {0} / Server API: {1} / Latest Node API: {2}'.format( \
            RELEASE_VERSION, SERVER_API, NODE_API_BEST))
        logger.debug('Program started at {:.0f}, time={}'.format(RaceContext.serverstate.program_start_epoch_time, \
                                                                 RHTimeFns.epochMsToFormattedStr(RaceContext.serverstate.program_start_epoch_time)))
        RHUtils.idAndLogSystemInfo()
        logger.info('Virtual Environment: {0}'.format(os.environ.get('VIRTUAL_ENV')))
        logger.info('Program path: {0}'.format(PROGRAM_DIR))
        logger.info('Data path: {0}'.format(DATA_DIR))

        check_requirements()

        determineHostAddress(2)  # attempt to determine IP address, but don't wait too long for it

        # RotorHazard events dispatch
        Events.on(Evt.UI_DISPATCH, 'ui_dispatch_event', RaceContext.rhui.dispatch_quickbuttons, {}, 50)

        # start from no interfaces, so plugins can add theirs as they load
        RaceContext.interface.clear_interfaces()

        # Plugin handling
        plugin_modules = []
        if os.path.isdir(PROGRAM_DIR + '/bundled_plugins'):
            dirs = [f.name for f in os.scandir(PROGRAM_DIR + '/bundled_plugins') if f.is_dir()]
            for name in dirs:
                plugin_modules.append(plugin_class(name, PROGRAM_DIR, True))
        else:
            logger.warning('No bundled plugins directory found.')

        if os.path.isdir(DATA_DIR + '/plugins'):
            dirs = [f.name for f in os.scandir(DATA_DIR + '/plugins') if f.is_dir()]
            for name in dirs:
                plugin_modules.append(plugin_class(name, DATA_DIR, False))
        else:
            logger.info('No user plugins directory found.')

        for plugin in plugin_modules:
            if load_plugin(plugin):
                logger.info("Loaded {} plugin '{}'".format("bundled" if plugin.is_bundled else "external", plugin.name))
                plugin.loaded = True
            else:
                if plugin.load_issue_detail:
                    logger.info("Plugin '{}' not loaded ({}; Ex: {})".format(plugin.name, plugin.load_issue, plugin.load_issue_detail))
                else:
                    logger.info("Plugin '{}' not loaded ({})".format(plugin.name, plugin.load_issue))

        RaceContext.serverstate.plugins = plugin_modules

        # Load plugin install manager
        plugin_dir = Path(DATA_DIR).joinpath("plugins")
        if not plugin_dir.exists():
            plugin_dir.mkdir()

        remote_config = {
            'data_uri': RaceContext.serverconfig.get_item('PLUGINS', 'REMOTE_DATA_URI'),
            'categories_uri': RaceContext.serverconfig.get_item('PLUGINS', 'REMOTE_CATEGORIES_URI')
        }
        RaceContext.plugin_manager = PluginInstallationManager(
            plugin_dir,
            remote_config,
            ".".join(map(str, (RHAPI.API_VERSION_MAJOR, RHAPI.API_VERSION_MINOR))),
            RaceContext.rhui.emit_priority_message
        )

        try:
            RaceContext.plugin_manager.load_local_plugin_data()
        except:
            logger.exception("Unable to load local plugins")
            local_loaded = False
        else:
            local_loaded = True

        try:
            any_remote_flag = False
            for plugin in RaceContext.serverstate.plugins:
                if not plugin.is_bundled:
                    any_remote_flag = True
                    break
            if any_remote_flag and RaceContext.serverconfig.get_item('PLUGINS', 'UPDATE_BEHAVIOR') == 'check':
                logger.info("Querying plugins server for updates")
                RaceContext.plugin_manager.load_remote_plugin_data()
                remote_loaded = True
            else:
                remote_loaded = False
        except IOError or OSError or urllib3.exceptions.HTTPError as ex:
            logger.info("Unable to query plugins server at startup (no internet access?): {}".format(ex))
            remote_loaded = False
        except:
            logger.exception("Error querying plugins server at startup")
            remote_loaded = False

        if local_loaded and remote_loaded:
            RaceContext.plugin_manager.apply_update_statuses()
            if RaceContext.plugin_manager.update_available:
                RaceContext.rhui.set_ui_message(
                    'plugins',
                    __("One or more plugins have updates available."),
                    header='Notice',
                    subclass='updates-available'
                )

        if (not RHUtils.is_S32_BPill_board()) and RaceContext.serverconfig.get_item('GENERAL', 'FORCE_S32_BPILL_FLAG'):
            RHUtils.set_S32_BPill_boardFlag()
            logger.info("Set S32BPillBoardFlag in response to FORCE_S32_BPILL_FLAG in config")

        logger.info("System info: isRPi={}, isRealGPIO={}, isS32BPill={}".format(RHUtils.is_sys_raspberry_pi(), \
                                                                                 RHUtils.get_GPIO_type_str(), RHUtils.is_S32_BPill_board()))
        if RHUtils.is_sys_raspberry_pi() and not RHUtils.is_real_hw_GPIO():
            logger.warning("Unable to access real GPIO on Pi; libraries may need to be installed")
            RaceContext.rhui.set_ui_message(
                'gpio',
                __("Unable to access real GPIO on Pi libraries may need to be installed"),
                header='Warning',
                subclass='no-access'
            )

        # log results of module initializations
        RaceContext.serverconfig.logInitResultMessage()
        RaceContext.language.logInitResultMessage()

        # check if current log file owned by 'root' and change owner to 'pi' user if so
        if Current_log_path_name and RHUtils.checkSetFileOwnerPi(Current_log_path_name):
            logger.debug("Changed log file owner from 'root' to 'pi' (file: '{0}')".format(Current_log_path_name))
            RHUtils.checkSetFileOwnerPi(log.LOG_DIR_NAME)  # also make sure 'log' dir not owned by 'root'

        logger.info("Using log file: {0}".format(Current_log_path_name))

        if RHUtils.is_sys_raspberry_pi() and RHUtils.is_S32_BPill_board():
            try:
                if RaceContext.serverconfig.get_item('GENERAL', 'SHUTDOWN_BUTTON_GPIOPIN'):
                    logger.debug("Configuring shutdown-button handler, pin={}, delayMs={}".format(\
                        RaceContext.serverconfig.get_item('GENERAL', 'SHUTDOWN_BUTTON_GPIOPIN'), \
                        RaceContext.serverconfig.get_item('GENERAL', 'SHUTDOWN_BUTTON_DELAYMS')))
                    global ShutdownButtonInputHandler
                    ShutdownButtonInputHandler = ButtonInputHandler(
                        RaceContext.serverconfig.get_item('GENERAL', 'SHUTDOWN_BUTTON_GPIOPIN'), logger, \
                        shutdown_button_pressed, shutdown_button_released, \
                        shutdown_button_long_press,
                        RaceContext.serverconfig.get_item('GENERAL', 'SHUTDOWN_BUTTON_DELAYMS'), False)
                    start_shutdown_button_thread()
            except Exception:
                logger.exception("Error setting up shutdown-button handler")

            logger.debug("Resetting S32_BPill processor")
            s32logger = logging.getLogger("stm32loader")
            stm32loader.set_console_output_fn(s32logger.info)
            stm32loader.reset_to_run()
            stm32loader.set_console_output_fn(None)

        for helper in search_modules(suffix='helper'):
            try:
                HardwareHelpers[helper.__name__] = helper.create(RaceContext.serverconfig)
            except Exception as ex:
                logger.warning("Unable to create hardware helper '{0}':  {1}".format(helper.__name__, ex))

        if len(sys.argv) > 0 and CMDARG_MIN_MOCKS in sys.argv:
            min_mocks_arg_idx = sys.argv.index(CMDARG_MIN_MOCKS) + 1
            RaceContext.serverstate.mock_nodes = int(sys.argv[min_mocks_arg_idx])

        initRhResultFlag = initialize_rh_interface()
        if not initRhResultFlag:
            log.wait_for_queue_empty()
            sys.exit(1)

        if len(sys.argv) > 0:
            if CMDARG_JUMP_TO_BL_STR in sys.argv:
                stop_background_threads()
                jump_to_node_bootloader()
                if CMDARG_FLASH_BPILL_STR in sys.argv:
                    bootJumpArgIdx = sys.argv.index(CMDARG_FLASH_BPILL_STR) + 1
                    bootJumpPortStr = RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS')[0] if RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS') and \
                                                                                                         len(RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS')) > 0 else None
                    bootJumpSrcStr = sys.argv[bootJumpArgIdx] if bootJumpArgIdx < len(sys.argv) else None
                    if bootJumpSrcStr and bootJumpSrcStr.startswith("--"):  # use next arg as src file (optional)
                        bootJumpSrcStr = None                       #  unless arg is switch param
                    bootJumpSuccessFlag = stm32loader.flash_file_to_stm32(bootJumpPortStr, bootJumpSrcStr)
                    sys.exit(0 if bootJumpSuccessFlag else 1)
                sys.exit(0)
            if CMDARG_VIEW_DB_STR in sys.argv:
                try:
                    viewdbArgIdx = sys.argv.index(CMDARG_VIEW_DB_STR) + 1
                    RaceContext.rhdata.backup_db_file(True)
                    logger.info("Loading given database file: {}".format(sys.argv[viewdbArgIdx]))
                    restoreDbResultFlag = restore_database_file(sys.argv[viewdbArgIdx])
                except Exception as ex:
                    logger.error("Error loading database file: {}".format(ex))
                    restoreDbResultFlag = False
                if not restoreDbResultFlag:
                    sys.exit(1)

        RaceContext.cluster = ClusterNodeSet(RaceContext.language, Events)
        hasMirrors = False
        secondary = None

        # process mirrors last
        all_secondaries = RaceContext.serverconfig.get_item('GENERAL', 'SECONDARIES')
        all_secondaries.sort(key=lambda x: (x['mode'] == 'mirror' if 'mode' in x else False))

        try:
            for sec_idx, secondary_info in enumerate(all_secondaries):
                if isinstance(secondary_info, str):
                    secondary_info = {'address': secondary_info, 'mode': SecondaryNode.SPLIT_MODE}
                if 'address' not in secondary_info:
                    raise RuntimeError("Secondary 'address' item not specified")
                # substitute asterisks in given address with values from host IP address
                secondary_info['address'] = RHUtils.substituteAddrWildcards(determineHostAddress, \
                                                                            secondary_info['address'])
                if 'timeout' not in secondary_info:
                    secondary_info['timeout'] = RaceContext.serverconfig.get_item('GENERAL', 'SECONDARY_TIMEOUT')
                if 'mode' in secondary_info and str(secondary_info['mode']) == SecondaryNode.MIRROR_MODE:
                    hasMirrors = True
                elif hasMirrors:
                    logger.warning('** Mirror secondaries must be last - ignoring remaining secondary config **')
                    RaceContext.rhui.set_ui_message(
                        'secondary',
                        __("Mirror secondaries must be last; ignoring part of secondary configuration"),
                        header='Notice',
                        subclass='mirror'
                    )
                    break
                secondary = SecondaryNode(sec_idx, secondary_info, RaceContext, RaceContext.serverstate.monotonic_to_epoch_millis,
                                          RELEASE_VERSION, secondary)
                RaceContext.cluster.addSecondary(secondary)
        except:
            logger.exception("Error adding secondary to cluster")
            RaceContext.rhui.set_ui_message(
                'secondary',
                __('Secondary configuration is invalid.'),
                header='Error',
                subclass='error'
            )

        if RaceContext.cluster and RaceContext.cluster.hasRecEventsSecondaries():
            RaceContext.cluster.init_repeater()

        if RaceContext.race.num_nodes > 0:
            logger.info('Number of nodes found: {0}'.format(RaceContext.race.num_nodes))
            # if I2C nodes then only report comm errors if > 1.0%
            if hasattr(RaceContext.interface.nodes[0], 'i2c_addr'):
                RaceContext.interface.set_intf_error_report_percent_limit(1.0)

        # Delay to get I2C addresses through interface class initialization
        gevent.sleep(SENSOR_DISCOVER_DELAY_SECS)

        try:
            RaceContext.sensors.discover(config=RaceContext.serverconfig.get_section('SENSORS'), **HardwareHelpers)
        except Exception:
            logger.exception("Exception while discovering sensors")

        # if no DB file then create it now (before "__()" fn used in 'buildServerInfo()')
        db_inited_flag = False
        if not os.path.exists(DB_FILE_NAME):
            logger.info("No '{0}' file found; creating initial database".format(DB_FILE_NAME))
            Database.create_db_all()
            db_init()
            db_inited_flag = True
            RaceContext.rhdata.primeCache() # Ready the Options cache
        else:
            Database.create_db_all()

        # check if DB file owned by 'root' and change owner to 'pi' user if so
        if RHUtils.checkSetFileOwnerPi(DB_FILE_NAME):
            logger.debug("Changed DB-file owner from 'root' to 'pi' (file: '{0}')".format(DB_FILE_NAME))

        # check if directories owned by 'root' and change owner to 'pi' user if so
        if RHUtils.checkSetFileOwnerPi(DB_BKP_DIR_NAME):
            logger.info("Changed '{0}' dir owner from 'root' to 'pi'".format(DB_BKP_DIR_NAME))
        if RHUtils.checkSetFileOwnerPi(log.LOGZIP_DIR_NAME):
            logger.info("Changed '{0}' dir owner from 'root' to 'pi'".format(log.LOGZIP_DIR_NAME))

        # collect server info for About panel, etc
        buildServerInfo()
        reportServerInfo()
        RHAPI.server_info = RaceContext.serverstate.info_dict

        # Do data consistency checks
        if not db_inited_flag:
            try:
                RaceContext.rhdata.primeCache() # Ready the Options cache

                if not RaceContext.rhdata.check_integrity():
                    RaceContext.rhdata.recover_database(DB_FILE_NAME, startup=True)
                    clean_results_cache()

            except Exception as ex:
                logger.warning('Clearing all data after recovery failure:  ' + str(ex))
                db_reset()

        # Fill in band and channel for seats whose frequency is a known channel
        try:
            RaceContext.rhdata.fill_frequency_bands()
        except Exception:
            logger.warning('Unable to fill in frequency bands', exc_info=True)

        # Add plugin-registered setting defaults to DB
        RaceContext.rhui.init_setting_defaults()

        # Create LED object with appropriate configuration
        global LedStripObj
        try:
            if RaceContext.serverconfig.get_item('LED', 'LED_COUNT') > 0:
                led_type = os.environ.get('RH_LEDS', 'ws281x')
                # note: any calls to 'RaceContext.rhdata.get_option()' need to happen after the DB initialization,
                #       otherwise it causes problems when run with no existing DB file
                led_brightness = RaceContext.serverconfig.get_item('LED', 'ledBrightness')
                if not RaceContext.serverconfig.get_item('LED', 'SERIAL_CTRLR_PORT'):
                    try:
                        ledModule = importlib.import_module(led_type + '_leds')
                        LedStripObj = ledModule.get_pixel_interface(config=RaceContext.serverconfig.get_section('LED'), brightness=led_brightness)
                    except ImportError:
                        # No hardware LED handler, the OpenCV emulation
                        try:
                            ledModule = importlib.import_module('cv2_leds')
                            LedStripObj = ledModule.get_pixel_interface(config=RaceContext.serverconfig.get_section('LED'), brightness=led_brightness)
                        except ImportError:
                            # No OpenCV emulation, try console output
                            try:
                                ledModule = importlib.import_module('ANSI_leds')
                                LedStripObj = ledModule.get_pixel_interface(config=RaceContext.serverconfig.get_section('LED'), brightness=led_brightness)
                                # revert reassignment of stdout (done in 'log.py') so that ANSI_leds can output to console
                                sys.stdout = sys.__stdout__
                            except ImportError:
                                ledModule = None
                                logger.info('LED: disabled (no modules available)')
                else:
                    try:
                        ledModule = importlib.import_module('ledctrlr_leds')
                        LedStripObj = ledModule.get_pixel_interface(config=RaceContext.serverconfig.get_section('LED'), brightness=led_brightness)
                    except Exception as ex:
                        if "FileNotFound" in str(ex) or "No such file or directory" in str(ex) or \
                                "could not open port" in str(ex):
                            logger.error("Serial port not found for LED controller: {}".format(ex))
                        else:
                            logger.exception("Error initializing serial LED controller: {}".format(ex))
            else:
                logger.debug('LED: disabled (configured LED_COUNT is <= 0)')
        except:
            logger.exception("Error configuring LED support")
        if LedStripObj:
            # Initialize the library (must be called once before other functions).
            try:
                LedStripObj.begin()
                RaceContext.led_manager = LEDEventManager(Events, LedStripObj, RaceContext, RHAPI)
                init_LED_effects()
            except:
                logger.exception("Error initializing LED support")
                RaceContext.led_manager = NoLEDManager()
        elif RaceContext.cluster and RaceContext.cluster.hasRecEventsSecondaries():
            RaceContext.led_manager = ClusterLEDManager(Events)
            init_LED_effects()
        else:
            RaceContext.led_manager = NoLEDManager()

        # leaderboard ranking managers
        RaceContext.race_points_manager = Results.RacePointsManager(RHAPI, Events)
        RaceContext.raceclass_rank_manager = Results.RaceClassRankManager(RHAPI, Events)

        # Initialize internal state with database
        # DB session commit needed to prevent 'application context' errors
        try:
            init_race_state()
        except Exception:
            logger.exception("Exception in 'init_race_state()'")
            log.wait_for_queue_empty()
            sys.exit(1)

        # internal secondary race format for LiveTime (needs to be created after initial DB setup)
        RaceContext.serverstate.secondary_race_format = RHRace.RHRaceFormat(name=__("Secondary"),
                                                                            unlimited_time=1,
                                                                            race_time_sec=0,
                                                                            lap_grace_sec=-1,
                                                                            staging_fixed_tones=0,
                                                                            start_delay_min_ms=0,
                                                                            start_delay_max_ms=0,
                                                                            staging_delay_tones=0,
                                                                            number_laps_win=0,
                                                                            win_condition=WinCondition.NONE,
                                                                            team_racing_mode=0,
                                                                            start_behavior=0,
                                                                            points_method=None)

        # VRx Controllers
        RaceContext.vrx_manager = VRxControlManager(Events, RaceContext, RHAPI, legacy_config=RaceContext.serverconfig.get_section('VRX_CONTROL'))
        Events.on(Evt.CLUSTER_JOIN, 'VRx', RaceContext.vrx_manager.kill)

        # data exporters
        RaceContext.export_manager = DataExportManager(RHAPI, Events)
        RaceContext.import_manager = DataImportManager(RHAPI, RaceContext, Events)

        # heat generators
        RaceContext.heat_generate_manager = HeatGeneratorManager(RaceContext, RHAPI, Events)

        gevent.spawn(clock_check_thread_function)  # start thread to monitor system clock

        # register endpoints
        if reg_endpoints_flag:  # flag may be disabled when run via unit test
            APP.register_blueprint(json_endpoints.createBlueprint(RaceContext, RaceContext.serverstate.info_dict))

        #register event actions
        global EventActionsObj
        EventActionsObj = EventActions.EventActions(Events, RaceContext)

        # make event actions available to cluster/secondary timers
        RaceContext.cluster.setEventActionsObj(EventActionsObj)

        # put time fields in the current race in sync with the current race format
        RaceContext.race.set_race_format_time_fields(RaceContext.race.format, RaceContext.race.current_heat)

        # display notice if implicitly using program dir as data dir
        if RaceContext.serverstate.implicit_program_dir_flag:
            RaceContext.rhui.set_ui_message(
                'implicit-data-dir',
                '{} {}{}{} {}{}{} {} {}{}{}'.format(
                    __("User data should be stored separately from program data."),
                    '<a href="/docs?d=Software Setup.md#the-data-directory">',
                    __("Why?"),
                    "</a>",
                    '<br /><button data-mfp-src="#migrate_confirm" class="open-mfp-popup">',
                    __("Migrate user data to <code>~/rh-data</code> (recommended)"),
                    '</button>',
                    "|",
                    '<button class="datadir-handler" data-method="explicit_program">',
                    __("Keep user data in program directory"),
                    '</button>'
                ),
                header='Notice'
            )

RHAPI.race._frequencyset_set = on_set_profile # TODO: Refactor management functions
RHAPI.race._raceformat_set = on_set_race_format # TODO: Refactor management functions

# Start HTTP server
if __name__ == '__main__':
    rh_program_initialize()
    signal.signal(signal.SIGINT, kill_server_via_signal)   # handle Ctrl-C signal
    signal.signal(signal.SIGTERM, kill_server_via_signal)  # handle kill-process signal
    if sys.platform == 'win32':
        start_windows_exit_handler()  # handle sign-out, system shutdown and console-window close
    start(argv_arr=sys.argv)

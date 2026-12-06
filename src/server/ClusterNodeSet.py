# ClusterNodeSet:  Manages a set of secondary nodes

import logging
import copy
import gevent
import json
import base64
import socketio
from time import monotonic
from dataclasses import asdict
import RHUtils
from RHRace import RaceStatus, Crossing
from eventmanager import Evt
from util.RunningMedian import RunningMedian
from util.Averager import Averager
from util.SendAckQueue import SendAckQueue
import RHTimeFns

logger = logging.getLogger(__name__)

class _WebSocketClosedFilter(logging.Filter):
    '''Logs engineio.client's 'WebSocket connection was closed' at INFO; SecondaryNode reports an unexpected disconnect itself.'''
    def filter(self, record):
        if record.levelno == logging.WARNING and str(record.msg).startswith('WebSocket connection was closed'):
            record.levelno = logging.INFO
            record.levelname = logging.getLevelName(logging.INFO)
        return True

logging.getLogger('engineio.client').addFilter(_WebSocketClosedFilter())

SECONDARY_PASSWORD_MASK = '**********'

def mask_secondary_passwords(secondaries):
    '''Copy of the SECONDARIES config with each non-empty 'password' replaced by the mask.'''
    masked = copy.deepcopy(secondaries)
    for info in masked:
        if isinstance(info, dict) and info.get('password'):
            info['password'] = SECONDARY_PASSWORD_MASK
    return masked

def restore_secondary_passwords(secondaries, stored):
    '''Puts the stored password back in each entry whose 'password' is still the mask, matching by address, then by position.'''
    stored = [info if isinstance(info, dict) else {} for info in (stored or [])]
    for idx, info in enumerate(secondaries):
        if isinstance(info, dict) and info.get('password') == SECONDARY_PASSWORD_MASK:
            match = next((s for s in stored if s.get('address') == info.get('address')), None)
            if match is None and idx < len(stored):
                match = stored[idx]
            info['password'] = (match or {}).get('password') or ''
    return secondaries


class SecondaryNode:

    SPLIT_MODE = 'split'
    MIRROR_MODE = 'mirror'
    ACTION_MODE = 'action'

    TIME_CALLOUT = "time"
    SPEED_CALLOUT = "speed"
    BOTH_CALLOUT = "both"
    NAME_ONLY_CALLOUT = "nameOnly"
    NONE_CALLOUT = "none"

    LATENCY_AVG_SIZE = 30
    TIMEDIFF_MEDIAN_SIZE = 30
    TIMEDIFF_WARNING_THRESH_MS = 250  # log warning if secondary clock more off than this
    JOIN_SETTLE_SECS = 3  # send frequencies/stage anyway if the secondary has not answered the join by then

    def __init__(self, idVal, info, RaceContext, monotonic_to_epoch_millis, server_release_version, prev_sec_obj=None):
        self.id = idVal
        self.info = info
        self._racecontext = RaceContext
        self.monotonic_to_epoch_millis = monotonic_to_epoch_millis
        self.server_release_version = server_release_version
        addr = info['address']
        if not '://' in addr:
            addr = 'http://' + addr
        self.address = addr
        self.queryInterval = info.get('queryInterval', 0)
        if self.queryInterval <= 0:
            self.queryInterval = 10
        self.firstQueryInterval = 3 if self.queryInterval >= 3 else 1
        self.queryTimeout = info.get('timeout', 300)
        self.distance = float(info.get('distance', 0.0)) * 1000.0
        self.nextSecObj = None
        modeStr = str(info.get('mode', SecondaryNode.SPLIT_MODE)).lower()
        if modeStr == SecondaryNode.MIRROR_MODE:
            self.isMirrorMode = True
            self.isActionMode = False
            self.isSplitMode = False
            self.secondaryModeStr = SecondaryNode.MIRROR_MODE
        elif modeStr == SecondaryNode.ACTION_MODE:
            self.isMirrorMode = False
            self.isActionMode = True
            self.isSplitMode = False
            self.secondaryModeStr = SecondaryNode.ACTION_MODE
            if 'event' not in self.info:  # set default event name if none given
                self.info['event'] = 'SecondaryActionTimer_{}'.format(self.id + 1)
        else:
            self.isMirrorMode = False
            self.isActionMode = False
            self.isSplitMode = True
            self.secondaryModeStr = SecondaryNode.SPLIT_MODE
            if modeStr != SecondaryNode.SPLIT_MODE:
                logger.warning("Invalid 'mode' value in secondary timer config: {}".format(modeStr))
            if self.distance > 0.0 and prev_sec_obj:  # if this timer is tracking speed then
                prev_sec_obj.nextSecObj = self      #  give previous timer obj a reference to this one
        self.recEventsFlag = info.get('recEventsFlag', self.isMirrorMode)
        calloutStr = info.get('callout')
        if calloutStr is not None:
            calloutStr = calloutStr.lower()
        if calloutStr == SecondaryNode.TIME_CALLOUT:
            self.timeCalloutFlag = True
            self.speedCalloutFlag = False
            self.nameCalloutFlag = True
        elif calloutStr == SecondaryNode.SPEED_CALLOUT:
            self.timeCalloutFlag = False
            self.speedCalloutFlag = True
            self.nameCalloutFlag = True
        elif calloutStr == SecondaryNode.BOTH_CALLOUT:
            self.timeCalloutFlag = True
            self.speedCalloutFlag = True
            self.nameCalloutFlag = True
        elif calloutStr == SecondaryNode.NAME_ONLY_CALLOUT:
            self.timeCalloutFlag = False
            self.speedCalloutFlag = False
            self.nameCalloutFlag = True
        elif calloutStr == SecondaryNode.NONE_CALLOUT:
            self.timeCalloutFlag = False
            self.speedCalloutFlag = False
            self.nameCalloutFlag = False
        else:
            if self.distance > 0.0:  # if 'distance' specified then default to calling out speed only
                self.timeCalloutFlag = False
                self.speedCalloutFlag = True
                self.nameCalloutFlag = True
            else:
                self.timeCalloutFlag = True
                self.speedCalloutFlag = False
                self.nameCalloutFlag = True
            if calloutStr is not None:
                logger.warning("Invalid 'callout' value in secondary timer config: {}".format(calloutStr))
        self.startConnectTime = 0
        self.lastContactTime = -1
        self.firstContactTime = 0
        self.lastCheckQueryTime = 0
        self.secsSinceDisconnect = 0
        self.freqsSentFlag = False
        self.numDisconnects = 0
        self.numDisconnsDuringRace = 0
        self.numContacts = 0
        self.latencyAveragerObj = Averager(self.LATENCY_AVG_SIZE)
        self.totalUpTimeSecs = 0
        self.totalDownTimeSecs = 0
        self.timeDiffMedianObj = RunningMedian(self.TIMEDIFF_MEDIAN_SIZE)
        self.timeDiffMedianMs = 0
        self.progStartEpoch = 0
        self.runningFlag = False
        self.parentNodeSet = None
        self.actionPassTimes = {}
        self.prevSecPassTStamps = {}
        self.useAuthHeader = False  # credentials are sent only once the secondary shows it needs them
        self.authReconnectFlag = False
        self.authFailedFlag = False  # secondary refused this timer's credentials; not retried until asked
        self.joinSettled = False
        self.joinConnectTime = 0
        self.sio = socketio.Client(reconnection=False, request_timeout=1)
        self.sio.on('connect', self.on_connect)
        self.sio.on('disconnect', self.on_disconnect)
        self.sio.on('pass_record', self.on_pass_record)
        self.sio.on('check_secondary_response', self.on_check_secondary_response)
        self.sio.on('join_cluster_response', self.join_cluster_response)
        self.start_connection()

    def start_connection(self):
        logger.debug("Starting connection for secondary timer {}".format(self.id+1))
        self.authFailedFlag = False
        self.startConnectTime = 0
        self.lastContactTime = -1
        self.firstContactTime = 0
        self.lastCheckQueryTime = 0
        self.secsSinceDisconnect = 0
        self.freqsSentFlag = False
        self.numDisconnects = 0
        self.numDisconnsDuringRace = 0
        self.numContacts = 0
        if len(self.latencyAveragerObj) > 0:
            self.latencyAveragerObj = Averager(self.LATENCY_AVG_SIZE)
        self.totalUpTimeSecs = 0
        self.totalDownTimeSecs = 0
        if (len(self.timeDiffMedianObj.sorted_) > 0):
            self.timeDiffMedianObj = RunningMedian(self.TIMEDIFF_MEDIAN_SIZE)
        self.timeDiffMedianMs = 0
        self.progStartEpoch = 0
        self.runningFlag = True
        gevent.spawn(self.secondary_worker_thread)

    def secondary_worker_thread(self):
        self.startConnectTime = monotonic()
        logger.debug("Started worker thread for secondary timer {}".format(self.id+1))
        gevent.sleep(0.1)
        while self.runningFlag:
            try:
                gevent.sleep(1)
                if not self.runningFlag:  # stopped during the sleep (as after refused credentials)
                    break
                if self.lastContactTime <= 0:  # if current status is not connected
                    oldSecsSinceDis = self.secsSinceDisconnect
                    self.secsSinceDisconnect = monotonic() - self.startConnectTime
                    if self.secsSinceDisconnect >= 1.0:  # if disconnect just happened then wait a second before reconnect
                        # if never connected then only retry if race not in progress
                        if self.numDisconnects > 0 or (self._racecontext.race.race_status != RaceStatus.STAGING and \
                                                        self._racecontext.race.race_status != RaceStatus.RACING):
                            # if first-ever attempt or was previously connected then show log msg
                            if oldSecsSinceDis == 0 or self.numDisconnects > 0:
                                logger.log((logging.INFO if self.secsSinceDisconnect <= self.queryTimeout else logging.DEBUG), \
                                           "Attempting to connect to secondary {0} at {1}...".format(self.id+1, self.address))
                            try:
                                self.sio.connect(self.address, headers=(self.get_auth_headers() if self.useAuthHeader else {}))
                            except socketio.exceptions.ConnectionError as ex:
                                if self.lastContactTime > 0:  # if current status is connected
                                    logger.info("Error connecting to secondary {0} at {1}: {2}".format(self.id+1, self.address, ex))
                                    if not self.sio.connected:  # if not connected then
                                        self.on_disconnect()    # invoke disconnect function to update status
                                else:
                                    err_msg = "Unable to connect to secondary {0} at {1}: {2}".format(self.id+1, self.address, ex)
                                    if monotonic() <= self.startConnectTime + self.queryTimeout:
                                        if self.numDisconnects > 0:  # if previously connected then always log failure
                                            logger.info(err_msg)
                                        elif oldSecsSinceDis == 0:   # if not previously connected then only log once
                                            err_msg += " (will continue attempts until timeout)"
                                            logger.info(err_msg)
                                    else:  # if beyond timeout period
                                        if self.numDisconnects > 0:  # if was previously connected then keep trying
                                            logger.debug(err_msg)    #  log at debug level and
                                            gevent.sleep(29)         #  increase delay between attempts
                                        else:
                                            logger.warning(err_msg)     # if never connected then give up
                                            logger.warning("Reached timeout; no longer trying to connect to secondary {0} at {1}".\
                                                        format(self.id+1, self.address))
                                            if self.runningFlag and self._racecontext.rhui.emit_cluster_connect_change:
                                                self._racecontext.rhui.emit_cluster_connect_change(False)  # play one disconnect tone
                                            self.runningFlag = False
                                            return  # exit worker thread
                else:  # if current status is connected
                    now_time = monotonic()
                    if not self.joinSettled:
                        if now_time - self.joinConnectTime < self.JOIN_SETTLE_SECS:
                            continue
                        logger.debug("No join response from secondary {0} at {1}; proceeding".format(self.id+1, self.address))
                        self.settle_join()
                    if not self.freqsSentFlag:
                        try:
                            self.freqsSentFlag = True
                            if (not self.isMirrorMode) and self._racecontext.race.profile:
                                logger.info("Sending node frequencies to secondary {0} at {1}".format(self.id+1, self.address))
                                for idx, freq in enumerate(json.loads(self._racecontext.race.profile.frequencies)["f"]):
                                    data = { 'node':idx, 'frequency':freq }
                                    self.emit('set_frequency', data)
                                    gevent.sleep(0.001)
                        except (KeyboardInterrupt, SystemExit): #pylint disable=try-except-raise
                            raise
                        except Exception as ex:
                            logger.error("Error sending node frequencies to secondary {0} at {1}: {2}".format(self.id+1, self.address, ex))
                    else:
                        try:
                            if self.sio.connected:
                                # send heartbeat-query every 'queryInterval' seconds, or that long since last contact
                                if (now_time > self.lastContactTime + self.queryInterval and \
                                            now_time > self.lastCheckQueryTime + self.queryInterval) or \
                                            (self.lastCheckQueryTime == 0 and \
                                             now_time > self.lastContactTime + self.firstQueryInterval):  # if first query do it sooner
                                    self.lastCheckQueryTime = now_time
                                    # timestamp not actually used by secondary, but send to make query and response symmetrical
                                    payload = {
                                        'timestamp': self.monotonic_to_epoch_millis(now_time) \
                                                         if self.monotonic_to_epoch_millis else 0
                                    }
                                    # don't update 'lastContactTime' value until response received
                                    self.sio.emit('check_secondary_query', payload)
                                # if there was no response to last query then disconnect (and reconnect next loop)
                                elif self.lastCheckQueryTime > self.lastContactTime:
                                    if self.lastCheckQueryTime - self.lastContactTime > 3.9:
                                        if len(self.timeDiffMedianObj.sorted_) > 0:
                                            logger.warning("Disconnecting after no response for 'check_secondary_query'" \
                                                     " received for secondary {0} at {1}".format(self.id+1, self.address))
                                        else:  # if never any responses then may be old server version on secondary timer
                                            logger.warning("Disconnecting after zero responses for 'check_secondary_query'" \
                                                           " received for secondary {0} at {1} (may need upgrade)".\
                                                           format(self.id+1, self.address))
                                        # calling 'disconnect()' will usually invoke 'on_disconnect()', but
                                        #  'disconnect()' can be slow to return, so force-update status if needed
                                        gevent.spawn(self.do_sio_disconnect)
                                        if self.wait_for_sio_disconnect(1.0):
                                            logger.info("Forcing 'disconnected' status for stuck connection on" \
                                                        " secondary {0} at {1}".format(self.id+1, self.address))
                                            self.on_disconnect()
                                    else:
                                        logger.debug("No response for 'check_secondary_query' received "\
                                                     "after {0:.1f} secs for secondary {1} at {2}".\
                                                     format(self.lastCheckQueryTime - self.lastContactTime, \
                                                            self.id+1, self.address))
                            else:
                                logger.info("Invoking 'on_disconnect()' fn for secondary {0} at {1}".\
                                            format(self.id+1, self.address))
                                self.on_disconnect()
                        except (KeyboardInterrupt, SystemExit): #pylint disable=try-except-raise
                            raise
                        except Exception as ex:
                            logger.error("Error sending check-query to secondary {0} at {1}: {2}".format(self.id+1, self.address, ex))
            except KeyboardInterrupt:
                logger.info("SecondaryNode worker thread terminated by keyboard interrupt")
                raise
            except SystemExit: #pylint disable=try-except-raise
                raise
            except Exception as ex:
                if type(ex) is ValueError and "connected" in str(ex):  # if error was because already connected
                    if self.lastContactTime <= 0:  # if current tracked status is not connected
                        logger.debug("Ignoring connect error from sio-already-connected on secondary {}: {}".\
                                     format(self.id+1, ex))
                    else:
                        logger.info("Forcing 'disconnected' status after sio-already-connected error on" \
                                    " secondary {0}".format(self.id+1))
                        self.on_disconnect()
                else:
                    logger.exception("Exception in SecondaryNode worker thread for secondary {} (sio.conn={})".\
                                     format(self.id+1, self.sio.connected))
                    gevent.sleep(9)
        logger.debug("Exiting worker thread for secondary timer {}".format(self.id+1))

    def emit(self, event, data=None):
        try:
            if self.lastContactTime > 0:
                self.sio.emit(event, data)
                self.lastContactTime = monotonic()
                self.numContacts += 1
            elif self.numDisconnects > 0 and not self.authFailedFlag:  # only warn if previously connected
                logger.warning("Unable to emit to disconnected secondary {0} at {1}, event='{2}'".\
                            format(self.id+1, self.address, event))
        except Exception:
            logger.exception("Error emitting to secondary {0} at {1}, event='{2}'".\
                            format(self.id+1, self.address, event))
            if self.sio.connected:
                logger.warning("Disconnecting after error emitting to secondary {0} at {1}".\
                            format(self.id+1, self.address))
                self.sio.disconnect()

    def settle_join(self):
        '''Join done (authenticated as needed): frequencies may be sent, and a race in progress is staged.'''
        self.joinSettled = True
        if (not self.isMirrorMode) and \
                (self._racecontext.race.race_status == RaceStatus.STAGING or self._racecontext.race.race_status == RaceStatus.RACING):
            self.emit('stage_race')  # if race in progress then make sure running on secondary

    def get_auth_headers(self):
        '''Basic-auth header for the secondary: the entry's 'username'/'password' if given, else this timer's admin credentials.'''
        if 'username' in self.info or 'password' in self.info:
            username = self.info.get('username') or ''
            password = self.info.get('password') or ''
        else:
            username = self._racecontext.serverconfig.get_item('SECRETS', 'ADMIN_USERNAME') or ''
            password = self._racecontext.serverconfig.get_item('SECRETS', 'ADMIN_PASSWORD') or ''
        if not username and not password:
            return {}
        token = base64.b64encode('{}:{}'.format(username, password).encode('utf-8')).decode('ascii')
        return {'Authorization': 'Basic ' + token}

    def on_connect(self):
        try:
            if self.lastContactTime <= 0:
                self.lastContactTime = monotonic()
                self.firstContactTime = self.lastContactTime
                self.joinSettled = False
                self.joinConnectTime = self.lastContactTime
                if self.authReconnectFlag:
                    logger.info("Reconnected to secondary {0} at {1} with admin credentials".format(self.id+1, self.address))
                elif self.numDisconnects <= 0:
                    logger.info("Connected to secondary {0} at {1} (mode: {2})".format(\
                                        self.id+1, self.address, self.secondaryModeStr))
                else:
                    downSecs = int(round(self.lastContactTime - self.startConnectTime)) if self.startConnectTime > 0 else 0
                    logger.info("Reconnected to " + self.get_log_str(downSecs, False))
                    self.totalDownTimeSecs += downSecs
                payload = {
                    'mode': self.secondaryModeStr
                }
                self.emit('join_cluster_ex', payload)
                if self.authReconnectFlag:
                    self.authReconnectFlag = False
                elif self.runningFlag and self._racecontext.rhui.emit_cluster_connect_change:
                    self._racecontext.rhui.emit_cluster_connect_change(True)
            else:
                self.lastContactTime = monotonic()
                logger.debug("Received extra 'on_connect' event for secondary {0} at {1}".format(self.id+1, self.address))
        except Exception:
            logger.exception("Error handling Cluster 'on_connect' for secondary {0} at {1}".\
                             format(self.id+1, self.address))

    def on_disconnect(self):
        try:
            if self.lastContactTime > 0:
                self.startConnectTime = monotonic()
                self.lastContactTime = -1
                self.numDisconnects += 1
                upSecs = int(round(self.startConnectTime - self.firstContactTime)) if self.firstContactTime > 0 else 0
                self.totalUpTimeSecs += upSecs
                if self.authReconnectFlag:  # disconnected on purpose, to reconnect with credentials
                    logger.debug("Disconnected from secondary {0} at {1} to reconnect with admin credentials".\
                                 format(self.id+1, self.address))
                    return
                if self.authFailedFlag:  # disconnected on purpose, after the credentials were refused
                    logger.debug("Disconnected from secondary {0} at {1} after its admin credentials were refused".\
                                 format(self.id+1, self.address))
                    return
                self.numDisconnsDuringRace += 1
                logger.warning("Disconnected from " + self.get_log_str(upSecs))
                if self.runningFlag and self._racecontext.rhui.emit_cluster_connect_change:
                    self._racecontext.rhui.emit_cluster_connect_change(False)
            else:
                logger.debug("Received extra 'on_disconnect' event for secondary {0} at {1}".format(self.id+1, self.address))
        except Exception:
            logger.exception("Error handling Cluster 'on_disconnect' for secondary {0} at {1}".\
                             format(self.id+1, self.address))

    def do_sio_disconnect(self):
        try:
            if self.sio.connected:
                self.sio.disconnect()
                logger.debug("Returned from 'sio.disconnect()' call for secondary {0} at {1}".\
                             format(self.id+1, self.address))
        except Exception:
            logger.exception("Error calling 'sio.disconnect()' for secondary {0} at {1}".\
                             format(self.id+1, self.address))

    def wait_for_sio_disconnect(self, maxWaitSecs):
        dly = maxWaitSecs / 10
        cnt = 10 if dly > 0 else 0
        while True:
            if not self.sio.connected:
                return False
            if cnt <= 0:
                return True
            cnt -= 1
            gevent.sleep(dly)

    def get_log_str(self, timeSecs=None, upTimeFlag=True, stoppedRaceFlag=False):
        if timeSecs is None:
            timeSecs = int(round(monotonic() - self.firstContactTime)) if self.lastContactTime > 0 else 0
        totUpSecs = self.totalUpTimeSecs
        totDownSecs = self.totalDownTimeSecs
        if upTimeFlag:
            totUpSecs += timeSecs
            upDownStr = "upTime"
        else:
            totDownSecs += timeSecs
            upDownStr = "downTime"
        upDownTotal = totUpSecs + totDownSecs
        return "secondary {0} at {1} (latency: min={2} avg={3} max={4} last={5} ms, disconns={6}, contacts={7}, " \
               "timeDiff={8}ms, {9}={10}, totalUp={11}, totalDown={12}, avail={13:.1%}{14})".\
                    format(self.id+1, self.address, self.latencyAveragerObj.minVal, \
                           self.latencyAveragerObj.getIntAvgVal(), self.latencyAveragerObj.maxVal, \
                           self.latencyAveragerObj.lastVal, self.numDisconnects, self.numContacts, \
                           self.timeDiffMedianMs, upDownStr, timeSecs, totUpSecs, totDownSecs, \
                           (float(totUpSecs)/upDownTotal if upDownTotal > 0 else 0),
                           ((", numDisconnsDuringRace=" + str(self.numDisconnsDuringRace)) if \
                                    (self.numDisconnsDuringRace > 0 and \
                                     (stoppedRaceFlag or self._racecontext.race.race_status == RaceStatus.RACING)) else ""))

    def on_pass_record(self, data):
        try:

            with self._racecontext.rhdata.get_db_session_handle():  # make sure DB session/connection is cleaned up

                now_secs = monotonic()
                self.lastContactTime = now_secs
                self.numContacts += 1
                node_index = data['node']

                if self._racecontext.race.race_status is RaceStatus.RACING:

                    pilot_id = self._racecontext.rhdata.get_pilot_from_heatNode(self._racecontext.race.current_heat, node_index)

                    if pilot_id != RHUtils.PILOT_ID_NONE:

                        pilot_obj = self._racecontext.rhdata.get_pilot(pilot_id)
                        callsign = pilot_obj.callsign if pilot_obj else None
                        split_ts_epoch_ms = data['timestamp']  # split timestamp (epoch ms since 1970-01-01)

                        # if secondary-timer clock was detected as not synchronized then apply correction
                        if self.timeDiffMedianMs != 0:
                            split_ts_epoch_ms -= self.timeDiffMedianMs
                        split_ts_epoch_str = RHTimeFns.epochMsToFormattedStr(split_ts_epoch_ms)

                        if not self.isActionMode:

                            # convert split timestamp (epoch ms since 1970-01-01) to equivalent local 'monotonic' time value
                            split_ts = split_ts_epoch_ms - self._racecontext.race.start_time_epoch_ms

                            # a speed after the pilot is done is called out but not stored
                            pilot_done_flag = bool(self._racecontext.race.get_node_finished_flag(node_index))

                            act_laps_list = self._racecontext.race.get_active_laps(late_lap_flag=True)[node_index]
                            lap_count = max(0, len(act_laps_list) - 1)
                            split_id = self.id

                            # get timestamp for last lap pass (including lap 0)
                            if len(act_laps_list) > 0:
                                last_lap_ts = act_laps_list[-1].lap_time_stamp
                                lap_split = self._racecontext.rhdata.get_lapSplits_by_lap(node_index, lap_count)

                                if len(lap_split) <= 0: # first split for this lap
                                    if split_id == 0:
                                        last_split_ts = last_lap_ts
                                    else:
                                        logger.debug('Ignoring (first) out-of-order split {} for node {}, time {}, pilot {}'.\
                                                     format(split_id+1, node_index+1, split_ts_epoch_str, callsign))
                                        last_split_ts = None
                                else:
                                    last_split_id = lap_split[-1].split_id
                                    if split_id > last_split_id:
                                        if split_id == last_split_id + 1:
                                            last_split_ts = lap_split[-1].split_time_stamp
                                        else:
                                            logger.debug('Ignoring split due to missing splits between {} and {} for node {}, time {}, pilot {}'.\
                                                         format(last_split_id+1, split_id+1, node_index+1, split_ts_epoch_str, callsign))
                                            last_split_ts = None
                                    else:
                                        logger.debug('Ignoring out-of-order split {} for node {}, time {}, pilot {}'.\
                                                     format(split_id+1, node_index+1, split_ts_epoch_str, callsign))
                                        last_split_ts = None
                            else:
                                logger.debug('Ignoring split {} before zero lap for node {}, time {}, pilot {}'.\
                                             format(split_id+1, node_index+1, split_ts_epoch_str, callsign))
                                last_split_ts = None

                            duration = int(self.info.get('toneDuration', 0))
                            if duration > 0:
                                frequency = int(self.info.get('toneFrequency', 0))
                                volume = int(self.info.get('toneVolume', 100))
                                toneType = self.info.get('toneType', 'square')
                                if frequency > 0 and volume > 0:
                                    self._racecontext.rhui.emit_play_beep_tone(duration, frequency, volume, toneType)

                            split_time = round(split_ts - last_split_ts, 3) if last_split_ts is not None else None

                            if split_time is not None and split_time <= 0.0:
                                logger.info('Ignoring split {} with non-positive time {} for node {}, time {}, pilot {}'.\
                                             format(split_id+1, split_time, node_index+1, split_ts_epoch_str, callsign))

                            elif split_time is not None:

                                split_speed = round(self.distance / float(split_time), 2) if self.distance > 0.0 else None
                                split_time_str = RHUtils.format_split_time_to_str(split_time, self._racecontext.serverconfig.get_item('UI', 'timeFormat'))
                                logger.info('Split pass record: Node {}, pilot {}, lap {}, split {}, time={} {}, speed={}' \
                                    .format(node_index+1, callsign, lap_count+1, split_id+1, split_time_str, split_ts_epoch_str, \
                                            ('{0:.2f}'.format(split_speed) if split_speed is not None else 'None')))

                                split_data = {
                                    'node_index': node_index,
                                    'pilot_id': pilot_id,
                                    'lap_id': lap_count,
                                    'split_id': split_id,
                                    'split_time_stamp': split_ts,
                                    'split_time': split_time,
                                    'split_time_formatted': split_time_str,
                                    'split_speed': split_speed,
                                    'time_callout_flag': self.timeCalloutFlag,
                                    'speed_callout_flag': self.speedCalloutFlag,
                                    'name_callout_flag': self.nameCalloutFlag
                                }

                                self._racecontext.rhdata.add_lapSplit(
                                        dict(split_data, split_speed=None) if pilot_done_flag else split_data)
                                self._racecontext.rhui.emit_split_pass_info(split_data)
                                eventStr = self.info.get('event')
                                if eventStr and len(eventStr) > 0:
                                    if self.parentNodeSet and self.parentNodeSet.Events:
                                        self.parentNodeSet.Events.trigger(eventStr, split_data)
                                    else:
                                        logger.warning("Secondary 'split' timer pass record without 'parentNodeSet' configured")

                            # if usual tracking (above) does not generate speed value, see about using saved timestamp from
                            #  previous split timer (to allow for speed callouts on practice runs between the split timers)
                            elif self.distance > 0.0 and isinstance(self.prevSecPassTStamps, dict) and len(self.prevSecPassTStamps) > 0:
                                last_split_ts = self.prevSecPassTStamps.get(node_index)  # timestamp from previous split timer
                                split_time = round(split_ts - last_split_ts, 3) if last_split_ts and last_split_ts > 0.0 else None
                                if split_time is not None and split_time <= 0.0:
                                    logger.info('Ignoring split {} (for speed) with non-positive time {} for node {}, time {}, pilot {}'.\
                                                 format(split_id+1, split_time, node_index+1, split_ts_epoch_str, callsign))
                                elif split_time is not None:
                                    split_speed = round(self.distance / float(split_time), 2)
                                    split_time_str = RHUtils.format_split_time_to_str(split_time, self._racecontext.serverconfig.get_item('UI', 'timeFormat'))
                                    logger.info('Split pass record (for speed): Node {}, pilot {}, lap {}, split {}, time={} {}, speed={}' \
                                            .format(node_index+1, callsign, lap_count+1, split_id+1, split_time_str, split_ts_epoch_str, \
                                                    ('{0:.2f}'.format(split_speed) if split_speed is not None else 'None')))
                                    duration = int(self.info.get('toneDuration', 0))
                                    if duration > 0:
                                        frequency = int(self.info.get('toneFrequency', 0))
                                        volume = int(self.info.get('toneVolume', 100))
                                        toneType = self.info.get('toneType', 'square')
                                        if frequency > 0 and volume > 0:
                                            self._racecontext.rhui.emit_play_beep_tone(duration, frequency, volume, toneType)
                                    split_data = {
                                        'node_index': node_index,
                                        'pilot_id': pilot_id,
                                        'lap_id': lap_count,
                                        'split_id': split_id,
                                        'split_time_stamp': split_ts,
                                        'split_time': split_time,
                                        'split_time_formatted': split_time_str,
                                        'split_speed': split_speed,
                                        'time_callout_flag': self.timeCalloutFlag,
                                        'speed_callout_flag': self.speedCalloutFlag,
                                        'name_callout_flag': self.nameCalloutFlag
                                    }
                                    if not pilot_done_flag:
                                        self._racecontext.race.add_split_speed_record(split_data)
                                    self._racecontext.rhui.emit_phonetic_split(split_data)
                                    eventStr = self.info.get('event')
                                    if eventStr and len(eventStr) > 0:
                                        if self.parentNodeSet and self.parentNodeSet.Events:
                                            self.parentNodeSet.Events.trigger(eventStr, split_data)
                                        else:
                                            logger.warning("Secondary 'split' timer (for speed) pass record without 'parentNodeSet' configured")

                            if self.nextSecObj:  # if next timer needs it then save timestamp in its object
                                self.nextSecObj.prevSecPassTStamps[node_index] = split_ts

                            # if there's a timestamp from a previous split timer saved, clear it now
                            if isinstance(self.prevSecPassTStamps, dict) and \
                                                  len(self.prevSecPassTStamps) > 0 and \
                                                  self.prevSecPassTStamps.get(node_index):
                                self.prevSecPassTStamps[node_index] = None

                        else:  # Action mode
                            minRepeatSecs = self.info.get('minRepeatSecs', 10)
                            if now_secs - self.actionPassTimes.get(node_index, 0) >= minRepeatSecs:
                                self.actionPassTimes[node_index] = now_secs
                                eventStr = self.info.get('event')
                                logger.info("Secondary 'action' timer pass record: Node {}, pilot_id {}, callsign {}, time {}, event='{}'".\
                                            format(node_index+1, pilot_id, callsign, split_ts_epoch_str, eventStr))
                                duration = int(self.info.get('toneDuration', 0))
                                if duration > 0:
                                    frequency = int(self.info.get('toneFrequency', 0))
                                    volume = int(self.info.get('toneVolume', 100))
                                    toneType = self.info.get('toneType', 'square')
                                    if frequency > 0 and volume > 0:
                                        self._racecontext.rhui.emit_play_beep_tone(duration, frequency, volume, toneType)
                                if eventStr and len(eventStr) > 0:
                                    if self.parentNodeSet and self.parentNodeSet.Events:
                                        self.parentNodeSet.Events.trigger(eventStr, {'node_index': node_index, 'pilot_id': pilot_id})
                                    else:
                                        logger.warning("Secondary 'action' timer pass record without 'parentNodeSet' configured")
                            else:
                                logger.info("Ignoring secondary 'action' timer pass record too soon after previous (limit={} secs): Node {}, pilot_id {}, callsign {}".\
                                            format(minRepeatSecs, node_index+1, pilot_id, callsign))

                    else:
                        logger.info('Split pass record dismissed: Node: {0}, no pilot on node'.format(node_index+1))

                else:
                    logger.info('Ignoring split {0} for node {1} because race not running'.format(self.id+1, node_index+1))

        except Exception:
            logger.exception("Error processing pass record from secondary {0} at {1}".format(self.id+1, self.address))

        try:
            # send message-ack back to secondary (but don't update 'lastContactTime' value)
            payload = {
                'messageType': 'pass_record',
                'messagePayload': data
            }
            self.sio.emit('cluster_message_ack', payload)
        except Exception:
            logger.exception("Error sending pass-record message acknowledgement to secondary {0} at {1}".\
                             format(self.id+1, self.address))

    def on_check_secondary_response(self, data):
        try:
            if self.lastContactTime > 0:
                nowTime = monotonic()
                self.lastContactTime = nowTime
                self.numContacts += 1
                transitTime = nowTime - self.lastCheckQueryTime if self.lastCheckQueryTime > 0 else 0
                # a zero transit time is accepted, as monotonic() on Windows advances only every 15.6 ms
                if self.lastCheckQueryTime > 0 and transitTime >= 0:
                    self.latencyAveragerObj.addItem(int(round(transitTime * 1000)))
                    if data:
                        secondaryTimestamp = data.get('timestamp', 0)
                        if secondaryTimestamp:
                            # calculate local-time value midway between before and after network query
                            localTimestamp = self.monotonic_to_epoch_millis(\
                                             self.lastCheckQueryTime + transitTime/2) \
                                             if self.monotonic_to_epoch_millis else 0
                            # calculate clock-time difference in ms and add to running median
                            self.timeDiffMedianObj.insert(int(round(secondaryTimestamp - localTimestamp)))
                            self.timeDiffMedianMs = self.timeDiffMedianObj.median()
                            return
                    logger.debug("Received check_secondary_response with no timestamp from secondary {0} at {1}".\
                                 format(self.id+1, self.address))
            else:
                logger.debug("Received check_secondary_response while disconnected from secondary {0} at {1}".\
                             format(self.id+1, self.address))
        except Exception:
            logger.exception("Error processing check-response from secondary {0} at {1}".\
                             format(self.id+1, self.address))

    def join_cluster_response(self, data):
        try:
            # 'auth_ok' is missing from secondaries without this check, so whether they need credentials is unknown
            auth_ok = data.get('auth_ok')
            if auth_ok is not True and not self.useAuthHeader and self.get_auth_headers():
                logger.info("Secondary {0} at {1} {2}; reconnecting with admin credentials".format(self.id+1, self.address, \
                            "requires admin credentials" if auth_ok is False else "does not report whether it needs admin credentials"))
                self.useAuthHeader = True
                self.authReconnectFlag = True
                gevent.spawn(self.do_sio_disconnect)
                return
            if auth_ok is False:
                if self.useAuthHeader:
                    logger.warning("Secondary {0} at {1} did not accept this timer's admin credentials; disconnecting (set 'username'/'password' for it in the secondary-timer config, then retry)".\
                                   format(self.id+1, self.address))
                else:
                    logger.warning("Secondary {0} at {1} requires admin credentials, but none are set for it; disconnecting (set 'username'/'password' for it in the secondary-timer config, then retry)".\
                                   format(self.id+1, self.address))
                self.authFailedFlag = True
                self.runningFlag = False  # worker thread exits, so no automatic retries
                if self._racecontext.rhui.emit_cluster_connect_change:
                    self._racecontext.rhui.emit_cluster_connect_change(False)
                gevent.spawn(self.do_sio_disconnect)
                return
            if not self.joinSettled:
                self.settle_join()
            infoStr = data.get('server_info')
            logger.debug("Server info from secondary {0} at {1}:  {2}".\
                         format(self.id+1, self.address, infoStr))
            infoDict = json.loads(infoStr)
            prgStrtEpchStr = infoDict.get('prog_start_epoch')
            newPrgStrtEpch = False
            try:
                prgStrtEpch = int(float(prgStrtEpchStr))
                if self.progStartEpoch == 0:
                    self.progStartEpoch = prgStrtEpch
                    newPrgStrtEpch = True
                    logger.debug("Initial 'prog_start_epoch' value for secondary {0}: {1}".\
                                format(self.id+1, prgStrtEpch))
                elif prgStrtEpch != self.progStartEpoch:
                    self.progStartEpoch = prgStrtEpch
                    newPrgStrtEpch = True
                    logger.info("New 'prog_start_epoch' value for secondary {0}: {1}; resetting 'timeDiff' median".\
                                format(self.id+1, prgStrtEpch))
                    self.timeDiffMedianObj = RunningMedian(self.TIMEDIFF_MEDIAN_SIZE)
            except ValueError as ex:
                logger.warning("Error parsing 'prog_start_epoch' value from secondary {0}: {1}".\
                            format(self.id+1, ex))
            # if first time connecting (or possible secondary restart) then check/warn about program version
            if newPrgStrtEpch or self.numDisconnects == 0:
                secondaryVerStr = infoDict.get('release_version')
                if secondaryVerStr:
                    if secondaryVerStr != self.server_release_version:
                        logger.warning("Different program version ('{0}') running on secondary {1} at {2}".\
                                    format(secondaryVerStr, self.id+1, self.address))
                else:
                    logger.warning("Unable to parse 'release_version' from secondary {0} at {1}".\
                                format(self.id+1, self.address))
        except Exception:
            logger.exception("Error processing join-cluster response from secondary {0} at {1}".\
                             format(self.id+1, self.address))
        try:
            # send message-ack back to secondary (but don't update 'lastContactTime' value)
            #  this tells secondary timer to expect future message-acks in response to 'pass_record' emits
            payload = { 'messageType': 'join_cluster_response' }
            self.sio.emit('cluster_message_ack', payload)
        except Exception:
            logger.exception("Error sending join-cluster message acknowledgement to secondary {0} at {1}".\
                             format(self.id+1, self.address))


class ClusterNodeSet:
    def __init__(self, Language, eventmanager):
        self._Language = Language
        self.secondaries = []
        self.splitSecondaries = []
        self.recEventsSecondaries = []
        self.Events = eventmanager
        self.eventActionsObj = None
        self.ClusterSendAckQueueObj = None

    def setEventActionsObj(self, eventActionsObj):
        self.eventActionsObj = eventActionsObj
        # add event-effects configured for action timers (if not already present)
        for secondary in self.splitSecondaries:
            if secondary.isActionMode or secondary.isSplitMode:
                event = secondary.info.get('event')
                effect = secondary.info.get('effect', 'speak')
                if event and (not eventActionsObj.containsAction(event)) and str(effect).lower() != 'none':
                    logger.info("Adding event '{}' for secondary action-mode timer {} at {}".\
                                format(event, secondary.id+1, secondary.address))
                    eventActionsObj.addEventAction(event, effect, \
                                              secondary.info.get('text', ''))

    def emit_cluster_msg_to_primary(self, SOCKET_IO, messageType, messagePayload, waitForAckFlag=True):
        '''Emits cluster message to primary timer.'''
        if not self.ClusterSendAckQueueObj:
            self.ClusterSendAckQueueObj = SendAckQueue(20, SOCKET_IO, logger)
        self.ClusterSendAckQueueObj.put(messageType, messagePayload, waitForAckFlag)

    def emit_cluster_ack_to_primary(self, messageType, messagePayload):
        '''Emits cluster message-acknowledge to primary timer.'''
        if self.ClusterSendAckQueueObj:
            self.ClusterSendAckQueueObj.ack(messageType, messagePayload)
        else:
            logger.warning("Received 'on_cluster_message_ack' message with no ClusterSendAckQueueObj setup")

    def emit_join_cluster_response(self, SOCKET_IO, serverInfoItems, authOk=None):
        '''Emits 'join_cluster_response' message to primary timer.'''
        payload = {
            'server_info': json.dumps(serverInfoItems)
        }
        if authOk is not None:
            payload['auth_ok'] = authOk
        self.emit_cluster_msg_to_primary(SOCKET_IO, 'join_cluster_response', payload, False)

    def has_joined_cluster(self):
        return True if self.ClusterSendAckQueueObj else False

    def init_repeater(self):
        self.Events.on(Evt.ALL, 'cluster', self.event_repeater, priority=75, unique=True)

    def event_repeater(self, args):
        try:
            # if there are cluster timers interested in events then emit it out to them
            if self.hasRecEventsSecondaries():
                # move eventName out of args payload and don't try to send callable objects
                payload = {
                    'evt_name': args['_eventName'],
                    'evt_args': {}
                }
                for key, val in args.items():
                    if key != '_eventName' and not callable(val):
                        if isinstance(val, Crossing):
                            payload['evt_args'][key] = asdict(val)
                        else:
                            payload['evt_args'][key] = copy.deepcopy(val)
                payload['evt_args'] = json.dumps(payload['evt_args'], default=lambda _: '<not serializiable>')
                self.emitEventTrigger(payload)
        except:
            logger.exception("Exception in 'Events.trigger()'")

    def shutdown(self):
        for secondary in self.secondaries:
            logger.debug("Setting 'runningFlag' to False on secondary timer {}".format(secondary.id+1))
            secondary.runningFlag = False

    def addSecondary(self, secondary):
        self.secondaries.append(secondary)
        if not secondary.isMirrorMode:  # secondary timer in 'split' or 'action' mode
            self.splitSecondaries.append(secondary)
        if secondary.recEventsFlag:
            self.recEventsSecondaries.append(secondary)
        secondary.parentNodeSet = self

    def hasSecondaries(self):
        return (len(self.secondaries) > 0)

    def hasRecEventsSecondaries(self):
        return (len(self.recEventsSecondaries) > 0)

    # return True if secondary is 'split' mode and is or has been connected
    def isSplitSecondaryAvailable(self, secondary_index):
        return (secondary_index < len(self.secondaries)) and \
                    self.secondaries[secondary_index].isSplitMode and \
                    (self.secondaries[secondary_index].lastContactTime > 0 or \
                     self.secondaries[secondary_index].numDisconnects > 0)

    def getSecondaryForIdVal(self, idVal):
        for secondary in self.secondaries:
            if secondary.id == idVal:
                return secondary
        return None
    
    def retrySecondary(self, secondary_id):
        secondary = self.getSecondaryForIdVal(secondary_id)
        if (secondary):
            if not secondary.runningFlag:
                logger.info("Retrying connection to secondary {} at {}".format(secondary.id+1, secondary.address))
                secondary.start_connection()
            else:
                logger.error("Attempted retry of running secondary {} at {} in ClusterNodeSet 'retrySecondary()'".\
                             format(secondary_id+1, secondary.address))
        else:
            logger.error("Secondary ID value ({}) out of bounds in ClusterNodeSet 'retrySecondary()'".\
                         format(secondary_id+1))

    def emit(self, event, data = None):
        for secondary in self.secondaries:
            gevent.spawn(secondary.emit, event, data)

    def resendFrequencies(self):
        '''Has each split secondary sent the current profile's frequencies, within a second or once it reconnects.'''
        for secondary in self.splitSecondaries:
            secondary.freqsSentFlag = False

    def emitToSplits(self, event, data=None, addTimeCorrFlag=False):
        for secondary in self.splitSecondaries:
            sec_data = data
            if addTimeCorrFlag and type(data) is dict:
                sec_data = dict(data)  # own copy, as each secondary has its own correction
                sec_data['correction_ms'] = secondary.timeDiffMedianMs
            gevent.spawn(secondary.emit, event, sec_data)

    def emitEventTrigger(self, data = None):
        for secondary in self.recEventsSecondaries:
            sec_data = data
            if type(data) is dict:
                sec_data = dict(data)  # own copy with this secondary's clock correction, used by mirrors at race stage
                sec_data['correction_ms'] = secondary.timeDiffMedianMs
            gevent.spawn(secondary.emit, 'cluster_event_trigger', sec_data)

    def getClusterStatusInfo(self):
        nowTime = monotonic()
        payload = []
        for secondary in self.secondaries:
            upTimeSecs = int(round(nowTime - secondary.firstContactTime)) if secondary.lastContactTime > 0 else 0
            downTimeSecs = int(round(secondary.secsSinceDisconnect)) if secondary.lastContactTime <= 0 else 0
            totalUpSecs = secondary.totalUpTimeSecs + upTimeSecs
            totalDownSecs = secondary.totalDownTimeSecs + downTimeSecs
            if secondary.lastContactTime >= 0:
                lastContactStr = str(int(nowTime-secondary.lastContactTime)) + "s"
            else:
                if secondary.authFailedFlag:
                    lastContactStr = "<button class=\"retry_secondary\" data-secondary_id=\"" + \
                            str(secondary.id) + "\">" + self.__("Auth failed - click to retry") + "</button>"
                elif secondary.numDisconnects > 0:
                    lastContactStr = self.__("connection lost")
                else:
                    if secondary.runningFlag:
                        lastContactStr = self.__("never connected")
                    else:
                        lastContactStr = "<button class=\"retry_secondary\" data-secondary_id=\"" + \
                                str(secondary.id) + "\">" + self.__("Not found - click to retry") + "</button>"
            payload.append(
                {'address': secondary.address, \
                 'modeIndicator': ((self.__('Mirror') if secondary.isMirrorMode else self.__('Split')) if not secondary.isActionMode else self.__('Action')), \
                 'minLatencyMs':  secondary.latencyAveragerObj.minVal, \
                 'avgLatencyMs': secondary.latencyAveragerObj.getIntAvgVal(), \
                 'maxLatencyMs': secondary.latencyAveragerObj.maxVal, \
                 'lastLatencyMs': secondary.latencyAveragerObj.lastVal, \
                 'numDisconnects': secondary.numDisconnects, \
                 'numContacts': secondary.numContacts, \
                 'timeDiffMs': secondary.timeDiffMedianMs, \
                 'upTimeSecs': upTimeSecs, \
                 'downTimeSecs': downTimeSecs, \
                 'availability': round((100.0*totalUpSecs/(totalUpSecs+totalDownSecs) \
                                       if totalUpSecs+totalDownSecs > 0 else 0), 1), \
                 'last_contact': lastContactStr
                 })
        return {'secondaries': payload}

    def doClusterRaceStart(self):
        for secondary in self.secondaries:
            secondary.numDisconnsDuringRace = 0
            secondary.prevSecPassTStamps = {}  # clear split timestamps from previous race
            if secondary.lastContactTime > 0:
                logger.info("Connected at race start to " + secondary.get_log_str())
                if abs(secondary.timeDiffMedianMs) > SecondaryNode.TIMEDIFF_WARNING_THRESH_MS:
                    logger.info("Secondary {0} clock not synchronized with primary, timeDiff={1}ms".\
                                format(secondary.id+1, secondary.timeDiffMedianMs))
                else:
                    logger.debug("Secondary {0} clock synchronized OK with primary, timeDiff={1}ms".\
                                 format(secondary.id+1, secondary.timeDiffMedianMs))
            elif secondary.numDisconnects > 0:
                logger.warning("Secondary {0} not connected at race start".format(secondary.id+1))

    def doClusterRaceStop(self):
        for secondary in self.secondaries:
            if secondary.lastContactTime > 0:
                logger.info("Connected at race stop to " + secondary.get_log_str(stoppedRaceFlag=True))
            elif secondary.numDisconnects > 0:
                logger.warning("Not connected at race stop to " + secondary.get_log_str(stoppedRaceFlag=True))

    def __(self, *args, **kwargs):
        return self._Language.__(*args, **kwargs)

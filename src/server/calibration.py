'''Seat calibration adjustment

Suggest: suggest_for_pilotrun(), suggest_for_seat()
    EnterAt/ExitAt and laps worked out from the RSSI history; nothing is changed.
Apply: auto_adjust_pilotrun(), auto_adjust_seat()
    Sets the suggested levels and updates the laps.
Undo: undo_auto_adjust_pilotrun(), undo_auto_adjust_seat()
    Restores what the last apply changed.

'pilotrun' is a saved run and 'seat' is a seat of the current race. Each returns (result, None) or
(None, NoSuggestion reason); the result is a Suggestion for suggest, an AdjustResult for apply and undo.

auto_calibrate() is the separate adaptive calibration, which reuses levels from earlier races.
The signal analysis is in calibration_analysis.py.
'''

import logging
import json
import math
import RHUtils
import frequencies
from eventmanager import Evt
from RHUtils import catchLogExceptionsWrapper
from filtermanager import Flt
import gevent
import Results
from dataclasses import dataclass, field
from time import monotonic
from Database import LapSource
from RHRace import RaceStatus
from FlaskAppObj import APP
from calibration_analysis import AUTO_CAL, IGNORE_LOWER_PEAKS, NoSuggestion, suggest_calibration

logger = logging.getLogger(__name__)

def _pass_peak_only(marshal_type):
    from BaseHardwareInterface import MarshalType  # the interface path is added after this module loads
    return marshal_type == MarshalType.PASS_PEAK_ONLY

def _lap_limit(race_format):
    # in an individual first-to-laps race the pilot is done at the winning lap, counted from the
    #  holeshot unless the format starts on the first lap
    from RHRace import RacingMode, StartBehavior, WinCondition  # imported here as RHRace imports much of the server
    if not race_format or race_format.team_racing_mode != RacingMode.INDIVIDUAL or \
            race_format.win_condition != WinCondition.FIRST_TO_LAP_X or not race_format.number_laps_win:
        return 0
    return race_format.number_laps_win + (0 if race_format.start_behavior == StartBehavior.FIRST_LAP else 1)

@dataclass
class AdjustResult:
    '''What an auto adjustment, or its undo, changed.'''
    enter_at: int
    exit_at: int
    mode: str        # 'replace' if the lap list was replaced, 'recover' if missed laps were added
    lap_count: int   # counted laps after the change
    laps_added: int  # change in the number of counted laps
    recovered_laps: list = field(default_factory=list)  # laps added in 'recover' mode

def _count_active(laps):
    return sum(1 for lap in laps if not _lap_value(lap, 'deleted'))

def _lap_value(lap, name):
    # laps are dicts, or Crossing and SavedRaceLap objects
    return lap[name] if isinstance(lap, dict) and name in lap else getattr(lap, name, None)

def _lap_snapshot(laps):
    '''Copies of the laps, as replace_laps() and resave_pilotrun() take them.'''
    return [{name: _lap_value(lap, name) for name in
             ('lap_time_stamp', 'lap_time', 'lap_time_formatted', 'peak_rssi', 'source', 'deleted')} for lap in laps]

def _with_lap_times(laps):
    '''Laps sorted by time stamp, with lap times as the Marshal page gives them.'''
    laps = sorted(laps, key=lambda lap: lap['lap_time_stamp'])
    last_stamp = None
    for lap in laps:
        if lap['deleted']:
            lap['lap_time'] = 0
        else:
            lap['lap_time'] = lap['lap_time_stamp'] - last_stamp if last_stamp is not None else lap['lap_time_stamp']
            last_stamp = lap['lap_time_stamp']
    return laps

def _replacement_laps(suggested_laps, current_laps):
    '''The suggestion's recalculated laps plus the current manual and API laps, as the Marshal page's recalculation gives.'''
    laps = [{'lap_time_stamp': lap['lap_time_stamp'], 'peak_rssi': lap.get('peak_rssi'),
             'source': LapSource.RECALC, 'deleted': lap['deleted']} for lap in suggested_laps]
    laps += [{'lap_time_stamp': _lap_value(lap, 'lap_time_stamp'), 'peak_rssi': _lap_value(lap, 'peak_rssi'),
              'source': _lap_value(lap, 'source'), 'deleted': bool(_lap_value(lap, 'deleted'))}
             for lap in current_laps if _lap_value(lap, 'source') in (LapSource.MANUAL, LapSource.API)]
    return _with_lap_times(laps)

def _adjust_result(enter_at, exit_at, mode, laps, previous_count, recovered_laps=()):
    lap_count = _count_active(laps)
    return AdjustResult(enter_at, exit_at, mode, lap_count, lap_count - previous_count, list(recovered_laps))

class Calibration:
    def __init__(self, racecontext):
        self._racecontext = racecontext
        self._undo = {}  # levels and laps from before the last auto adjustment, by ('seat', index) or ('run', id)

    @catchLogExceptionsWrapper
    def set_enter_at_level(self, seat_index, enter_at_level_input, emit_levels=True):
        '''Set node enter-at level.'''
        enter_at_level = int(enter_at_level_input or 0)

        if seat_index < 0 or seat_index >= self._racecontext.race.num_nodes:
            logger.info('Unable to set enter-at ({0}) on node {1}; node index out of range'.format(enter_at_level, seat_index+1))
            return

        if not enter_at_level:
            logger.info('Node enter-at set null; getting from node: Node {0}'.format(seat_index+1))
            enter_at_level = self._racecontext.interface.nodes[seat_index].enter_at_level

        profile = self._racecontext.race.profile
        enter_ats = json.loads(profile.enter_ats)

        # handle case where more nodes were added
        while seat_index >= len(enter_ats["v"]):
            enter_ats["v"].append(None)

        enter_ats["v"][seat_index] = enter_at_level

        profile = self._racecontext.rhdata.alter_profile({
            'profile_id': profile.id,
            'enter_ats': enter_ats
            })
        self._racecontext.race.profile = profile

        self._racecontext.interface.set_enter_at_level(seat_index, enter_at_level)

        self._racecontext.events.trigger(Evt.ENTER_AT_LEVEL_SET, {
            'nodeIndex': seat_index,
            'enter_at_level': enter_at_level,
            })

        logger.info('Node enter-at set: Node {0} Level {1}'.format(seat_index+1, enter_at_level))
        if emit_levels:
            self._racecontext.rhui.emit_enter_and_exit_at_levels()

    @catchLogExceptionsWrapper
    def set_exit_at_level(self, seat_index, exit_at_level_input, emit_levels=True):
        '''Set node exit-at level.'''
        exit_at_level = int(exit_at_level_input or 0)

        if seat_index < 0 or seat_index >= self._racecontext.race.num_nodes:
            logger.info('Unable to set exit-at ({0}) on node {1}; node index out of range'.format(exit_at_level, seat_index+1))
            return

        if not exit_at_level:
            logger.info('Node exit-at set null; getting from node: Node {0}'.format(seat_index+1))
            exit_at_level = self._racecontext.interface.nodes[seat_index].exit_at_level

        profile = self._racecontext.race.profile
        exit_ats = json.loads(profile.exit_ats)

        # handle case where more nodes were added
        while seat_index >= len(exit_ats["v"]):
            exit_ats["v"].append(None)

        exit_ats["v"][seat_index] = exit_at_level

        profile = self._racecontext.rhdata.alter_profile({
            'profile_id': profile.id,
            'exit_ats': exit_ats
            })
        self._racecontext.race.profile = profile

        self._racecontext.interface.set_exit_at_level(seat_index, exit_at_level)

        self._racecontext.events.trigger(Evt.EXIT_AT_LEVEL_SET, {
            'nodeIndex': seat_index,
            'exit_at_level': exit_at_level,
            })

        logger.info('Node exit-at set: Node {0} Level {1}'.format(seat_index+1, exit_at_level))
        if emit_levels:
            self._racecontext.rhui.emit_enter_and_exit_at_levels()

    def hardware_set_all_enter_ats(self, enter_at_levels):
        '''send update to nodes'''
        logger.debug("Sending enter-at values to nodes: " + str(enter_at_levels))
        for idx in range(self._racecontext.race.num_nodes):
            if enter_at_levels[idx]:
                self._racecontext.interface.set_enter_at_level(idx, enter_at_levels[idx])
            else:
                self.set_enter_at_level(idx, self._racecontext.interface.nodes[idx].enter_at_level)

    def hardware_set_all_exit_ats(self, exit_at_levels):
        '''send update to nodes'''
        logger.debug("Sending exit-at values to nodes: " + str(exit_at_levels))
        for idx in range(self._racecontext.race.num_nodes):
            if exit_at_levels[idx]:
                self._racecontext.interface.set_exit_at_level(idx, exit_at_levels[idx])
            else:
                self.set_exit_at_level(idx, self._racecontext.interface.nodes[idx].exit_at_level)

    def auto_calibrate(self):
        ''' Apply best tuning values to nodes '''
        if self._racecontext.race.current_heat == RHUtils.HEAT_ID_NONE:
            logger.debug('Skipping auto calibration; server in practice mode')
            return None

        for seat_index, node in enumerate(self._racecontext.interface.nodes):
            calibration = self.find_best_calibration_values(node, seat_index)

            if node.enter_at_level is not calibration['enter_at_level']:
                self.set_enter_at_level(seat_index, calibration['enter_at_level'], emit_levels=False)

            if node.exit_at_level is not calibration['exit_at_level']:
                self.set_exit_at_level(seat_index, calibration['exit_at_level'], emit_levels=False)

        logger.info('Updated calibration with best discovered values')
        self._racecontext.rhui.emit_enter_and_exit_at_levels()  # one broadcast for all nodes

    def find_best_calibration_values(self, node, seat_index):
        ''' Search race history for best tuning values '''

        # get commonly used values
        heat = self._racecontext.rhdata.get_heat(self._racecontext.race.current_heat)
        pilot = self._racecontext.rhdata.get_pilot_from_heatNode(self._racecontext.race.current_heat, seat_index)
        current_class = heat.class_id
        races = self._racecontext.rhdata.get_savedRaceMetas()
        races.sort(key=lambda x: x.id, reverse=True)
        pilotRaces = self._racecontext.rhdata.get_savedPilotRaces()
        pilotRaces.sort(key=lambda x: x.id, reverse=True)
        # get ids of pilot races with at least one non-deleted lap
        lapPilotRaceIds = {lap.pilotrace_id for lap in self._racecontext.rhdata.get_active_savedRaceLaps()}

        # test for disabled node
        if pilot is RHUtils.PILOT_ID_NONE or node.frequency is RHUtils.FREQUENCY_ID_NONE:
            logger.debug('Node {0} calibration: skipping disabled node'.format(node.index+1))
            return {
                'enter_at_level': node.enter_at_level,
                'exit_at_level': node.exit_at_level
            }

        # test for same heat, same node
        for race in races:
            if race.heat_id == heat.id:
                for pilotRace in pilotRaces:
                    if pilotRace.race_id == race.id and \
                        pilotRace.node_index == seat_index and \
                        pilotRace.frequency == node.frequency and \
                        pilotRace.id in lapPilotRaceIds:
                        logger.debug('Node {0} calibration: found same pilot+node in same heat'.format(node.index+1))
                        return {
                            'enter_at_level': pilotRace.enter_at,
                            'exit_at_level': pilotRace.exit_at
                        }
                break

        # test for same class, same pilot, same node
        for race in races:
            if race.class_id == current_class:
                for pilotRace in pilotRaces:
                    if pilotRace.race_id == race.id and \
                        pilotRace.node_index == seat_index and \
                        pilotRace.pilot_id == pilot and \
                        pilotRace.frequency == node.frequency and \
                        pilotRace.id in lapPilotRaceIds:
                        logger.debug('Node {0} calibration: found same pilot+node in other heat with same class'.format(node.index+1))
                        return {
                            'enter_at_level': pilotRace.enter_at,
                            'exit_at_level': pilotRace.exit_at
                        }
                break

        # test for same pilot, same node
        for pilotRace in pilotRaces:
            if pilotRace.node_index == seat_index and \
                pilotRace.pilot_id == pilot and \
                pilotRace.frequency == node.frequency and \
                pilotRace.id in lapPilotRaceIds:
                logger.debug('Node {0} calibration: found same pilot+node in other heat with other class'.format(node.index+1))
                return {
                    'enter_at_level': pilotRace.enter_at,
                    'exit_at_level': pilotRace.exit_at
                }

        # test for same node
        for pilotRace in pilotRaces:
            if pilotRace.node_index == seat_index and \
                pilotRace.frequency == node.frequency and \
                pilotRace.id in lapPilotRaceIds:
                logger.debug('Node {0} calibration: found same node in other heat'.format(node.index+1))
                return {
                    'enter_at_level': pilotRace.enter_at,
                    'exit_at_level': pilotRace.exit_at
                }

        # fallback
        logger.debug('Node {0} calibration: no calibration hints found, no change'.format(node.index+1))
        context = {
            'seat_index': seat_index,
            'pilot': pilot,
            'enter_at_level': node.enter_at_level,
            'exit_at_level': node.exit_at_level
        }
        context = self._racecontext.filters.run_filters(Flt.CALIBRATION_FALLBACK, context, {
            'heat_id': heat.id,
            'pilot_id': pilot,
            'class_id': heat.class_id
        })
        return {
            'enter_at_level': context['enter_at_level'],
            'exit_at_level': context['exit_at_level']
        }
    

    def suggest_for_pilotrun(self, pilotrace_id):
        '''Suggested EnterAt/ExitAt for a saved pilot run: (suggestion, None) or (None, NoSuggestion reason).'''
        rhdata = self._racecontext.rhdata
        pilotrace = rhdata.get_savedPilotRace(pilotrace_id)
        race_meta = rhdata.get_savedRaceMeta(pilotrace.race_id) if pilotrace else None
        if not race_meta:
            return None, NoSuggestion.NOT_FOUND
        if _pass_peak_only(pilotrace.marshal_type):
            return None, NoSuggestion.PASS_PEAK_ONLY
        if not pilotrace.history_values:
            return None, NoSuggestion.NO_HISTORY
        # a secondary timer saves its races with no format
        race_format = rhdata.get_raceFormat(race_meta.format_id)
        label = self._run_label(race_meta.heat_id, 'Round {}'.format(race_meta.round_id), pilotrace.pilot_id,
                                pilotrace.node_index, pilotrace.frequency)
        return self._suggest(json.loads(pilotrace.history_values), json.loads(pilotrace.history_times),
                             race_meta.start_time, race_format, label)

    def suggest_for_seat(self, seat_index):
        '''Suggested EnterAt/ExitAt for a seat in the current (stopped, unsaved) race: (suggestion, None) or (None, reason).'''
        race = self._racecontext.race
        if seat_index < 0 or seat_index >= race.num_nodes:
            return None, NoSuggestion.NOT_FOUND
        node = self._racecontext.interface.nodes[seat_index]
        if _pass_peak_only(self._racecontext.interface.node_map[seat_index].interface.marshal_type):
            return None, NoSuggestion.PASS_PEAK_ONLY
        label = self._run_label(race.current_heat, 'current race', race.node_pilots.get(seat_index),
                                seat_index, node.frequency)
        return self._suggest(node.history_values, node.history_times, race.start_time_monotonic,
                             race.format, label)

    def _run_label(self, heat_id, round_name, pilot_id, node_index, frequency):
        # the pilot run as the Marshal page names it, e.g. 'Qualifying 2 Round 7 Novacore.r1 (1) - R1 5658'
        try:
            rhdata = self._racecontext.rhdata
            heat = rhdata.get_heat(heat_id) if heat_id and heat_id != RHUtils.HEAT_ID_NONE else None
            pilot = rhdata.get_pilot(pilot_id) if pilot_id and pilot_id != RHUtils.PILOT_ID_NONE else None
            label = ' '.join(part for part in (heat.display_name if heat else 'Practice', round_name,
                                               pilot.callsign if pilot else '', '({})'.format(node_index + 1)) if part)
            if frequency:
                band_channel = None
                profile_freqs = json.loads(self._racecontext.race.profile.frequencies)
                if frequency == profile_freqs['f'][node_index] and profile_freqs['b'][node_index] and \
                        profile_freqs['c'][node_index]:
                    band_channel = '{}{}'.format(profile_freqs['b'][node_index], profile_freqs['c'][node_index])
                else:
                    band, channel = frequencies.band_channel_for(frequency)
                    if band:
                        band_channel = '{}{}'.format(band, channel)
                label += ' - {}'.format('{} {}'.format(band_channel, frequency) if band_channel else frequency)
            return label
        except Exception:
            return 'node {}'.format(node_index + 1)

    def _suggest(self, values, times, start_time, race_format, label):
        logger.debug('Auto calibration for {}'.format(label))
        rhdata = self._racecontext.rhdata
        # with no format there is no race time, so no laps count as late
        unlimited_time = race_format.unlimited_time if race_format else True
        race_time_sec = race_format.race_time_sec if race_format else 0
        result, reason = suggest_calibration(values, times, start_time, unlimited_time, race_time_sec,
                                     rhdata.get_optionInt('MinLapSec') * 1000,
                                     self._racecontext.serverconfig.get_item_int('TIMING', 'MinLapBehavior'),
                                     rhdata.get_optionInt('MinFirstCrossingSec') * 1000, _lap_limit(race_format))
        if result:
            logger.info('Calibration suggestion for {}: EnterAt {}, ExitAt {}, band {}-{}, {} laps'.format(
                label, result.enter_at, result.exit_at, result.band[0], result.band[1], result.lap_count))
        else:
            logger.info('No calibration suggestion for {}: {}'.format(label, reason))
        return result, reason

    def auto_adjust_pilotrun(self, pilotrace_id):
        '''Applies the suggested EnterAt/ExitAt and recalculated laps to a saved pilot run, keeping its manual
           and API laps: (result, None) or (None, NoSuggestion reason).'''
        suggestion, reason = self.suggest_for_pilotrun(pilotrace_id)
        if not suggestion:
            return None, reason
        rhdata = self._racecontext.rhdata
        pilotrace = rhdata.get_savedPilotRace(pilotrace_id)
        current_laps = rhdata.get_savedRaceLaps_by_savedPilotRace(pilotrace_id)
        undo = {'enter_at': pilotrace.enter_at, 'exit_at': pilotrace.exit_at, 'laps': _lap_snapshot(current_laps)}
        laps = _replacement_laps(suggestion.laps, current_laps)
        enter_at, exit_at = suggestion.enter_at, suggestion.exit_at
        node_index = self._run_node_index(pilotrace)
        if node_index is not None:
            node = self._racecontext.interface.nodes[node_index]
            undo.update({'node_index': node_index, 'node_enter_at': node.enter_at_level,
                         'node_exit_at': node.exit_at_level})
        if not self._resave_pilotrun(pilotrace_id, enter_at, exit_at, laps,
                                     'EnterAt/ExitAt adjusted for {0} Round {1} / {2}: EnterAt {3}, ExitAt {4}',
                                     enter_at, exit_at):
            return None, NoSuggestion.NOT_FOUND
        if node_index is not None:
            self._set_levels_after_crossing(node_index, enter_at, exit_at)
            logger.info('Auto adjusted node {}: EnterAt {}, ExitAt {} (from saved run {})'.format(
                node_index + 1, enter_at, exit_at, pilotrace_id))
        self._undo[('run', pilotrace_id)] = undo
        return _adjust_result(enter_at, exit_at, 'replace', laps, _count_active(undo['laps'])), None

    def undo_auto_adjust_pilotrun(self, pilotrace_id):
        '''Restores a saved pilot run to before its last auto adjustment: (result, None) or (None, NoSuggestion reason).'''
        undo = self._undo.pop(('run', pilotrace_id), None)
        if not undo:
            return None, NoSuggestion.NOTHING_TO_UNDO
        previous_laps = self._racecontext.rhdata.get_savedRaceLaps_by_savedPilotRace(pilotrace_id)
        previous_count = _count_active(previous_laps)
        node_index = undo.get('node_index')
        if node_index is not None and node_index >= self._racecontext.race.num_nodes:
            logger.warning('Undo of auto adjust of saved run {}: node {} out of range; node levels not restored'.format(
                pilotrace_id, node_index + 1))
            node_index = None
        if node_index is not None:
            node_levels = (undo['node_enter_at'], undo['node_exit_at'])
        else:
            node_levels = (undo['enter_at'], undo['exit_at'])
        if not self._resave_pilotrun(pilotrace_id, undo['enter_at'], undo['exit_at'], undo['laps'],
                                     'EnterAt/ExitAt restored for {0} Round {1} / {2}: EnterAt {3}, ExitAt {4}',
                                     *node_levels):
            return None, NoSuggestion.NOT_FOUND
        if node_index is not None:
            self._set_levels_after_crossing(node_index, *node_levels)
            logger.info('Undid auto adjustment of node {}: EnterAt {}, ExitAt {} (from saved run {})'.format(
                node_index + 1, node_levels[0], node_levels[1], pilotrace_id))
        return _adjust_result(undo['enter_at'], undo['exit_at'], 'replace', undo['laps'], previous_count), None

    def auto_adjust_seat(self, seat_index):
        '''Applies the suggested EnterAt/ExitAt to a seat of the current race, saved to the profile. In a running race
           only the passes the seat has no lap for are added, and with none to add nothing is changed; in a stopped
           race the laps are replaced by the recalculated laps plus the manual and API laps. Returns (result, None)
           or (None, NoSuggestion reason).'''
        race = self._racecontext.race
        if race.race_status not in (RaceStatus.RACING, RaceStatus.DONE):
            return None, NoSuggestion.NOT_RACING
        suggestion, reason = self.suggest_for_seat(seat_index)
        if not suggestion:
            return None, reason
        node = self._racecontext.interface.nodes[seat_index]
        current_laps = race.node_laps.get(seat_index) or []
        undo = {'start_time': race.start_time_monotonic, 'enter_at': node.enter_at_level, 'exit_at': node.exit_at_level}
        enter_at, exit_at = suggestion.enter_at, suggestion.exit_at
        if race.race_status == RaceStatus.RACING:
            previous_count = _count_active(current_laps)
            undo['stamps'], undo['replaced'] = self._recover_laps(seat_index, suggestion.laps, node.history_times)
            if not undo['stamps']:
                logger.info('Auto adjust of node {}: no missed lap to recover; levels unchanged'.format(seat_index + 1))
                return None, NoSuggestion.NO_MISSED_LAP
            self._set_levels_after_crossing(seat_index, enter_at, exit_at)
            result = _adjust_result(enter_at, exit_at, 'recover', race.node_laps.get(seat_index) or [],
                                    previous_count, self._lap_summaries(seat_index, undo['stamps']))
        else:
            undo['laps'] = _lap_snapshot(current_laps)
            laps = _replacement_laps(suggestion.laps, current_laps)
            self._set_levels(seat_index, enter_at, exit_at)
            race.replace_laps({'seat': seat_index, 'laps': laps})
            result = _adjust_result(enter_at, exit_at, 'replace', laps, _count_active(undo['laps']))
        self._undo[('seat', seat_index)] = undo
        logger.info('Auto adjusted node {}: EnterAt {}, ExitAt {}, {} laps added ({})'.format(
            seat_index + 1, enter_at, exit_at, result.laps_added, result.mode))
        return result, None

    def undo_auto_adjust_seat(self, seat_index):
        '''Restores a seat of the current race to before its last auto adjustment, keeping laps recorded since:
           (result, None) or (None, NoSuggestion reason).'''
        race = self._racecontext.race
        undo = self._undo.get(('seat', seat_index))
        if not undo or undo['start_time'] != race.start_time_monotonic or \
                race.race_status not in (RaceStatus.RACING, RaceStatus.DONE):
            return None, NoSuggestion.NOTHING_TO_UNDO
        del self._undo[('seat', seat_index)]
        laps = race.node_laps.get(seat_index) or []
        previous_count = _count_active(laps)
        if 'stamps' in undo:
            mode = 'recover'
            for idx, lap in enumerate(laps):
                if lap.deleted and lap.source != LapSource.RECALC and lap.lap_time_stamp in undo['replaced']:
                    race.restore_deleted_lap(seat_index, idx, update_race_state=False)
            indexes = [idx for idx, lap in enumerate(laps) if lap.source == LapSource.RECALC and not lap.deleted
                       and lap.lap_time_stamp in undo['stamps']]
            for count, idx in enumerate(indexes, 1):
                race.delete_lap(seat_index, idx, update_race_state=(count == len(indexes)))
            self._set_levels_after_crossing(seat_index, undo['enter_at'], undo['exit_at'])
        else:
            mode = 'replace'
            self._set_levels(seat_index, undo['enter_at'], undo['exit_at'])
            race.replace_laps({'seat': seat_index, 'laps': undo['laps']})
        laps = race.node_laps.get(seat_index) or []
        logger.info('Undid auto adjustment of node {}: EnterAt {}, ExitAt {}'.format(
            seat_index + 1, undo['enter_at'], undo['exit_at']))
        return _adjust_result(undo['enter_at'], undo['exit_at'], mode, laps, previous_count), None

    def _recover_laps(self, seat_index, suggested_laps, history_times):
        '''Inserts the suggested passes the seat has no lap for; returns their time stamps, and those of the laps
           deleted for having a lower peak within the minimum lap time of one.'''
        race = self._racecontext.race
        min_lap_ms = self._racecontext.rhdata.get_optionInt('MinLapSec') * 1000
        min_lap_behavior = self._racecontext.serverconfig.get_item_int('TIMING', 'MinLapBehavior')
        settled_end = history_times[-1] - AUTO_CAL['LIVE_SETTLE_S'] if history_times else -math.inf
        match_ms = AUTO_CAL['HOLESHOT_MATCH_S'] * 1000
        laps = race.node_laps.get(seat_index) or []
        missed = []
        replaced = []
        keep_highest = min_lap_behavior == IGNORE_LOWER_PEAKS
        if keep_highest:
            suggested_laps = sorted(suggested_laps, key=lambda lap: lap.get('peak_rssi', 0), reverse=True)
        def replaceable(other, lap):
            # a lap timed by the node with a lower peak, while the pilot has not finished
            return keep_highest and other.source == LapSource.REALTIME and other.peak_rssi and \
                other.peak_rssi < lap['peak_rssi'] and not race.get_node_finished_flag(seat_index)
        for lap in suggested_laps:
            stamp = lap['lap_time_stamp']
            if lap['deleted'] or lap.get('open') or lap['crossingEnd'] > settled_end:
                continue
            # a lap near it, deleted or not, is the same pass
            if any(abs(other.lap_time_stamp - stamp) <= match_ms for other in laps):
                continue
            close = [other for other in laps if not other.deleted and
                     abs(other.lap_time_stamp - stamp) < min_lap_ms] if min_lap_behavior else []
            if not all(replaceable(other, lap) for other in close):
                continue
            if min_lap_behavior and any(abs(other['lap_time_stamp'] - stamp) < min_lap_ms for other in missed):
                continue
            missed.append(lap)
            replaced += [other for other in close if other not in replaced]
        missed.sort(key=lambda lap: lap['lap_time_stamp'])
        for other in replaced:
            race.delete_lap(seat_index, race.node_laps[seat_index].index(other), update_race_state=False)
        for count, lap in enumerate(missed, 1):
            race.insert_lap(seat_index, lap['lap_time_stamp'], LapSource.RECALC, peak_rssi=lap.get('peak_rssi'),
                            update_race_state=(count == len(missed)))
        return [lap['lap_time_stamp'] for lap in missed], [lap.lap_time_stamp for lap in replaced]

    def _lap_summaries(self, seat_index, stamps):
        '''The laps with these time stamps still present, in time stamp order, numbered as the Run page shows them.'''
        race = self._racecontext.race
        laps = sorted((lap for lap in race.node_laps.get(seat_index) or []
                       if lap.lap_time_stamp in stamps and not lap.deleted), key=lambda lap: lap.lap_time_stamp)
        # a late lap shows as -1 on the Run page
        return [{'lap_number': -1 if lap.late_lap else race.get_displayed_lap_number(lap.lap_number),
                 'lap_time': lap.lap_time, 'lap_time_formatted': lap.lap_time_formatted,
                 'lap_time_stamp': lap.lap_time_stamp} for lap in laps]

    def _set_levels(self, seat_index, enter_at, exit_at):
        # ExitAt first when lowering, so ExitAt stays below EnterAt
        if enter_at < self._racecontext.interface.nodes[seat_index].exit_at_level:
            self.set_exit_at_level(seat_index, exit_at, emit_levels=False)
            self.set_enter_at_level(seat_index, enter_at, emit_levels=False)
        else:
            self.set_enter_at_level(seat_index, enter_at, emit_levels=False)
            self.set_exit_at_level(seat_index, exit_at, emit_levels=False)
        self._racecontext.rhui.emit_enter_and_exit_at_levels()

    def _set_levels_after_crossing(self, seat_index, enter_at, exit_at):
        '''Sets the levels now, or when the node's current crossing ends.'''
        node = self._racecontext.interface.nodes[seat_index]
        if not node.crossing_flag:
            self._set_levels(seat_index, enter_at, exit_at)
            return

        @catchLogExceptionsWrapper
        def set_when_crossing_ends():
            deadline = monotonic() + AUTO_CAL['MAX_CROSSING_S']
            while node.crossing_flag and monotonic() < deadline:
                gevent.sleep(0.1)
            with APP.app_context():
                with self._racecontext.rhdata.get_db_session_handle():
                    self._set_levels(seat_index, enter_at, exit_at)

        gevent.spawn(set_when_crossing_ends)

    def _run_node_index(self, pilotrace):
        '''The pilot run's node index, or None when out of range for the current node count.'''
        node_index = pilotrace.node_index
        if node_index is None or not 0 <= node_index < self._racecontext.race.num_nodes:
            logger.warning('Auto adjust of saved run {}: node {} out of range; node levels not set'.format(
                pilotrace.id, node_index + 1 if isinstance(node_index, int) else node_index))
            return None
        return node_index

    def _resave_pilotrun(self, pilotrace_id, enter_at, exit_at, laps, message, message_enter_at, message_exit_at):
        '''Saves the levels and laps to the pilot run, with the follow-up the Marshal page's save gives; the
           message is formatted with the heat name, round, callsign and the given levels.'''
        rhdata = self._racecontext.rhdata
        pilotrace = rhdata.resave_pilotrun(pilotrace_id, enter_at, exit_at, laps)
        if not pilotrace:
            return False
        race_meta = rhdata.get_savedRaceMeta(pilotrace.race_id)
        pilot = rhdata.get_pilot(pilotrace.pilot_id)
        heat = rhdata.get_heat(race_meta.heat_id) if race_meta.heat_id and \
            race_meta.heat_id != RHUtils.HEAT_ID_NONE else None
        message = self._racecontext.language.__(message).format(
            heat.display_name if heat else 'Practice', race_meta.round_id, pilot.callsign if pilot else '',
            message_enter_at, message_exit_at)
        self._racecontext.rhui.emit_priority_message(message, False)
        logger.info(message)
        if self._racecontext.serverconfig.get_item_int('TIMING', 'calibrationMode'):
            self.auto_calibrate()
        gevent.spawn(self._build_result_caches, {
            'race_id': pilotrace.race_id,
            'heat_id': race_meta.heat_id,
            'round_id': race_meta.round_id,
        })
        self._racecontext.events.trigger(Evt.LAPS_RESAVE, {
            'race_id': pilotrace.race_id,
            'pilot_id': pilotrace.pilot_id,
            })
        return True

    @catchLogExceptionsWrapper
    def _build_result_caches(self, params):
        self._racecontext.pagecache.set_valid(False)
        Results.build_atomic_results(self._racecontext.rhdata, params)
        self._racecontext.rhui.emit_result_data()

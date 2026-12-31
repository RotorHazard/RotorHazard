'''python -m unittest discover'''
import inspect
import os
import re
import sys
import json
import sqlite3
import tempfile
import unittest
from unittest import mock
import gevent
from datetime import datetime
from flask import render_template_string
from flask.blueprints import Blueprint

_TESTS_DIR = os.path.dirname(os.path.realpath(__file__))
_SRC_DIR = os.path.dirname(_TESTS_DIR)

# absolute, as importing 'server' does an os.chdir() to the data dir, which
#  would leave relative entries pointing somewhere else
sys.path.append(os.path.join(_SRC_DIR, 'server'))
sys.path.append(os.path.join(_SRC_DIR, 'server', 'util'))
sys.path.append(os.path.join(_SRC_DIR, 'server', 'plugins'))
sys.path.append(os.path.join(_SRC_DIR, 'interface'))
sys.path.append(_TESTS_DIR)  # keeps the sensor stubs discoverable after the chdir

os.environ['RH_NODES'] = '8'
# fresh data dir per run, so a run never inherits a database or config from a
#  previous run or from the development checkout
os.environ['RH_DATA_DIR'] = tempfile.mkdtemp(prefix='rh_test_')

import server

# tests run without admin auth; force this regardless of what 'config.json' holds,
#  as it is gitignored and is auto-created with default credentials when absent.
#  Assigned directly rather than via 'set_item()', which would save to disk.
server.RaceContext.serverconfig.config['SECRETS']['ADMIN_USERNAME'] = ''
server.RaceContext.serverconfig.config['SECRETS']['ADMIN_PASSWORD'] = ''
server.RaceContext.serverconfig.config['GENERAL']['DEBUG'] = True
server.SENSOR_DISCOVER_DELAY_SECS = 0  # no hardware to wait for

from Node import Node
from RHUI import UIField, UIFieldType
from eventmanager import Evt
from Database import LapSource
from RHRace import RaceStatus
import frequencies
import calibration

def three_pass_trace(start):
    '''RSSI history with clean gate passes at 5, 35 and 65 s over a flat noise floor.'''
    values, times = [], []
    for tenth in range(0, 900):
        t = tenth / 10.0
        rssi = 45 + (tenth % 3)
        for pass_time in (5.0, 35.0, 65.0):
            if abs(t - pass_time) <= 1.5:
                rssi = 110 - int(abs(t - pass_time) * 30)
        values.append(rssi)
        times.append(start + t)
    return values, times

class ServerTest(unittest.TestCase):
    def setUp(self):
        self.client = server.SOCKET_IO.test_client(server.APP)
        server.rh_program_initialize(reg_endpoints_flag=False)

    def tearDown(self):
        self.client.disconnect()

    def get_response(self, event):
        responses = self.client.get_received()
        for resp in reversed(responses):
            if resp['name'] == event:
                return resp['args'][0]
        self.fail('No response of type {0}'.format(event))

    def stage_race(self):
        '''Starts a race with the current format, without its staging delays.'''
        race = server.RaceContext.race
        with mock.patch.multiple(race.format, staging_fixed_tones=0, start_delay_min_ms=0, start_delay_max_ms=0), \
                mock.patch.dict(server.RaceContext.serverconfig.config['GENERAL'], {'SYNC_LEADTIME_SECS': 0}):
            race.stage(immediate=True)

    def test_sensors(self):
        self.assertTrue(any(s.name == 'TestSensor' for s in server.RaceContext.sensors))

    def test_all_languages(self):
        config = server.RaceContext.serverconfig
        saved_lang = config.get_item('UI', 'currentLanguage')
        all_ids = set(server.RaceContext.language.getAllLanguages())
        try:
            for timer_lang, request, expected in (
                    ('de', {}, all_ids),
                    ('', {'voice_language': 'match-timer'}, set()),
                    ('de', {'voice_language': 'match-timer'}, {'de'}),
                    ('de', {'voice_language': ''}, {'de'}),
                    ('de', {'voice_language': 'it'}, {'de', 'it'}),
                    ('', {'voice_language': 'it'}, {'it'})):
                config.set_item('UI', 'currentLanguage', timer_lang)
                self.client.emit('load_data', dict(request, load_types=['all_languages']))
                resp = self.get_response('all_languages')
                self.assertEqual(set(resp['languages']), expected)
        finally:
            config.set_item('UI', 'currentLanguage', saved_lang)

    def test_add_pilot(self):
        self.client.emit('load_data', {'load_types': ['pilot_data']})
        resp = self.get_response('pilot_data')
        num_pilots = len(resp['pilots'])
        self.client.emit('add_pilot')
        resp = self.get_response('pilot_data')
        self.assertEqual(len(resp['pilots']), num_pilots+1)

    def test_alter_pilot(self):
        self.client.emit('add_pilot')
        for pilot in server.RaceContext.rhdata.get_pilots():
            data = {
                'pilot_id': pilot.id,
                'callsign': 'Test '+str(pilot.id),
                'team_name': 'team T',
                'phonetic': 'Teeest',
                'name': 'Tester'
            }
            self.client.emit('alter_pilot', data)
            self.client.emit('load_data', {'load_types': ['pilot_data']})
            resp = self.get_response('pilot_data')
            for item in resp['pilots']:
                if item['pilot_id'] == pilot.id:
                    pilot = item
                    break
            self.assertEqual(pilot['callsign'], data['callsign'])
            self.assertEqual(pilot['phonetic'], data['phonetic'])
            self.assertEqual(pilot['name'], data['name'])

    def test_delete_pilot(self):
        pilot_id = server.RHAPI.db.pilot_add().id
        self.client.emit('load_data', {'load_types': ['pilot_data']})
        resp = self.get_response('pilot_data')
        num_pilots = len(resp['pilots'])
        self.client.emit('delete_pilot', {'pilot': pilot_id})
        self.client.emit('load_data', {'load_types': ['pilot_data']})
        resp = self.get_response('pilot_data')
        self.assertEqual(len(resp['pilots']), num_pilots-1)

    def test_add_profile(self):
        self.client.emit('load_data', {'load_types': ['node_tuning']})
        resp = self.get_response('node_tuning')
        num_profiles = len(resp['profile_ids'])
        self.client.emit('add_profile')
        resp = self.get_response('node_tuning')
        self.assertEqual(len(resp['profile_ids']), num_profiles+1)

    def test_alter_profile(self):
        data = {
            'profile_name': 'Test ' + str(datetime.now()),
            'profile_description': 'Testing'
        }
        self.client.emit('alter_profile', data)
        resp = self.get_response('node_tuning')
        self.assertEqual(resp['profile_name'], data['profile_name'])
        self.assertEqual(resp['profile_description'], data['profile_description'])

    def test_delete_profile(self):
        profile_id = server.RHAPI.db.frequencyset_add().id
        self.client.emit('load_data', {'load_types': ['node_tuning']})
        resp = self.get_response('node_tuning')
        num_profiles = len(resp['profile_ids'])
        self.client.emit('set_profile', {'profile': profile_id})
        self.client.emit('delete_profile')
        self.client.emit('load_data', {'load_types': ['node_tuning']})
        resp = self.get_response('node_tuning')
        self.assertEqual(len(resp['profile_ids']), num_profiles-1)

    def test_add_race_format(self):
        self.client.emit('load_data', {'load_types': ['format_data']})
        resp = self.get_response('format_data')
        num_formats = len(resp['formats'])
        self.client.emit('add_race_format', {'source_format_id': 1})
        resp = self.get_response('format_data')
        self.assertEqual(len(resp['formats']), num_formats+1)

    def test_alter_race_format(self):
        data = {
            'format_id': 10,
            'format_name': 'Test ' + str(datetime.now()),
            'unlimited_time': 0,
            'race_time_sec': 30,
            'start_delay_min_ms': 1000,
            'start_delay_max_ms': 4000,
            'number_laps_win': 5,
            'win_condition': 0,
            'team_racing_mode': 1
        }
        self.client.emit('alter_race_format', data)
        resp = self.get_response('format_data')
        fmts_list = resp['formats']
        for resp in fmts_list:
            if resp['id'] == data['format_id']:
                self.assertEqual(resp['name'], data['format_name'])
                self.assertEqual(resp['unlimited_time'], data['unlimited_time'])
                self.assertEqual(resp['race_time_sec'], data['race_time_sec'])
                self.assertEqual(resp['start_delay_min'], data['start_delay_min_ms'])
                self.assertEqual(resp['start_delay_max'], data['start_delay_max_ms'])
                self.assertEqual(resp['number_laps_win'], data['number_laps_win'])
                self.assertEqual(resp['win_condition'], data['win_condition'])
                self.assertEqual(resp['team_racing_mode'], data['team_racing_mode'])
                return
        self.fail('No matching format in response')

    def test_delete_race_format(self):
        format_id = server.RHAPI.db.raceformat_add(name='test format').id
        self.client.emit('load_data', {'load_types': ['format_data']})
        resp = self.get_response('format_data')
        num_formats = len(resp['formats'])
        self.client.emit('delete_race_format', {'format_id': format_id})
        resp = self.get_response('format_data')
        self.assertEqual(len(resp['formats']), num_formats-1)

    def test_add_race_class(self):
        self.client.emit('load_data', {'load_types': ['class_data']})
        resp = self.get_response('class_data')
        num_classes = len(resp['classes'])
        self.client.emit('add_race_class')
        resp = self.get_response('class_data')
        self.assertEqual(len(resp['classes']), num_classes+1)

    def test_alter_race_class(self):
        data = {
            'class_id': server.RHAPI.db.raceclass_add(name='test class').id,
            'class_name': 'New name',
            'class_format': 0,
            'class_description': 'Test class'
        }
        self.client.emit('alter_race_class', data)
        self.client.emit('load_data', {'load_types': ['class_data']})
        resp = self.get_response('class_data')
        altered = next(c for c in resp['classes'] if c['id'] == data['class_id'])
        self.assertEqual(altered['name'], data['class_name'])
        # a 'class_format' of 0 means no format and is stored as CLASS_ID_NONE
        self.assertEqual(altered['format'], None)
        self.assertEqual(altered['description'], data['class_description'])

    def test_delete_race_class(self):
        class_id = server.RHAPI.db.raceclass_add(name='test class').id
        self.client.emit('load_data', {'load_types': ['class_data']})
        resp = self.get_response('class_data')
        num_classes = len(resp['classes'])
        self.client.emit('delete_class', {'class': class_id})
        resp = self.get_response('class_data')
        self.assertEqual(len(resp['classes']), num_classes-1)

    def test_add_heat(self):
        self.client.emit('load_data', {'load_types': ['heat_data']})
        resp = self.get_response('heat_data')
        num_heats = len(resp['heats'])
        self.client.emit('add_heat')
        resp = self.get_response('heat_data')
        self.assertEqual(len(resp['heats']), num_heats+1)

    def test_alter_heat(self):
        pilot = server.RHAPI.db.pilot_add()
        raceclass = server.RHAPI.db.raceclass_add(name='test class')
        self.client.emit('add_heat')

        # use the heat just added and its first slot
        self.client.emit('load_data', {'load_types': ['heat_data']})
        heat = self.get_response('heat_data')['heats'][-1]

        data = {
            'heat': heat['id'],
            'node': 0,
            'pilot': pilot.id,
            'name': 'Test',
            'class': raceclass.id,
            'slot_id': heat['slots'][0]['id']
        }
        self.client.emit('alter_heat', data)
        self.client.emit('load_data', {'load_types': ['heat_data']})
        resp = self.get_response('heat_data')
        altered = next(h for h in resp['heats'] if h['id'] == data['heat'])
        self.assertEqual(altered['slots'][0]['pilot_id'], data['pilot'])
        self.assertEqual(altered['name'], data['name'])
        self.assertEqual(altered['class_id'], data['class'])

    def test_delete_heat(self):
        heat_id = server.RHAPI.db.heat_add().id
        self.client.emit('load_data', {'load_types': ['heat_data']})
        resp = self.get_response('heat_data')
        num_heats = len(resp['heats'])
        self.client.emit('delete_heat', {'heat': heat_id})
        resp = self.get_response('heat_data')
        self.assertEqual(len(resp['heats']), num_heats-1)

# scanner

    def test_scanner(self):
        self.client.emit('set_frequency', {
            'node': 0,
            'frequency': 5888
        })
        self.client.emit('set_scan', {
            'node': 0,
            'min_scan_frequency': 5645,
            'max_scan_frequency': 5945,
            'max_scan_interval': 1,
            'min_scan_interval': 1,
            'scan_zoom': 1,
        })
        # allow some scanning to happen
        new_freq = 5888
        while new_freq == 5888:
            gevent.sleep(0.5)
            resp = self.get_response('heartbeat')
            new_freq = resp['frequency'][0]

        self.client.emit('set_scan', {
            'node': 0,
            'min_scan_frequency': 0,
            'max_scan_frequency': 0,
            'max_scan_interval': 0,
            'min_scan_interval': 0,
            'scan_zoom': 0,
        })
        # check original frequency is restored
        gevent.sleep(0.5)
        resp = self.get_response('heartbeat')
        gevent.sleep(0.25)
        resp = self.get_response('heartbeat')
        self.assertEqual(resp['frequency'][0], 5888)

# first-run page

    def test_first_run_page(self):
        config = server.RaceContext.serverconfig
        def send(client, event, data):
            client.get_received()
            client.emit(event, data)
            return not any(item['name'] == 'priority_message' for item in client.get_received())
        def set_config(client, key, value, section='SECRETS'):
            return send(client, 'set_config', {'section': section, 'key': key, 'value': value})
        # restore first-request flag afterward, as other tests add pages to the app
        with mock.patch.object(server.APP, '_got_first_request', False), \
             mock.patch.dict(server.APP.config, {'SECRET_KEY': 'test'}), \
             mock.patch.object(config, 'config_file_status', 0), \
             mock.patch.object(config, 'save_config'), \
             mock.patch.dict(config.config['SECRETS'], {'ADMIN_USERNAME': 'admin', 'ADMIN_PASSWORD': 'rotorhazard'}), \
             mock.patch.dict(config.config['UI']), mock.patch.dict(config.config['GENERAL']):
            browser = server.APP.test_client()
            self.assertEqual(browser.get('/first-run').status_code, 200)
            client = server.SOCKET_IO.test_client(server.APP, flask_test_client=browser)
            self.assertTrue(send(client, 'set_language', {'language': 'de'}))
            self.assertEqual(config.get_item('UI', 'currentLanguage'), 'de')
            self.assertEqual(browser.get('/first-run').status_code, 200)  # (page is reloaded after language change)
            self.assertTrue(set_config(client, 'ADMIN_USERNAME', 'user1'))
            self.assertTrue(set_config(client, 'ADMIN_PASSWORD', 'pass1'))
            self.assertEqual(config.get_item('SECRETS', 'ADMIN_USERNAME'), 'user1')
            self.assertEqual(config.get_item('SECRETS', 'ADMIN_PASSWORD'), 'pass1')

            # other actions and pages need login
            self.assertFalse(set_config(client, 'DEBUG', 'changed', 'GENERAL'))
            self.assertNotEqual(config.get_item('GENERAL', 'DEBUG'), 'changed')
            self.assertEqual(browser.get('/settings').status_code, 401)

            # other browsers need login
            browser2 = server.APP.test_client()
            self.assertEqual(browser2.get('/first-run').status_code, 401)
            client2 = server.SOCKET_IO.test_client(server.APP, flask_test_client=browser2)
            self.assertFalse(set_config(client2, 'ADMIN_PASSWORD', 'pass2'))
            self.assertFalse(send(client2, 'set_language', {'language': 'es'}))
            self.assertEqual(config.get_item('SECRETS', 'ADMIN_PASSWORD'), 'pass1')
            self.assertEqual(config.get_item('UI', 'currentLanguage'), 'de')

            # permission ends when server is restarted
            with mock.patch.object(server.AdminAuth, '_first_run_token', 'other'):
                self.assertFalse(set_config(client, 'ADMIN_PASSWORD', 'pass3'))
                self.assertEqual(browser.get('/first-run').status_code, 401)

# system shutdown and reboot

    def check_system_power(self, event, allowed_flag, error_str):
        calls = []
        def run_command(cmd):
            calls.append(cmd)
            return error_str
        with mock.patch.object(server.system_power, 'get_command', return_value='test-cmd'), \
             mock.patch.object(server.system_power, 'is_command_allowed', return_value=allowed_flag), \
             mock.patch.object(server.system_power, 'run_command', run_command), \
             mock.patch.object(server, 'stop_background_threads', lambda: calls.append('threads')), \
             mock.patch.object(server.SOCKET_IO, 'stop', lambda: calls.append('server')), \
             mock.patch.object(server.Events, 'trigger'):
            resp = self.client.emit(event, callback=True)
            gevent.sleep(0.1)
        return resp, calls

    def test_system_power_failed(self):
        for event in ('shutdown_pi', 'reboot_pi'):
            resp, calls = self.check_system_power(event, False, 'not allowed')
            self.assertEqual(resp, {'error': 'not allowed', 'stopped': False})
            self.assertEqual(calls, ['test-cmd'])
            resp, calls = self.check_system_power(event, True, 'failed')
            self.assertEqual(resp, {'error': 'failed', 'stopped': True})
            self.assertEqual(calls, ['threads', 'test-cmd'])

    def test_system_power_not_enabled(self):
        with mock.patch.object(server.system_power, 'get_command', return_value=None), \
             mock.patch.object(server.system_power, 'run_command') as run_command, \
             mock.patch.object(server, 'stop_background_threads') as stop_threads:
            self.assertIn('error', self.client.emit('shutdown_pi', callback=True))
        run_command.assert_not_called()
        stop_threads.assert_not_called()

    def test_system_power_ok(self):
        for event in ('shutdown_pi', 'reboot_pi'):
            resp, calls = self.check_system_power(event, True, None)
            self.assertFalse(resp)
            self.assertEqual(calls, ['threads', 'test-cmd', 'server'])
            resp, calls = self.check_system_power(event, False, None)
            self.assertFalse(resp)
            self.assertEqual(calls, ['test-cmd', 'threads', 'server'])

# trackside compatibility

    def test_trackside_get_pi_time(self):
        resp = self.client.emit('get_server_time', callback=True)
        self.assertIn('server_time_s', resp)
        resp['server_time_s']

    def test_trackside_stage_race(self):
        resp = self.client.emit('get_server_time', callback=True)
        server_ts = resp['server_time_s']

        resp = self.client.emit('ts_race_stage', {'start_time_s': server_ts + 2})

    def test_trackside_stop_race(self):
        resp = self.client.emit('ts_race_stop')

# Cluster race-start sync

    class _StandInSecondary:
        '''Records what the cluster sends it, in place of a connected secondary timer.'''
        def __init__(self, mirror, time_diff_ms):
            self.isMirrorMode = mirror
            self.recEventsFlag = mirror
            self.timeDiffMedianMs = time_diff_ms
            self.sent = []

        def emit(self, event, data=None):
            self.sent.append((event, dict(data) if isinstance(data, dict) else data))

    def _stand_in_cluster(self, *secondaries):
        from ClusterNodeSet import ClusterNodeSet
        cluster = ClusterNodeSet(server.RaceContext.language, server.Events)
        for secondary in secondaries:
            cluster.addSecondary(secondary)
        return cluster

    def _restore_race_after(self):
        race = server.RaceContext.race
        prev_format, prev_heat = race.format, race.current_heat
        def restore():
            race.stop()
            race.discard_laps()
            race.format = prev_format
            race.set_heat(prev_heat, silent=True)
        self.addCleanup(restore)

    def test_cluster_split_corrections_per_secondary(self):
        split_a = self._StandInSecondary(False, 100)
        split_b = self._StandInSecondary(False, 200)
        cluster = self._stand_in_cluster(split_a, split_b)
        cluster.emitToSplits('stage_race', {'start_time_epoch_ms': 1000}, addTimeCorrFlag=True)
        gevent.sleep(0.1)
        # each split gets its own clock correction
        self.assertEqual(split_a.sent[0][1]['correction_ms'], 100)
        self.assertEqual(split_b.sent[0][1]['correction_ms'], 200)

    def test_cluster_mirror_gets_correction(self):
        mirror = self._StandInSecondary(True, 300)
        cluster = self._stand_in_cluster(mirror)
        cluster.emitEventTrigger({'evt_name': Evt.RACE_STAGE, 'evt_args': '{}'})
        gevent.sleep(0.1)
        # a mirror is staged by the forwarded event, so it needs its clock correction there
        self.assertEqual(mirror.sent[0][0], 'cluster_event_trigger')
        self.assertEqual(mirror.sent[0][1].get('correction_ms'), 300)

    def test_cluster_time_diff_with_zero_transit(self):
        from types import SimpleNamespace
        import ClusterNodeSet
        from util.RunningMedian import RunningMedian
        secondary = SimpleNamespace(id=0, address='test', lastContactTime=99.0, numContacts=0, lastCheckQueryTime=100.0,
                                    latencyAveragerObj=ClusterNodeSet.Averager(10), timeDiffMedianObj=RunningMedian(30),
                                    timeDiffMedianMs=0, monotonic_to_epoch_millis=lambda secs: secs * 1000.0)
        # response read at the same monotonic() value as the query, as on Windows with a fast reply
        with mock.patch.object(ClusterNodeSet, 'monotonic', return_value=100.0):
            ClusterNodeSet.SecondaryNode.on_check_secondary_response(secondary, {'timestamp': 105000.0})
        self.assertEqual(secondary.timeDiffMedianMs, 5000)

    def test_mirror_stage_uses_primary_start(self):
        from time import monotonic
        from ClusterNodeSet import SecondaryNode
        self._restore_race_after()
        serverstate = server.RaceContext.serverstate
        assigned_ms = serverstate.monotonic_to_epoch_millis(monotonic() + 10.0)
        with mock.patch.object(server, 'Server_secondary_mode', SecondaryNode.MIRROR_MODE):
            self.client.emit('cluster_event_trigger', {
                'evt_name': Evt.RACE_STAGE,
                'evt_args': json.dumps({'server_start_epoch_ms': assigned_ms}),
                'correction_ms': 250,
            })
        self.assertAlmostEqual(server.RaceContext.race.start_time_epoch_ms, assigned_ms + 250, delta=2)

    def test_scheduled_stage_uses_countdown_target(self):
        self._restore_race_after()
        race = server.RaceContext.race
        config = server.RaceContext.serverconfig.config['GENERAL']
        with mock.patch.dict(config, {'SYNC_LEADTIME_SECS': 5}), \
                mock.patch.multiple(race.format, staging_fixed_tones=2, start_delay_min_ms=500, start_delay_max_ms=0):
            race.schedule(8)
            target = race.scheduled_time
            race.check_scheduled_race(target - 5.1)
            self.assertTrue(race.scheduled)
            # Simulate a heartbeat arriving partway through the lead window.
            with mock.patch('RHRace.monotonic', return_value=target - 4):
                race.check_scheduled_race(target - 4)
            self.assertFalse(race.scheduled)
            self.assertEqual(race.stage_time_monotonic, target)
            self.assertEqual(race.start_time_monotonic, target + 1.5)

    def test_scheduled_stage_waits_for_unfinished_race(self):
        race = server.RaceContext.race
        with mock.patch.object(race, 'stage') as stage, \
                mock.patch.object(race, 'race_status', RaceStatus.RACING), \
                mock.patch.object(race, 'scheduled', True), \
                mock.patch.object(race, 'scheduled_time', 100):
            race.check_scheduled_race(99.9)
            stage.assert_not_called()
            race.check_scheduled_race(100)
            race.check_scheduled_race(101)
            stage.assert_called_once_with(from_scheduler=True, scheduled_stage_time=None)

    def test_stage_assigned_start_after_slow_setup(self):
        from time import monotonic
        self._restore_race_after()
        interface = server.RaceContext.interface
        set_all_frequencies = interface.set_all_frequencies
        def slow_set_all_frequencies(*args, **kwargs):
            gevent.sleep(0.2)  # like a mirror with many nodes
            return set_all_frequencies(*args, **kwargs)
        assigned_ms = server.RaceContext.serverstate.monotonic_to_epoch_millis(monotonic() + 10.0)
        with mock.patch.object(interface, 'set_all_frequencies', slow_set_all_frequencies), \
                mock.patch.dict(server.RaceContext.serverconfig.config['GENERAL'], {'SYNC_LEADTIME_SECS': 15}):
            server.RaceContext.race.stage({'secondary_format': True, 'start_time_epoch_ms': assigned_ms})
        # the assigned start is still ahead after setup, so it should be used even if closer than the lead time
        self.assertAlmostEqual(server.RaceContext.race.start_time_epoch_ms, assigned_ms, delta=2)

    def test_stage_rejected_assigned_start_logged(self):
        from time import monotonic
        self._restore_race_after()
        assigned_ms = server.RaceContext.serverstate.monotonic_to_epoch_millis(monotonic() - 1.0)
        with self.assertLogs('RHRace', level='WARNING'):
            server.RaceContext.race.stage({'secondary_format': True, 'start_time_epoch_ms': assigned_ms})

    # IMDTabler

    def test_imdtabler(self):
        def set_freqs(*freqs):
            profile = mock.Mock(frequencies=json.dumps({'f': list(freqs)}))
            return mock.patch.object(type(server.RaceContext.race), 'profile', profile)
        with set_freqs(5658, 5695, 5760, 5800, 5880, 5917, 0, 5917):
            self.client.emit('load_data', {'load_types': ['imdtabler_page']})
            resp = self.get_response('imdtabler_data')
            self.assertEqual(resp['freq_list'], '5658 5695 5760 5800 5880 5917')
            self.assertEqual(resp['version_str'], 'IMDTabler Version 1.4')
            self.assertIn('IMD rating (100=best): 29<', resp['table_data'])
            server.RaceContext.rhui.emit_imdtabler_rating()
            self.assertEqual(self.get_response('imdtabler_rating'), {'imd_rating': '29'})
        with set_freqs(5658, 5695, 0, 0):
            server.RaceContext.rhui.emit_imdtabler_rating()
            self.assertEqual(self.get_response('imdtabler_rating'), {'imd_rating': None})
        self.client.emit('imdtabler_update_freqs', {'freq_list': '5800,5810 x 5830'})
        resp = self.get_response('imdtabler_data')
        self.assertEqual(resp['freq_list'], '5800 5810 5830')
        self.assertIn('IMD rating (100=best): -43<', resp['table_data'])

    # Node firmware update

    def test_select_fwupd_port(self):
        import RHInterface
        self.addCleanup(server.clearFwupdSelection)
        for proctype, usb_flag, result_type in (('c5_generic', True, 'ESP32'), (None, True, 'ESP32'),
                                                ('c5_generic', False, None), ('Widscan58 c5', False, 'ESP32'),
                                                ('STM32F1', False, server.FWUPD_TYPE_S32BPILL)):
            node = mock.Mock(firmware_proctype_str=proctype, firmware_version_str='1.0')
            node.serial.port = node.serial.name = 'COM98'
            intf = mock.Mock(nodes=[node], info_node_obj=None)
            with mock.patch.object(server.RaceContext.interface, 'get_rh_interface', return_value=intf), \
                    mock.patch.object(RHInterface, 'is_espressif_usb_port', return_value=usb_flag):
                result = server.on_select_fwupd_port({'port': 'COM98'})
            self.assertEqual((result['ok'], result.get('type')), (result_type is not None, result_type), proctype)
            self.assertEqual(intf.set_fwupd_serial_obj.called, result_type is not None)

    def test_default_fw_unrecognized_type(self):
        import RHInterface
        node = mock.Mock(firmware_proctype_str='c5_generic')
        with mock.patch.object(type(server.RaceContext.interface), 'nodes', new_callable=mock.PropertyMock, return_value=[node]):
            for usb_flag in (True, False):
                with mock.patch.object(RHInterface, 'is_espressif_usb_port', return_value=usb_flag):
                    self.assertEqual('widscan58_esp32c5.zip' in server.getDefNodeFwUpdateUrl(), usb_flag)

    # Missing node ports

    def _check_missing_ports(self, ports, present, s32_flag=False):
        import util.SerialPortInfo as SerialPortInfo
        intf = mock.Mock()
        intf.get_serial_port_names.return_value = set()
        with mock.patch.object(server.RaceContext.interface, 'get_rh_interface', return_value=intf), \
                mock.patch.object(server.RHUtils, 'is_S32_BPill_board', return_value=s32_flag), \
                mock.patch.object(SerialPortInfo, '_port_present_now', side_effect=lambda port: port in present), \
                mock.patch.object(server, 'ESP32_PORT_WAIT_SECS', 0):
            return server.check_missing_serial_ports(ports)

    def test_missing_port_warning(self):
        rhui = server.RaceContext.rhui
        self.addCleanup(rhui.clear_ui_message, 'node-port')
        rhui.clear_ui_message('errors-logged')
        with self.assertLogs(level='WARNING') as logs:
            missing = self._check_missing_ports(['COM98', 'COM5', 'socket://10.0.0.5:2217'], ['COM5'])
        self.assertEqual(missing, ['COM98', 'socket://10.0.0.5:2217'])
        self.assertEqual([rec.levelname for rec in logs.records], ['WARNING', 'WARNING'])
        msg = rhui.get_ui_server_messages_str()
        self.assertIn('Ports COM98, socket://10.0.0.5:2217 cannot be accessed and may need to be reconnected', msg)
        self.assertIn('data-ports="[&quot;COM98&quot;, &quot;socket://10.0.0.5:2217&quot;]">Remove Ports</a>', msg)
        self.assertFalse(rhui.is_ui_message_set('errors-logged'))
        # message goes away once all ports are present
        self.assertEqual(self._check_missing_ports(['COM98'], ['COM98']), [])
        self.assertFalse(rhui.is_ui_message_set('node-port'))

    def test_missing_port_bpill(self):
        rhui = server.RaceContext.rhui
        self.addCleanup(rhui.clear_ui_message, 'node-port')
        # port of the S32_BPill is not reported as missing
        self.assertEqual(self._check_missing_ports(['/dev/serial0', '/dev/ttyAMA0'], [], s32_flag=True), [])
        self.assertFalse(rhui.is_ui_message_set('node-port'))
        # USB and network nodes on an S32_BPill timer are
        self.assertEqual(self._check_missing_ports(['/dev/ttyAMA0', '/dev/ttyACM0', 'socket://10.0.0.5:2217'], \
                                                   ['/dev/ttyAMA0'], s32_flag=True), ['/dev/ttyACM0', 'socket://10.0.0.5:2217'])
        self.assertTrue(rhui.is_ui_message_set('node-port'))
        # on-board port is reported if not an S32_BPill timer
        self.assertEqual(self._check_missing_ports(['/dev/serial0'], []), ['/dev/serial0'])

    def test_missing_port_select_nodes(self):
        rhui = server.RaceContext.rhui
        self.addCleanup(rhui.clear_ui_message, 'node-port')
        with mock.patch.object(server.RaceContext.race, 'num_nodes', 0):
            self._check_missing_ports(['COM98'], [])
            self.assertIn('Port COM98 cannot be accessed and may need to be reconnected, or you may add nodes using the ' \
                          '<a href="#" class="select-nodes-link">Select Nodes</a> function', rhui.get_ui_server_messages_str())
            self.assertNotIn('remove-ports-link', rhui.get_ui_server_messages_str())
        self._check_missing_ports(['COM98'], [])  # (there are other nodes)
        self.assertNotIn('select-nodes-link', rhui.get_ui_server_messages_str())
        self.assertIn('Port COM98 cannot be accessed and may need to be reconnected, or you can <a ', rhui.get_ui_server_messages_str())
        self.assertIn('>Remove Port</a>', rhui.get_ui_server_messages_str())
        # 'Select Nodes' link if all nodes are on missing ports
        with mock.patch.object(type(server.RaceContext.interface), 'nodes', [mock.Mock(serial=mock.Mock(port='COM98'))]):
            self._check_missing_ports(['COM98'], [])
        self.assertNotIn('remove-ports-link', rhui.get_ui_server_messages_str())
        self.assertIn('select-nodes-link', rhui.get_ui_server_messages_str())

    def test_failed_port_not_reported_missing(self):
        import util.SerialPortInfo as SerialPortInfo
        rhui = server.RaceContext.rhui
        self.addCleanup(rhui.clear_ui_message, 'node-port')
        self.addCleanup(server.check_serial_ports_appeared.seen_present.discard, 'COM97')
        self._check_missing_ports(['COM98'], [])
        intf = mock.Mock(nodes=[])
        intf.get_serial_port_names.return_value = set()
        intf.add_serial_ports.return_value = []
        with mock.patch.object(server.RaceContext.interface, 'get_rh_interface', return_value=intf), \
                mock.patch.object(SerialPortInfo, '_port_present_now', return_value=False), \
                mock.patch.object(server.Esp32Fwupd, 'is_module_port', return_value=False):
            result = server.apply_serial_ports_change(['COM98'], ['COM98', 'COM97'])
        self.assertEqual(result['failed'], ['COM97'])
        self.assertIn('Port COM98 cannot', rhui.get_ui_server_messages_str())

    def test_add_serial_port_keeps_configured(self):
        config = server.RaceContext.serverconfig
        result = {'restart': False, 'attempted': ['COM97'], 'failed': ['COM97']}
        with mock.patch.dict(config.config['GENERAL'], {'SERIAL_PORTS': ['COM98']}), \
                mock.patch.object(server, 'apply_serial_ports_change', return_value=result) as apply_mock:
            self.client.emit('set_config', {'section': 'GENERAL', 'key': 'SERIAL_PORTS', 'value': ['COM97'], 'add_flag': True})
            apply_mock.assert_called_once()
            self.assertEqual(list(apply_mock.call_args[0][0]), ['COM98'])
            self.assertEqual(config.get_item('GENERAL', 'SERIAL_PORTS'), ['COM98'])  # (port failed)
            result['failed'] = []
            self.client.emit('set_config', {'section': 'GENERAL', 'key': 'SERIAL_PORTS', 'value': ['COM97'], 'add_flag': True})
            self.assertEqual(config.get_item('GENERAL', 'SERIAL_PORTS'), ['COM98', 'COM97'])

    def test_added_port_selected_for_fwupd(self):
        self.addCleanup(server.clearFwupdSelection)
        def make_node(port, proctype):
            serial_obj = mock.Mock(port=port)
            serial_obj.name = port
            return mock.Mock(serial=serial_obj, firmware_proctype_str=proctype, firmware_version_str='1.0')
        nodes = [make_node('COM95', 'STM32F1'), make_node('COM96', 'Widscan58'), make_node('COM97', 'ATmega328')]
        intf = mock.Mock(nodes=nodes, info_node_obj=None, fwupd_serial_obj=nodes[0].serial)
        intf.set_fwupd_serial_obj.side_effect = lambda obj: setattr(intf, 'fwupd_serial_obj', obj)
        result = {'restart': False, 'attempted': [], 'failed': []}
        with mock.patch.dict(server.RaceContext.serverconfig.config['GENERAL'], {'SERIAL_PORTS': ['COM94', 'COM95']}), \
                mock.patch.object(server, 'apply_serial_ports_change', return_value=result), \
                mock.patch.object(server.RaceContext.interface, 'get_rh_interface', return_value=intf), \
                mock.patch.object(server.RaceContext.interface, 'get_fwupd_serial_name', side_effect=lambda: intf.fwupd_serial_obj.name):
            def add(port, failed=False):
                result.update({'attempted': [port], 'failed': [port] if failed else []})
                self.client.emit('set_config', {'section': 'GENERAL', 'key': 'SERIAL_PORTS', 'value': [port], 'add_flag': True})
                return intf.fwupd_serial_obj.name
            self.assertEqual(add('COM98', True), 'COM95')
            self.assertEqual(add('COM96'), 'COM96')
            self.assertEqual(server.getFwupdSelection()['type'], server.FWUPD_TYPE_ESP32)
            self.assertEqual(add('COM97'), 'COM96')  # (not a board that can be flash-updated)
            # port added via Advanced Settings (all ports are given)
            result.update({'attempted': ['COM95'], 'failed': []})
            self.client.emit('set_config', {'section': 'GENERAL', 'key': 'SERIAL_PORTS', 'value': ['COM94', 'COM96', 'COM95']})
            self.assertEqual(intf.fwupd_serial_obj.name, 'COM95')
            self.assertEqual(server.getFwupdSelection()['type'], server.FWUPD_TYPE_S32BPILL)
            # other configured ports are kept when the added node is updated
            server.configureFwupdPortIfNone('COM95')
            self.assertIn('COM94', server.RaceContext.serverconfig.get_item('GENERAL', 'SERIAL_PORTS'))

    def test_remove_serial_port_keeps_others(self):
        config = server.RaceContext.serverconfig
        result = {'restart': False, 'attempted': [], 'failed': []}
        with mock.patch.dict(config.config['GENERAL'], {'SERIAL_PORTS': ['COM96', 'COM97', 'COM98']}), \
                mock.patch.object(server, 'apply_serial_ports_change', return_value=result):
            self.client.emit('set_config', {'section': 'GENERAL', 'key': 'SERIAL_PORTS', 'value': ['COM97'], 'remove_flag': True})
            self.assertEqual(config.get_item('GENERAL', 'SERIAL_PORTS'), ['COM96', 'COM98'])

    def test_overlapping_serial_port_changes(self):
        config = server.RaceContext.serverconfig
        gen_config = config.config['GENERAL']
        result = {'restart': False, 'attempted': [], 'failed': []}
        def set_ports(value, add_flag=False):
            server.on_set_config.__wrapped__({'section': 'GENERAL', 'key': 'SERIAL_PORTS', 'value': value, 'add_flag': add_flag})
        def slow_apply(old_ports, new_ports):
            calls.append((list(old_ports), list(new_ports)))
            gevent.sleep(0.1)  # (connecting to the port)
            return dict(result)
        # (configured ports, first change, second change, resulting ports)
        for start, first, second, expected in (
                ([], (['COM5'], True), (['COM6'], True), ['COM5', 'COM6']),  # two adds via Select Nodes
                (['COM4'], (['COM4', 'COM5'],), (['COM4', 'COM6'],), ['COM4', 'COM5', 'COM6']),  # via Advanced Settings
                (['COM4'], (['COM4', 'COM5'],), ([],), ['COM5']),  # add, then remove another
                (['COM4'], (['COM5', 'COM4'],), (['COM6', 'COM4'],), ['COM5', 'COM4', 'COM6'])):
            calls = []
            with mock.patch.dict(gen_config, {'SERIAL_PORTS': start}), \
                    mock.patch.object(server, 'apply_serial_ports_change', slow_apply), mock.patch.object(config, 'save_config', mock.Mock(), create=True):
                with server.APP.test_request_context('/'):
                    jobs = [gevent.spawn(set_ports, *first), gevent.spawn(set_ports, *second)]
                    gevent.joinall(jobs, raise_error=True)
                self.assertEqual(config.get_item('GENERAL', 'SERIAL_PORTS'), expected)
                self.assertEqual(calls[1], (calls[0][1], expected))

    def test_about_info_nodes(self):
        state = server.RaceContext.serverstate
        self.addCleanup(state.build_info)
        interface_type = type(server.RaceContext.interface)
        def get_html(nodes, info_node=None):
            rh_intf = mock.Mock(nodes=nodes)
            rh_intf.get_info_node_obj.return_value = info_node
            with mock.patch.object(interface_type, 'nodes', new_callable=mock.PropertyMock, return_value=nodes), \
                    mock.patch.object(interface_type, 'mapped_interfaces', new_callable=mock.PropertyMock, \
                                      return_value=[mock.Mock(type=server.InterfaceType.RH, interface=rh_intf)]):
                state.build_info()
            return state.info_html
        for nodes in ([], [mock.Mock(provider_type=server.InterfaceType.MOCK)]):
            html = get_html(nodes)
            self.assertIn('Node: None connected', html)
            self.assertNotIn('Node API', html)
            self.assertNotIn('Node Update Available', html)
        node = mock.Mock(provider_type=server.InterfaceType.RH, api_level=30, firmware_version_str='1.1.0', \
                         firmware_proctype_str='STM32F1', multi_node_index=-1)
        # one node, and node board without receiver modules
        for nodes in ([node], []):
            html = get_html(nodes, node)
            self.assertNotIn('None connected', html)
            self.assertIn('Node API: 30', html)
            self.assertIn('Node Version: 1.1.0', html)
            self.assertIn('Node Update Available', html)

    def test_server_details(self):
        text = self.client.emit('get_server_details', {}, callback=True)
        self.assertIn('Version: ' + server.RELEASE_VERSION, text)
        self.assertIn('Python version: ' + server.RHUtils.getPythonVersionStr(), text)
        self.assertIn('Node 1-8: mock', text)
        self.assertIn('Memory: ', text)
        self.assertIn('RotorHazard installer used: No', text)
        with tempfile.TemporaryDirectory() as root_dir:
            os.mkdir(os.path.join(root_dir, 'runtime'))
            info_path = os.path.join(root_dir, 'runtime', 'build_info.json')
            def get_text():
                return server.server_details.get_server_details_text(server.RaceContext, \
                                os.path.join(root_dir, 'src', 'server'), server.DATA_DIR, server.DB_FILE_NAME)
            with open(info_path, 'w') as f:
                json.dump({'version': '4.6.0', 'commit': '0123456789abcdef', 'built': '2026-12-31 01:02:03 UTC'}, f)
            inst_text = get_text()
            for line in ('RotorHazard installer used: Yes', 'Installer version: 4.6.0 (commit 01234567)', \
                         'Installer built: 2026-12-31 01:02:03 UTC', 'Installer Python: Included with installer'):
                self.assertIn(line + '\n', inst_text)
            with open(os.path.join(root_dir, 'existing_python.txt'), 'w') as f:
                f.write('python')
            with open(info_path, 'w') as f:
                f.write('{')  # (unreadable)
            inst_text = get_text()
            self.assertIn('RotorHazard installer used: Yes', inst_text)
            self.assertNotIn('Installer version', inst_text)
            self.assertIn('Installer Python: Existing Python kept', inst_text)
        # nodes of multi-node module (only first one has processor type)
        nodes = [mock.Mock(provider_type=server.InterfaceType.RH, api_level=36, firmware_version_str='0.9.3', \
                           firmware_proctype_str=proctype) for proctype in ['Widscan58 c5'] + [None] * 7]
        for node in nodes:
            node.serial.port = 'COM27'
        self.assertEqual(server.server_details.get_nodes_info(mock.Mock(nodes=nodes)), \
                         [('1-8', 'COM27, Widscan58 c5, firmware 0.9.3, API 36')])
        def get_page(auth=None):
            with server.APP.test_request_context('/results', auth=auth):
                return server.render_template('results.html').get_data(as_text=True)
        self.assertIn('server-details-button', get_page())
        # button and details not available without admin authentication
        secrets = server.RaceContext.serverconfig.config['SECRETS']
        with mock.patch.dict(secrets, {'ADMIN_USERNAME': 'user1', 'ADMIN_PASSWORD': 'test1'}), \
                mock.patch.object(server.RaceContext.serverconfig, 'config_file_status', 1):
            self.assertNotIn('server-details-button', get_page())
            self.assertIn('server-details-button', get_page(('user1', 'test1')))
            client2 = server.SOCKET_IO.test_client(server.APP)
            self.assertFalse(client2.emit('get_server_details', {}, callback=True))
            client2.disconnect()

    def test_default_frequencies_first_nodes(self):
        rhdata = server.RaceContext.rhdata
        self.assertEqual(rhdata.default_frequencies(6)['f'], [5658, 5695, 5760, 5800, 5880, 5917])
        for num_nodes in (7, 8):
            self.assertEqual(rhdata.default_frequencies(num_nodes)['f'], [5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917])
        self.assertEqual(rhdata.default_frequencies(9)['f'][8], server.RHUtils.FREQUENCY_ID_NONE)
        r1367 = rhdata.default_frequencies(0)
        changed = {'b': ['R', 'R', 'R', 'R'], 'c': [1, 3, 5, 7], 'f': [5658, 5732, 5806, 5880]}
        profile_id = server.RHAPI.db.frequencyset_add().id
        self.addCleanup(server.RHAPI.db.frequencyset_delete, profile_id)
        self.addCleanup(rhdata.set_option, 'profileNoNodesFlag', False)
        for flag, num_nodes, freqs, result in ((True, 8, r1367, rhdata.default_frequencies(8)), (True, 4, r1367, r1367), \
                                               (True, 8, changed, changed), (False, 8, r1367, r1367)):
            rhdata.alter_profile({'profile_id': profile_id, 'frequencies': freqs})  # (adds disabled seats)
            rhdata.set_option('profileNoNodesFlag', flag)
            with mock.patch.object(server.RaceContext.race, 'num_nodes', 0):
                rhdata.update_default_frequencies()  # (no change until there are nodes)
            self.assertEqual(rhdata.get_optionInt('profileNoNodesFlag'), int(flag))
            with mock.patch.object(server.RaceContext.race, 'num_nodes', num_nodes):
                rhdata.update_default_frequencies()
            new_freqs = json.loads(rhdata.get_profile(profile_id).frequencies)['f']
            self.assertEqual([freq for freq in new_freqs if freq], result['f'])
            self.assertEqual(rhdata.get_optionInt('profileNoNodesFlag'), 0)

    def test_mock_nodes_change_without_restart(self):
        serverstate = server.RaceContext.serverstate
        gen_config = server.RaceContext.serverconfig.config['GENERAL']
        counts = []
        server.Events.on(Evt.NODES_CHANGE, 'test_nodes_change', lambda args: counts.append(
            (args['num_nodes'], args['added'], args['removed'])), priority=50)
        self.addCleanup(server.Events.off, Evt.NODES_CHANGE, 'test_nodes_change')
        def restore():
            gen_config['MOCK_NODES'] = 0
            server.apply_mock_nodes_change()  # (back to the RH_NODES count)
        self.addCleanup(restore)
        def set_mocks(count):
            self.client.emit('set_config', {'section': 'GENERAL', 'key': 'MOCK_NODES', 'value': count})
            return len(server.RaceContext.interface.nodes)
        serverstate.clear_restart_required()
        with mock.patch.dict(os.environ, {'RH_NODES': '0'}), mock.patch.object(serverstate, 'mock_nodes', 0):
            self.assertEqual(set_mocks(3), 3)
            self.assertEqual(set_mocks(5), 5)
            self.assertEqual(server.RaceContext.race.num_nodes, 5)
            self.assertEqual([node.index for node in server.RaceContext.interface.nodes], list(range(5)))
            self.assertEqual(set_mocks(0), 0)
            self.assertTrue(server.RaceContext.rhui.is_ui_message_set('node'))
            self.assertEqual(set_mocks(2), 2)
            self.assertFalse(server.RaceContext.rhui.is_ui_message_set('node'))
            self.assertEqual(counts, [(3, 0, 5), (5, 2, 0), (0, 0, 5), (2, 2, 0)])  # (from the 8 at startup)
            self.assertFalse(serverstate.restart_required)
            # not changed while a race is running
            with mock.patch.object(server.RaceContext.race, 'race_status', RaceStatus.RACING):
                self.assertEqual(set_mocks(4), 2)
            self.assertEqual(gen_config['MOCK_NODES'], 2)
        # a higher minimum set at startup (here RH_NODES) is kept
        self.assertEqual(set_mocks(1), int(os.environ['RH_NODES']))

    def test_nodes_change_not_triggered_from_primary(self):
        counts = []
        server.Events.on(Evt.NODES_CHANGE, 'test_forwarded', lambda args: counts.append(args), priority=50)
        self.addCleanup(server.Events.off, Evt.NODES_CHANGE, 'test_forwarded')
        others = []
        server.Events.on('testForwardedEvent', 'test_forwarded', lambda args: others.append(args), priority=50)
        self.addCleanup(server.Events.off, 'testForwardedEvent', 'test_forwarded')
        self.client.emit('cluster_event_trigger', {'evt_name': Evt.NODES_CHANGE,
                                                   'evt_args': json.dumps({'num_nodes': 3, 'added': 1, 'removed': 0})})
        self.client.emit('cluster_event_trigger', {'evt_name': 'testForwardedEvent', 'evt_args': json.dumps({})})
        self.assertEqual(counts, [])
        self.assertEqual(len(others), 1)  # (other events are triggered)

    def test_mock_nodes_change_refreshes_other_pages(self):
        gen_config = server.RaceContext.serverconfig.config['GENERAL']
        other_client = server.SOCKET_IO.test_client(server.APP)
        self.addCleanup(other_client.disconnect)
        def restore():
            gen_config['MOCK_NODES'] = 0
            server.apply_mock_nodes_change()
        self.addCleanup(restore)
        self.client.get_received()
        other_client.get_received()
        self.client.emit('set_config', {'section': 'GENERAL', 'key': 'MOCK_NODES', 'value': 12})
        self.assertEqual(len(server.RaceContext.interface.nodes), 12)
        refreshed = lambda client: any(resp['name'] == 'refresh_page' for resp in client.get_received())
        self.assertFalse(refreshed(self.client))  # (the page that made the change)
        self.assertTrue(refreshed(other_client))

    def test_lost_port_warning(self):
        import util.SerialPortInfo as SerialPortInfo
        rhui = server.RaceContext.rhui
        check_fn = server.check_lost_serial_ports
        self.addCleanup(rhui.clear_ui_message, 'node-port')
        self.addCleanup(check_fn.lost_times.clear)
        self.addCleanup(check_fn.warned_ports.clear)
        intf = mock.Mock(nodes=[mock.Mock(index=idx, serial=mock.Mock(port='COM5')) for idx in range(8)])
        intf.get_serial_port_names.return_value = {'COM5'}
        def check(connected, now):
            intf.get_open_serial_ports.return_value = {} if connected is None else {'COM5': connected}
            self.client.get_received()  # clear
            with mock.patch.object(server, 'monotonic', return_value=now):
                check_fn()
            return [resp['args'][0]['message'] for resp in self.client.get_received() if resp['name'] == 'priority_message']
        with mock.patch.object(server.RaceContext.interface, 'get_rh_interface', return_value=intf), \
                mock.patch.object(SerialPortInfo, '_port_present_now', return_value=False), \
                mock.patch.dict(server.RaceContext.serverconfig.config['GENERAL'], {'SERIAL_PORTS': ['COM5']}):
            self.assertEqual(check(True, 100), [])
            # brief loss gives no warning
            self.assertEqual(check(False, 101), [])
            self.assertEqual(check(False, 103), [])
            self.assertEqual(check(True, 104), [])
            self.assertFalse(rhui.is_ui_message_set('node-port'))
            intf.set_lost_ports.assert_not_called()
            # longer loss gives one warning
            self.assertEqual(check(False, 105), [])
            with self.assertLogs(level='WARNING') as logs:
                self.assertEqual(check(False, 108), ["Lost connection to node port 'COM5' (seats 1-8); it may need to be reconnected"])
            self.assertEqual([rec.levelname for rec in logs.records], ['WARNING'])
            self.assertEqual(check(False, 109), [])
            self.assertIn('Port COM5 cannot be accessed and may need to be reconnected', rhui.get_ui_server_messages_str())
            # reconnected, then settings restored
            intf.is_port_restored.return_value = False
            self.assertEqual(check(True, 110), [])
            self.assertTrue(rhui.is_ui_message_set('node-port'))
            intf.is_port_restored.return_value = True
            self.assertEqual(check(True, 110), ["Node port 'COM5' reconnected"])
            self.assertFalse(rhui.is_ui_message_set('node-port'))
            self.assertEqual(intf.set_lost_ports.call_count, 2)  # (lost, reconnected)
            # lost port removed from configuration
            check(False, 111)
            check(False, 115)
            self.assertTrue(rhui.is_ui_message_set('node-port'))
            server.RaceContext.serverconfig.config['GENERAL']['SERIAL_PORTS'] = []
            self.assertEqual(check(None, 116), [])
            self.assertFalse(rhui.is_ui_message_set('node-port'))

# RHAPI

    def test_api_root(self):
        self.assertEqual(server.RHAPI.API_VERSION_MAJOR, 1)
        self.assertEqual(server.RHAPI.API_VERSION_MINOR, 13)
        self.assertEqual(server.RHAPI.__, server.RHAPI.language.__)

    def test_mock_signal_change_clears_outputs(self):
        import MockInterface
        gen_config = server.RaceContext.serverconfig.config['GENERAL']
        intf = MockInterface.MockInterface(config=server.RaceContext.serverconfig, num_nodes=2)
        crossings = []
        intf.node_crossing_callback = lambda node: crossings.append((node.index, node.crossing_flag))
        with mock.patch.dict(gen_config, {'MOCK_NODE_SIGNAL': 2}):  # (Simulated)
            intf.get_signal_provider()
        for node in intf.nodes:
            node.current_rssi = 120
        intf.nodes[1].crossing_flag = True
        with mock.patch.dict(gen_config, {'MOCK_NODE_SIGNAL': 0}):  # (None)
            intf.get_signal_provider()
            gevent.sleep(0)  # (crossing callbacks run on greenlets)
        self.assertEqual([node.current_rssi for node in intf.nodes], [0, 0])
        self.assertEqual([node.crossing_flag for node in intf.nodes], [False, False])
        self.assertEqual(crossings, [(1, False)])
        intf.stop()

    def test_interface_api_add_kept(self):
        # an interface a plugin adds while loading must survive the server's interface setup
        import MockInterface
        plugin_interface = MockInterface.MockInterface(config=server.RaceContext.serverconfig, num_nodes=2)
        server.RaceContext.interface.clear_interfaces()  # as at the start of 'rh_program_initialize()'
        server.RHAPI.interface.add(plugin_interface)
        server.initialize_rh_interface()
        mapped = [ifmeta.interface for ifmeta in server.RaceContext.interface.mapped_interfaces]
        self.assertIn(plugin_interface, mapped)
        for node in plugin_interface.nodes:
            self.assertIn(node, server.RaceContext.interface.nodes)
        self.assertEqual(server.RaceContext.race.num_nodes, len(server.RaceContext.interface.nodes))

    def test_interfaces_not_accumulated(self):
        num_interfaces = len(server.RaceContext.interface.mapped_interfaces)
        num_nodes = len(server.RaceContext.interface.nodes)
        server.rh_program_initialize(reg_endpoints_flag=False)
        self.assertEqual(len(server.RaceContext.interface.mapped_interfaces), num_interfaces)
        self.assertEqual(len(server.RaceContext.interface.nodes), num_nodes)

    def test_ui_panel_order(self):
        for name, order in (('order_a', 500), ('order_b', None), ('order_c', 150), ('order_d', 500), ('order_e', -1), ('order_f', 0)):
            server.RHAPI.ui.register_panel(name, name, 'order_page', order)
        server.RHAPI.ui.register_panel('order_other', 'order_other', 'other_page', 1)
        self.assertIsNone(next(p for p in server.RHAPI.ui.panels if p.name == 'order_b').order)

        # sent by order, then as registered, with no order last
        self.client.get_received()
        server.RaceContext.rhui.emit_ui('order_page')
        msg = [resp['args'][0] for resp in self.client.get_received() if resp['name'] == 'ui'][-1]
        self.assertEqual([(p['panel']['name'], p['panel']['order']) for p in msg['panels']],
                         [('order_e', -1), ('order_c', 150), ('order_a', 500), ('order_d', 500), ('order_b', None), ('order_f', None)])

    def test_ui_api(self):
        panels = server.RHAPI.ui.register_panel('test_panel', "Test Panel", 'test_page', 1)
        self.assertEqual(panels, server.RHAPI.ui.panels)
        self.assertGreater(len(server.RHAPI.ui.panels), 0)
        panel = next(p for p in panels if p.name == 'test_panel')
        panel_match = (panel.name == 'test_panel' and \
                       panel.label == "Test Panel" and \
                       panel.page == 'test_page' and \
                       panel.order == 1)
        self.assertEqual(panel_match, True)

        buttons = server.RHAPI.ui.register_quickbutton('test_panel', 'test_button', "Test Button", server.RHAPI.ui.register_quickbutton)
        button = next(b for b in buttons if b.name == 'test_button')
        button_match = (button.panel == 'test_panel' and \
                        button.name == 'test_button' and \
                        button.label == "Test Button" and \
                        button.fn == server.RHAPI.ui.register_quickbutton)  #pylint: disable=comparison-with-callable
        self.assertEqual(button_match, True)

        bp = Blueprint('test', __name__)
        @bp.route('/bptest')
        def bp_test_page():
            return "test page content"
        server.RHAPI.ui.blueprint_add(bp)
        with server.APP.test_client() as tc:
            resp = tc.get('/bptest')
        self.assertEqual(resp.status_code, 200)

        server.RHAPI.ui.message_speak("Test Speak")
        resp = self.get_response('phonetic_text')
        self.assertEqual(resp['text'], "Test Speak")
        self.assertEqual(resp['domain'], False)
        self.assertEqual(resp['winner_flag'], False)

        server.RHAPI.ui.message_notify("Test Interrupt")
        resp = self.get_response('priority_message')
        self.assertEqual(resp['message'], "Test Interrupt")
        self.assertEqual(resp['interrupt'], False)

        server.RHAPI.ui.message_alert("Test Alert")
        resp = self.get_response('priority_message')
        self.assertEqual(resp['message'], "Test Alert")
        self.assertEqual(resp['interrupt'], True)

    def test_fields_api(self):
        server.RHAPI.fields.register_option(UIField('test_option', 'Test Option', UIFieldType.TEXT), 'test_panel', 1)
        option = server.RHAPI.fields.options[0]
        opt_match = (option.name == 'test_option' and \
                     option.field.label == "Test Option" and \
                     option.field.field_type == UIFieldType.TEXT and \
                     option.panel == 'test_panel' and \
                     option.order == 1)
        self.assertEqual(opt_match, True)

        server.RHAPI.fields.register_pilot_attribute(UIField('test_attribute', 'Test Attribute', UIFieldType.TEXT))
        attr = server.RHAPI.fields.pilot_attributes[0]
        attr_match = (attr.name == 'test_attribute'  and \
                      attr.label == "Test Attribute" and \
                      attr.field_type == UIFieldType.TEXT)
        self.assertEqual(attr_match, True)

        server.RHAPI.fields.register_heat_attribute(UIField('test_attribute', 'Test Attribute', UIFieldType.TEXT))
        attr = server.RHAPI.fields.heat_attributes[0]
        attr_match = (attr.name == 'test_attribute'  and \
                      attr.label == "Test Attribute" and \
                      attr.field_type == UIFieldType.TEXT)
        self.assertEqual(attr_match, True)

        server.RHAPI.fields.register_raceclass_attribute(UIField('test_attribute', 'Test Attribute', UIFieldType.TEXT))
        attr = server.RHAPI.fields.raceclass_attributes[0]
        attr_match = (attr.name == 'test_attribute'  and \
                      attr.label == "Test Attribute" and \
                      attr.field_type == UIFieldType.TEXT)
        self.assertEqual(attr_match, True)

        server.RHAPI.fields.register_race_attribute(UIField('test_attribute', 'Test Attribute', UIFieldType.TEXT))
        attr = server.RHAPI.fields.race_attributes[0]
        attr_match = (attr.name == 'test_attribute'  and \
                      attr.label == "Test Attribute" and \
                      attr.field_type == UIFieldType.TEXT)
        self.assertEqual(attr_match, True)

        server.RHAPI.fields.register_raceformat_attribute(UIField('test_attribute', 'Test Attribute', UIFieldType.TEXT))
        attr = server.RHAPI.fields.race_attributes[0]
        attr_match = (attr.name == 'test_attribute'  and \
                      attr.label == "Test Attribute" and \
                      attr.field_type == UIFieldType.TEXT)
        self.assertEqual(attr_match, True)

    def test_database_api(self):
        server.RHAPI.db.pilot_add()
        server.RHAPI.db.heat_add()
        self.client.emit('load_data', {'load_types': ['pilot_data']})
        ld_pilots = self.get_response('pilot_data')['pilots']
        db_pilots = server.RHAPI.db.pilots
        num_pilots = len(server.RHAPI.db.pilots)
        self.assertGreater(num_pilots, 0)
        num_matched = 0
        for ld_pilot in ld_pilots:
            for db_pilot in db_pilots:
                if ld_pilot['pilot_id'] == db_pilot.id and ld_pilot['callsign'] == db_pilot.callsign and \
                            ld_pilot['phonetic'] == db_pilot.phonetic and ld_pilot['name'] == db_pilot.name and \
                            ld_pilot['team'] == db_pilot.team and ld_pilot['color'] == db_pilot.color and \
                            ld_pilot['active'] == db_pilot.active:
                    num_matched += 1
        self.assertGreater(num_matched, 0)
        self.assertEqual(len(ld_pilots), len(db_pilots))
        self.assertEqual(num_matched, len(db_pilots))
        num_matched = 0
        for ld_pilot in ld_pilots:
            db_pilot = server.RHAPI.db.pilot_by_id(ld_pilot['pilot_id'])
            self.assertNotEqual(db_pilot, None)
            db_pilot_match = (ld_pilot['pilot_id'] == db_pilot.id and ld_pilot['callsign'] == db_pilot.callsign and \
                              ld_pilot['phonetic'] == db_pilot.phonetic and ld_pilot['name'] == db_pilot.name and \
                              ld_pilot['team'] == db_pilot.team and ld_pilot['color'] == db_pilot.color and \
                              ld_pilot['active'] == db_pilot.active)
            self.assertEqual(db_pilot_match, True)
            if db_pilot_match:
                num_matched += 1
        self.assertGreater(num_matched, 0)
        ld_pilot['name'] = 'Test Name'
        ld_pilot['callsign'] = 'testcallsign'
        ld_pilot['phonetic'] ='test phonetic'
        ld_pilot['team'] = 'T'
        ld_pilot['color'] = 'Red'
        new_pilot = server.RHAPI.db.pilot_add(ld_pilot['name'], ld_pilot['callsign'], \
                                              ld_pilot['phonetic'], ld_pilot['team'], ld_pilot['color'])
        self.assertNotEqual(new_pilot, None)
        self.assertEqual(len(server.RHAPI.db.pilots), num_pilots+1)
        db_pilot = server.RHAPI.db.pilot_by_id(new_pilot.id)
        self.assertNotEqual(db_pilot, None)
        db_pilot_match = (ld_pilot['callsign'] == db_pilot.callsign and \
                          ld_pilot['phonetic'] == db_pilot.phonetic and ld_pilot['name'] == db_pilot.name and \
                          ld_pilot['team'] == db_pilot.team and ld_pilot['color'] == db_pilot.color)
        self.assertEqual(db_pilot_match, True)
        ld_pilot['name'] = 'Test Name 2'
        ld_pilot['callsign'] = 'testcallsign2'
        ld_pilot['phonetic'] ='test phonetic 2'
        ld_pilot['team'] = 'G'
        ld_pilot['color'] = 'Green'
        new_pilot2, race_list = server.RHAPI.db.pilot_alter(new_pilot.id, ld_pilot['name'], ld_pilot['callsign'], \
                                                            ld_pilot['phonetic'], ld_pilot['team'], ld_pilot['color'])
        self.assertNotEqual(new_pilot2, None)
        self.assertNotEqual(race_list, None)
        db_pilot = server.RHAPI.db.pilot_by_id(new_pilot.id)
        self.assertNotEqual(db_pilot, None)
        self.assertEqual(db_pilot.id, new_pilot2.id)
        db_pilot_match = (ld_pilot['callsign'] == db_pilot.callsign and \
                          ld_pilot['phonetic'] == db_pilot.phonetic and ld_pilot['name'] == db_pilot.name and \
                          ld_pilot['team'] == db_pilot.team and ld_pilot['color'] == db_pilot.color)
        self.assertEqual(db_pilot_match, True)
        result_flag = server.RHAPI.db.pilot_delete(new_pilot.id)
        self.assertEqual(result_flag, True)
        self.assertEqual(len(server.RHAPI.db.pilots), num_pilots)

        self.client.emit('load_data', {'load_types': ['heat_data']})
        ld_heats = self.get_response('heat_data')['heats']
        db_heats = server.RHAPI.db.heats
        num_heats = len(server.RHAPI.db.heats)
        self.assertGreater(num_pilots, 0)
        num_matched = 0        
        for ld_heat in ld_heats:
            for db_heat in db_heats:
                if ld_heat['id'] == db_heat.id and \
                   ld_heat['name'] == db_heat.name and \
                   ld_heat['displayname'] == db_heat.display_name and \
                   ld_heat['class_id'] == db_heat.class_id and \
                   ld_heat['order'] == db_heat.order and \
                   ld_heat['status'] == db_heat.status and \
                   ld_heat['auto_frequency'] == db_heat.auto_frequency:
                    num_matched += 1
        self.assertGreater(num_matched, 0)
        self.assertEqual(len(ld_heats), len(db_heats))
        self.assertEqual(num_matched, len(db_heats))

        ld_heat['name'] = 'Test Name'
        ld_heat['class_id'] = server.RHAPI.db.raceclass_add(name='test class').id
        ld_heat['auto_frequency'] = False 
        new_heat = server.RHAPI.db.heat_add(name=ld_heat['name'], raceclass=ld_heat['class_id'], auto_frequency=ld_heat['auto_frequency'])
        self.assertNotEqual(new_heat, None)
        self.assertEqual(len(server.RHAPI.db.heats), num_heats+1)
        db_heat = server.RHAPI.db.heat_by_id(new_heat.id)
        self.assertNotEqual(db_heat, None)
        db_heat_match = (ld_heat['name'] == db_heat.name and \
                   ld_heat['class_id'] == db_heat.class_id and \
                   ld_heat['auto_frequency'] == db_heat.auto_frequency)
        self.assertEqual(db_heat_match, True)
        ld_heat['name'] = 'Test Name 2'
        ld_heat['class_id'] = server.RHAPI.db.raceclass_add(name='test class 2').id
        ld_heat['auto_frequency'] = True 
        new_heat2, race_list = server.RHAPI.db.heat_alter(new_heat.id, name=ld_heat['name'], raceclass=ld_heat['class_id'], auto_frequency=ld_heat['auto_frequency'])

        self.assertNotEqual(new_heat2, None)
        self.assertNotEqual(race_list, None)
        db_heat = server.RHAPI.db.heat_by_id(new_heat.id)
        self.assertNotEqual(db_heat, None)
        self.assertEqual(db_heat.id, new_heat2.id)
        db_heat_match = (ld_heat['name'] == db_heat.name and \
                           ld_heat['class_id'] == db_heat.class_id and \
                           ld_heat['auto_frequency'] == db_heat.auto_frequency)
        self.assertEqual(db_heat_match, True)
        result_flag = server.RHAPI.db.heat_delete(new_heat.id)
        self.assertEqual(result_flag, True)
        self.assertEqual(len(server.RHAPI.db.heats), num_heats)

    def make_readonly_test_db(self):
        # saves a race, then copies the database to a scratch file in WAL mode, as the server keeps it
        pilot = server.RHAPI.db.pilot_add()
        heat = server.RHAPI.db.heat_add()
        slots = server.RHAPI.db.slots_by_heat(heat.id)
        server.RHAPI.db.slot_alter(slots[0].id, pilot=pilot.id)
        server.RHAPI.race.heat = heat.id
        self.stage_race()
        server.RHAPI.race.stop()
        server.RHAPI.race.save()
        self.addCleanup(server.RHAPI.db.races_clear)  # leaves the heat, pilot and format deletable by later tests
        tmp_dir = tempfile.mkdtemp(prefix='rh_test_ro_')
        path = os.path.join(tmp_dir, 'copy.db')
        def remove_db():
            for name in (path, path + '-wal', path + '-shm'):
                if os.path.exists(name):
                    os.remove(name)
            os.rmdir(tmp_dir)
        self.addCleanup(remove_db)
        source = sqlite3.connect(server.RaceContext.rhdata._DB_FILE_NAME)
        target = sqlite3.connect(path)
        source.backup(target)
        source.close()
        target.execute('PRAGMA journal_mode=WAL')
        target.close()
        return path

    def readonly_db_contents(self, reader):
        return {
            'races': [race.asdict() for race in reader.races],
            'pilotruns': [run.asdict() for run in reader.pilotruns],
            'history': [server.RHAPI.db.pilotrun_history(run) for run in reader.pilotruns],
            'laps': [[lap.asdict() for lap in reader.laps_by_pilotrun(run.id)] for run in reader.pilotruns],
        }

    def test_database_open_readonly_bytes(self):
        path = self.make_readonly_test_db()
        with open(path, 'rb') as db_file:
            data = db_file.read()
        self.assertEqual(data[18:20], b'\x02\x02')  # WAL mode
        with server.RHAPI.db.open_readonly(path) as from_file:
            self.assertEqual(from_file.path, path)
            self.assertEqual(from_file.name, 'copy.db')
            expected = self.readonly_db_contents(from_file)
        self.assertGreater(len(expected['races']), 0)
        self.assertGreater(len(expected['pilotruns']), 0)
        for source in (data, bytearray(data), memoryview(data)):
            with server.RHAPI.db.open_readonly(source, 'upload.db') as reader:
                self.assertIsNone(reader.path)
                self.assertEqual(reader.name, 'upload.db')
                self.assertEqual(reader.server_api, server.RaceContext.rhdata.server_api)
                self.assertEqual(self.readonly_db_contents(reader), expected)
        reader = server.RHAPI.db.open_readonly(data)
        self.assertEqual(reader.name, '(in memory)')
        with self.assertRaises(sqlite3.OperationalError):
            reader._conn.execute('DELETE FROM saved_race_meta')
        reader.close()
        self.assertIsNone(reader._conn)
        with self.assertRaises(ValueError):
            reader.races

    def test_database_open_readonly_bad_bytes(self):
        for data in (b'', bytearray(), memoryview(b''), b'not a database' * 100):
            with self.assertRaises(ValueError):
                server.RHAPI.db.open_readonly(data, 'bad.db')
        with tempfile.TemporaryDirectory(prefix='rh_test_ro_') as tmp_dir:
            other_path = os.path.join(tmp_dir, 'other.db')
            other_db = sqlite3.connect(other_path)
            other_db.execute('CREATE TABLE other (id INTEGER)')
            other_db.commit()
            other_db.close()
            with open(other_path, 'rb') as db_file:
                data = db_file.read()
        with self.assertRaises(ValueError):
            server.RHAPI.db.open_readonly(data)
        path = self.make_readonly_test_db()
        conn = sqlite3.connect(path)
        conn.execute("UPDATE global_settings SET option_value = ? WHERE option_name = 'server_api'",
                     (str(server.RaceContext.rhdata.server_api + 1),))
        conn.commit()
        conn.close()
        with open(path, 'rb') as db_file:
            data = db_file.read()
        with self.assertRaisesRegex(ValueError, 'newer'):
            server.RHAPI.db.open_readonly(data)

    def test_database_open_readonly_bytes_fallback(self):
        import util.DatabaseReader as DatabaseReader  # as RHAPI imports it
        path = self.make_readonly_test_db()
        with open(path, 'rb') as db_file:
            data = db_file.read()
        with server.RHAPI.db.open_readonly(path) as from_file:
            expected = self.readonly_db_contents(from_file)
        temp_dir = tempfile.mkdtemp(prefix='rh_test_ro_tmp_')
        self.addCleanup(os.rmdir, temp_dir)
        with mock.patch.object(DatabaseReader, '_HAS_DESERIALIZE', False), \
                mock.patch.object(tempfile, 'tempdir', temp_dir), \
                mock.patch.object(tempfile, 'NamedTemporaryFile', wraps=tempfile.NamedTemporaryFile) as named_temp:
            with server.RHAPI.db.open_readonly(data, 'upload.db') as reader:
                self.assertEqual(os.listdir(temp_dir), [])
                self.assertEqual(reader.name, 'upload.db')
                self.assertEqual(self.readonly_db_contents(reader), expected)
                with self.assertRaises(sqlite3.OperationalError):
                    reader._conn.execute('DELETE FROM saved_race_meta')
            with self.assertRaises(ValueError):
                server.RHAPI.db.open_readonly(b'not a database' * 100)
            self.assertEqual(named_temp.call_count, 2)
        self.assertEqual(os.listdir(temp_dir), [])

    def test_race_api(self):
        heat = server.RHAPI.db.heat_add()
        server.RHAPI.race.heat = None
        self.assertEqual(server.RHAPI.race.heat, None)
        server.RHAPI.race.heat = heat.id
        self.assertEqual(server.RHAPI.race.heat, heat.id)

    def test_attributes(self):
        # Ensure there is a stored pilot, heat, class, and race
        pilot = server.RHAPI.db.pilot_add()
        heat = server.RHAPI.db.heat_add()
        raceclass = server.RHAPI.db.raceclass_add(name='test class')
        server.RHAPI.db.slot_alter(server.RHAPI.db.slots_by_heat(heat.id)[0].id, pilot=pilot.id)
        server.RHAPI.race.heat = heat.id
        self.stage_race()
        server.RHAPI.race.stop()
        server.RHAPI.race.save()
        self.addCleanup(server.RHAPI.db.races_clear)
        race = server.RHAPI.db.races[-1]
        format = server.RHAPI.db.raceformats[0]

        server.RHAPI.db.pilot_alter(pilot.id, attributes={'test_attribute': 'test-pilot-attr'})
        server.RHAPI.db.heat_alter(heat.id, attributes={'test_attribute': 'test-heat-attr'})
        server.RHAPI.db.raceclass_alter(raceclass.id, attributes={'test_attribute': 'test-raceclass-attr'})
        server.RHAPI.db.race_alter(race.id, attributes={'test_attribute': 'test-race-attr'})
        server.RHAPI.db.raceformat_alter(format.id, attributes={'test_attribute': 'test-format-attr'})

        attributes_by_obj = server.RHAPI.db.pilot_attributes(pilot)
        #attributes_by_id = server.RHAPI.db.pilot_attributes(pilot.id)
        #self.assertEqual(attributes_by_obj, attributes_by_id)
        attr_by_obj = server.RHAPI.db.pilot_attribute_value(pilot, 'test_attribute')
        self.assertEqual(attr_by_obj, 'test-pilot-attr')

        attributes_by_obj = server.RHAPI.db.heat_attributes(heat)
        #attributes_by_id = server.RHAPI.db.heat_attributes(heat.id)
        #self.assertEqual(attributes_by_obj, attributes_by_id)
        attr_by_obj = server.RHAPI.db.heat_attribute_value(heat, 'test_attribute')
        self.assertEqual(attr_by_obj, 'test-heat-attr')

        attributes_by_obj = server.RHAPI.db.raceclass_attributes(raceclass)
        #attributes_by_id = server.RHAPI.db.raceclass_attributes(raceclass.id)
        #self.assertEqual(attributes_by_obj, attributes_by_id)
        attr_by_obj = server.RHAPI.db.raceclass_attribute_value(raceclass, 'test_attribute')
        self.assertEqual(attr_by_obj, 'test-raceclass-attr')

        attributes_by_obj = server.RHAPI.db.race_attributes(race)
        #attributes_by_id = server.RHAPI.db.race_attributes(race.id)
        #self.assertEqual(attributes_by_obj, attributes_by_id)
        attr_by_obj = server.RHAPI.db.race_attribute_value(race, 'test_attribute')
        self.assertEqual(attr_by_obj, 'test-race-attr')

        attributes_by_obj = server.RHAPI.db.raceformat_attributes(format)
        #attributes_by_id = server.RHAPI.db.raceformat_attributes(format.id)
        #self.assertEqual(attributes_by_obj, attributes_by_id)
        attr_by_obj = server.RHAPI.db.raceformat_attribute_value(format, 'test_attribute')
        self.assertEqual(attr_by_obj, 'test-format-attr')

    def test_pilotrun_alter(self):
        pilot = server.RHAPI.db.pilot_add()
        heat = server.RHAPI.db.heat_add()
        slots = server.RHAPI.db.slots_by_heat(heat.id)
        server.RHAPI.db.slot_alter(slots[0].id, pilot=pilot.id)
        server.RHAPI.race.heat = heat.id
        self.stage_race()
        server.RHAPI.race.stop()
        server.RHAPI.race.save()

        race = server.RHAPI.db.races[-1]
        runs = server.RHAPI.db.pilotruns_by_race(race.id)
        self.assertGreater(len(runs), 0)
        run = runs[0]

        events_seen = []
        server.RHAPI.events.on(Evt.LAPS_RESAVE, lambda args: events_seen.append(args), name='test_pilotrun_alter_listener')

        result = server.RHAPI.db.pilotrun_alter(run.id, enter_at=111, exit_at=77, laps=[
            {'lap_time_stamp': 1000, 'lap_time': 1000, 'source': LapSource.MANUAL, 'deleted': False},
            {'lap_time_stamp': 2500, 'lap_time': 1500, 'source': LapSource.MANUAL, 'deleted': False},
        ])
        self.assertTrue(result)

        altered = server.RHAPI.db.pilotrun_by_id(run.id)
        self.assertEqual(altered.enter_at, 111)
        self.assertEqual(altered.exit_at, 77)

        new_laps = server.RHAPI.db.laps_by_pilotrun(run.id)
        self.assertEqual(len(new_laps), 2)
        self.assertEqual(new_laps[0].lap_time, 1000)
        self.assertEqual(new_laps[1].lap_time, 1500)
        self.assertTrue(new_laps[0].lap_time_formatted)  # auto-computed since omitted from input

        # in-memory last_race copy must reflect the correction, not just the DB
        last_race = server.RaceContext.last_race
        self.assertIsNotNone(last_race)
        self.assertEqual(last_race.db_id, race.id)
        last_race_laps = last_race.node_laps[run.node_index]
        self.assertEqual(len(last_race_laps), 2)
        self.assertEqual(last_race_laps[0].lap_time, 1000)
        self.assertEqual(last_race_laps[1].lap_time, 1500)

        gevent.sleep(0.1)  # LAPS_RESAVE listeners run async (priority >= 100)
        self.assertEqual(len(events_seen), 1)
        self.assertEqual(events_seen[0]['race_id'], race.id)
        self.assertEqual(events_seen[0]['pilot_id'], run.pilot_id)

        # only enter/exit, no laps touched
        result = server.RHAPI.db.pilotrun_alter(run.id, enter_at=50)
        self.assertTrue(result)
        altered = server.RHAPI.db.pilotrun_by_id(run.id)
        self.assertEqual(altered.enter_at, 50)
        self.assertEqual(altered.exit_at, 77)
        self.assertEqual(len(server.RHAPI.db.laps_by_pilotrun(run.id)), 2)

        # nonexistent pilotrace_id
        self.assertFalse(server.RHAPI.db.pilotrun_alter(999999999))

        server.RHAPI.events.off(Evt.LAPS_RESAVE, 'test_pilotrun_alter_listener')

    def test_calibration_suggestion(self):
        # three clean gate passes over a flat noise floor
        start = 1000.0
        values, times = three_pass_trace(start)
        result, reason = calibration.suggest_calibration(values, times, start, True, 0, 10000, 0, 0)
        self.assertIsNone(reason)
        self.assertEqual(result.lap_count, 3)
        self.assertTrue(47 < result.exit_at < result.enter_at < 110)
        stamps = [lap['lap_time_stamp'] / 1000.0 for lap in result.laps if not lap['deleted']]
        for stamp, pass_time in zip(stamps, (5.0, 35.0, 65.0)):
            self.assertAlmostEqual(stamp, pass_time, delta=0.5)
        self.assertEqual(calibration.suggest_calibration([45, 46, 47] * 100, [start + i / 10.0 for i in range(300)],
                                                         start, True, 0, 10000, 0, 0),
                         (None, calibration.NoSuggestion.WEAK_SIGNAL))

        # the same trace stored on a saved pilot run, through RHAPI and the socket event
        pilot = server.RHAPI.db.pilot_add()
        heat = server.RHAPI.db.heat_add()
        server.RHAPI.db.slot_alter(server.RHAPI.db.slots_by_heat(heat.id)[0].id, pilot=pilot.id)
        server.RHAPI.race.raceformat = server.RHAPI.db.raceformat_add(name='no time limit', unlimited_time=1).id
        server.RHAPI.race.heat = heat.id
        self.stage_race()
        server.RHAPI.race.stop()
        server.RHAPI.race.save()
        race = server.RHAPI.db.races[-1]
        run = server.RHAPI.db.pilotruns_by_race(race.id)[0]
        with server.RaceContext.rhdata.get_db_session_handle():
            stored_run = server.RaceContext.rhdata.get_savedPilotRace(run.id)
            stored_run.history_values = json.dumps(values)
            stored_run.history_times = json.dumps([t - start + race.start_time for t in times])
            server.RaceContext.rhdata.commit()
        api_result = server.RHAPI.db.pilotrun_suggest_calibration(run.id)
        self.assertEqual(api_result, {'enter_at': result.enter_at, 'exit_at': result.exit_at, 'lap_count': 3})

        self.client.get_received()
        self.client.emit('suggest_calibration', {'pilotrace_id': run.id, 'node': run.node_index})
        replies = [r['args'][0] for r in self.client.get_received() if r['name'] == 'calibration_suggestion']
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]['pilotrace_id'], run.id)
        self.assertEqual((replies[0]['enter_at'], replies[0]['exit_at'], replies[0]['lap_count']),
                         (result.enter_at, result.exit_at, 3))

        server.RHAPI.db.races_clear()  # a saved race would block the heat/pilot delete tests

    def auto_adjust_heat(self):
        '''Heat with a pilot in seat 0, run with a format that has no time limit; returns the pilot.'''
        pilot = server.RHAPI.db.pilot_add()
        heat = server.RHAPI.db.heat_add()
        server.RHAPI.db.slot_alter(server.RHAPI.db.slots_by_heat(heat.id)[0].id, pilot=pilot.id)
        server.RHAPI.race.raceformat = server.RHAPI.db.raceformat_add(name='no time limit', unlimited_time=1).id
        server.RHAPI.race.heat = heat.id
        return pilot

    def start_race_with_lap(self):
        '''Running race with seat 0 at EnterAt/ExitAt 120/115, one lap at 35 s and the three-pass history.'''
        race = server.RaceContext.race
        self.stage_race()
        for _ in range(100):
            if race.race_status == RaceStatus.RACING:
                break
            gevent.sleep(0.1)
        self.assertEqual(race.race_status, RaceStatus.RACING)
        node = server.RaceContext.interface.nodes[0]
        server.RaceContext.calibration.set_enter_at_level(0, 120)
        server.RaceContext.calibration.set_exit_at_level(0, 115)
        race.add_lap(node, race.start_time_monotonic + 35.0, LapSource.API)
        node.history_values, node.history_times = three_pass_trace(race.start_time_monotonic)
        return race, node

    def replies(self, event):
        return [resp['args'][0] for resp in self.client.get_received() if resp['name'] == event]

    def save_race_for_results(self):
        self.auto_adjust_heat()
        self.stage_race()
        server.RHAPI.race.stop()
        server.RHAPI.race.save()
        self.addCleanup(server.RHAPI.db.races_clear)
        self.assertTrue(server.RHAPI.eventresults.results['heats'])

    def test_clear_races_invalidates_results(self):
        self.save_race_for_results()
        server.RHAPI.db.races_clear()
        self.assertEqual(server.RHAPI.eventresults.results['heats'], {})

    def check_clear_during_results_build(self, method):
        self.save_race_for_results()
        rhdata = server.RaceContext.rhdata
        with rhdata.get_db_session_handle():
            rhdata.clear_results_savedRaceMeta(rhdata.get_savedRaceMetas()[0])
        server.RaceContext.pagecache.set_valid(False)
        original = getattr(rhdata, method)

        def clear_once(*args, **kwargs):
            if rhdata.get_savedRaceMetas():
                gevent.spawn(server.RHAPI.db.races_clear).get(timeout=5)
            return original(*args, **kwargs)

        with mock.patch.object(rhdata, method, clear_once):
            self.assertEqual(server.RHAPI.eventresults.results['heats'], {})
        self.assertEqual(server.RHAPI.db.races, [])
        self.assertEqual(server.RHAPI.eventresults.results['heats'], {})

    def test_clear_races_during_lap_read(self):
        self.check_clear_during_results_build('get_savedRaceLaps_by_savedPilotRace')

    def test_clear_races_before_leaderboard_lookup(self):
        self.check_clear_during_results_build('get_savedRaceMeta_by_heat_round')

    def test_clear_races_after_rounds_assembled(self):
        self.check_clear_during_results_build('get_results_event')

    def check_delete_race_during_results_build(self, target, method):
        '''One of a heat's two races is deleted once 'method' has run during a results build.'''
        pilot = self.auto_adjust_heat()
        heat_id = server.RHAPI.race.heat
        raceclass = server.RHAPI.db.raceclass_add(name='delete during build', win_condition='last_heat_position')
        server.RHAPI.db.heat_alter(heat_id, raceclass=raceclass.id)
        self.addCleanup(server.RHAPI.db.races_clear)
        for _ in range(2):
            server.RHAPI.race.heat = heat_id
            race, node = self.start_race_with_lap()
            race.add_lap(node, race.start_time_monotonic + 65.0, LapSource.API)
            server.RHAPI.race.stop()
            server.RHAPI.race.save()
        races = server.RHAPI.db.races_by_heat(heat_id)
        self.assertEqual(len(races), 2)
        with server.RaceContext.rhdata.get_db_session_handle():
            server.RaceContext.rhdata.clear_results_all()
        server.RaceContext.pagecache.set_valid(False)
        original = getattr(target, method)
        started, deleted = [], []

        def delete_once(*args, **kwargs):
            result = original(*args, **kwargs)
            if not started:
                started.append(True)
                deleted.append(gevent.spawn(server.RHAPI.db.race_delete, races[1].id).get(timeout=5))
            return result

        with mock.patch.object(target, method, delete_once):
            results = server.RHAPI.eventresults.results
        self.assertEqual(deleted, [True])
        self.assertEqual(len(results['heats'][heat_id]['rounds']), 1)
        for leaderboard in (results['heats'][heat_id]['leaderboard'], results['classes'][raceclass.id]['leaderboard'],
                            results['event_leaderboard']):
            row = next(row for row in leaderboard['by_race_time'] if row['pilot_id'] == pilot.id)
            self.assertEqual((row['starts'], row['laps']), (1, 1))

    def test_delete_race_during_rounds_read(self):
        self.check_delete_race_during_results_build(server.RaceContext.rhdata, 'get_savedRaceMetas_by_heat')

    def test_delete_race_during_heat_results(self):
        self.check_delete_race_during_results_build(server.Results, 'build_leaderboard_heat')

    def test_delete_race_during_class_results(self):
        self.check_delete_race_during_results_build(server.Results, 'build_leaderboard_class')

    def test_delete_race_during_event_results(self):
        self.check_delete_race_during_results_build(server.Results, 'build_leaderboard_event')

    def test_pilotrun_auto_adjust(self):
        self.auto_adjust_heat()
        self.stage_race()
        server.RHAPI.race.stop()
        server.RHAPI.race.save()
        race = server.RHAPI.db.races[-1]
        run = server.RHAPI.db.pilotruns_by_race(race.id)[0]
        values, times = three_pass_trace(race.start_time)
        with server.RaceContext.rhdata.get_db_session_handle():
            stored_run = server.RaceContext.rhdata.get_savedPilotRace(run.id)
            stored_run.history_values = json.dumps(values)
            stored_run.history_times = json.dumps(times)
            stored_run.enter_at = 120
            stored_run.exit_at = 115
            server.RaceContext.rhdata.commit()
        server.RHAPI.db.pilotrun_alter(run.id, laps=[
            {'lap_time_stamp': 50000, 'lap_time': 50000, 'source': LapSource.MANUAL, 'deleted': False}])
        server.RaceContext.calibration.set_enter_at_level(run.node_index, 100)
        server.RaceContext.calibration.set_exit_at_level(run.node_index, 95)
        node = server.RaceContext.interface.nodes[run.node_index]

        def profile_levels():
            profile = server.RaceContext.race.profile
            return (json.loads(profile.enter_ats)['v'][run.node_index], json.loads(profile.exit_ats)['v'][run.node_index])

        def priority_messages():
            return [reply['message'] for reply in self.replies('priority_message')]

        # the recalculated laps replace the run's laps, keeping the manual lap, and the node gets the new levels
        self.client.get_received()
        result = server.RHAPI.db.pilotrun_auto_adjust(run.id)
        self.assertEqual((result['mode'], result['lap_count'], result['laps_added']), ('replace', 4, 3))
        laps = server.RHAPI.db.laps_by_pilotrun(run.id)
        self.assertEqual(sorted(lap.source for lap in laps), [LapSource.MANUAL] + [LapSource.RECALC] * 3)
        stored_run = server.RHAPI.db.pilotrun_by_id(run.id)
        self.assertEqual((stored_run.enter_at, stored_run.exit_at), (result['enter_at'], result['exit_at']))
        self.assertEqual((node.enter_at_level, node.exit_at_level), (result['enter_at'], result['exit_at']))
        self.assertEqual(profile_levels(), (result['enter_at'], result['exit_at']))
        messages = priority_messages()
        self.assertIn('EnterAt/ExitAt adjusted for {} Round {} / {}: EnterAt {}, ExitAt {}'.format(
            server.RHAPI.db.heat_by_id(race.heat_id).display_name, race.round_id,
            server.RHAPI.db.pilot_by_id(run.pilot_id).callsign, result['enter_at'], result['exit_at']), messages)
        self.assertFalse(any('Race times adjusted' in message for message in messages))

        self.assertTrue(server.RHAPI.db.pilotrun_auto_adjust_undo(run.id))
        laps = server.RHAPI.db.laps_by_pilotrun(run.id)
        self.assertEqual([lap.source for lap in laps], [LapSource.MANUAL])
        stored_run = server.RHAPI.db.pilotrun_by_id(run.id)
        self.assertEqual((stored_run.enter_at, stored_run.exit_at), (120, 115))
        self.assertEqual((node.enter_at_level, node.exit_at_level), (100, 95))
        self.assertEqual(profile_levels(), (100, 95))
        messages = priority_messages()
        self.assertTrue(any(message.startswith('EnterAt/ExitAt restored for ') and
                            message.endswith(': EnterAt 100, ExitAt 95') for message in messages))
        self.assertFalse(any('Race times adjusted' in message for message in messages))
        self.assertFalse(server.RHAPI.db.pilotrun_auto_adjust_undo(run.id))

        self.client.get_received()
        self.client.emit('auto_adjust_laps', {'pilotrace_id': run.id})
        reply = self.replies('laps_auto_adjusted')[0]
        self.assertEqual((reply['action'], reply['node_index'], reply['lap_count']), ('adjusted', run.node_index, 4))
        self.client.emit('undo_auto_adjust', {'pilotrace_id': run.id})
        reply = self.replies('laps_auto_adjusted')[0]
        self.assertEqual((reply['action'], reply['laps_added']), ('undone', -3))

        gevent.sleep(1)  # let the result cache rebuilds finish
        server.RHAPI.db.races_clear()  # a saved race would block the heat/pilot delete tests

    def test_seat_auto_adjust_recover(self):
        pilot = self.auto_adjust_heat()
        race, node = self.start_race_with_lap()

        # the passes at 5 and 65 s are added around the lap at 35 s
        self.client.get_received()
        self.client.emit('auto_adjust_laps', {'pilot_id': pilot.id})
        reply = self.replies('laps_auto_adjusted')[0]
        self.assertEqual((reply['mode'], reply['node_index'], reply['pilot_id'], reply['laps_added'], reply['lap_count']),
                         ('recover', 0, pilot.id, 2, 3))
        active = race.get_active_laps()[0]
        self.assertEqual([lap.lap_number for lap in active], [0, 1, 2])
        self.assertEqual([lap.source for lap in active], [LapSource.RECALC, LapSource.API, LapSource.RECALC])
        self.assertEqual((node.enter_at_level, node.exit_at_level), (reply['enter_at'], reply['exit_at']))
        self.assertEqual(json.loads(race.profile.enter_ats)['v'][0], reply['enter_at'])

        # the recovered laps are the first and third, each timed from the crossing before it
        stamps = [lap.lap_time_stamp for lap in active]
        recovered = reply['recovered_laps']
        self.assertEqual(len(recovered), reply['laps_added'])
        self.assertEqual([lap['lap_time_stamp'] for lap in recovered], [stamps[0], stamps[2]])
        self.assertEqual([lap['lap_number'] for lap in recovered],
                         [race.get_displayed_lap_number(0), race.get_displayed_lap_number(2)])
        self.assertEqual([round(lap['lap_time']) for lap in recovered],
                         [round(stamps[0]), round(stamps[2] - stamps[1])])
        self.assertEqual([lap['lap_time_formatted'] for lap in recovered],
                         [active[0].lap_time_formatted, active[2].lap_time_formatted])

        self.client.emit('undo_auto_adjust', {'pilot_id': pilot.id})
        reply = self.replies('laps_auto_adjusted')[0]
        self.assertEqual((reply['action'], reply['laps_added'], reply['recovered_laps']), ('undone', -2, []))
        self.assertEqual([lap.source for lap in race.get_active_laps()[0]], [LapSource.API])
        self.assertEqual((node.enter_at_level, node.exit_at_level), (120, 115))
        self.assertFalse(server.RHAPI.race.seat_auto_adjust_undo(0))

        race.discard_laps()

    def test_seat_auto_adjust_no_missed_lap(self):
        self.auto_adjust_heat()
        race, node = self.start_race_with_lap()
        self.assertEqual(server.RHAPI.race.seat_auto_adjust(0)['laps_added'], 2)

        # with every pass counted, nothing changes and the earlier undo is kept
        server.RaceContext.calibration.set_enter_at_level(0, 100)
        server.RaceContext.calibration.set_exit_at_level(0, 95)
        self.assertEqual(server.RaceContext.calibration.auto_adjust_seat(0),
                         (None, calibration.NoSuggestion.NO_MISSED_LAP))
        self.assertEqual((node.enter_at_level, node.exit_at_level), (100, 95))
        self.assertEqual(json.loads(race.profile.enter_ats)['v'][0], 100)

        self.assertTrue(server.RHAPI.race.seat_auto_adjust_undo(0))
        self.assertEqual([lap.source for lap in race.get_active_laps()[0]], [LapSource.API])
        self.assertEqual((node.enter_at_level, node.exit_at_level), (120, 115))

        race.discard_laps()

    def test_seat_auto_adjust_replace(self):
        self.auto_adjust_heat()
        race, node = self.start_race_with_lap()
        server.RHAPI.race.stop()
        self.assertEqual(race.race_status, RaceStatus.DONE)
        node.history_values, node.history_times = three_pass_trace(race.start_time_monotonic)

        # the recalculated laps replace the seat's laps, keeping the API lap
        result = server.RHAPI.race.seat_auto_adjust(0)
        self.assertEqual((result['mode'], result['lap_count'], result['laps_added']), ('replace', 4, 3))
        self.assertEqual(result['recovered_laps'], [])
        self.assertEqual(sorted(lap.source for lap in race.node_laps[0]), [LapSource.RECALC] * 3 + [LapSource.API])

        self.assertTrue(server.RHAPI.race.seat_auto_adjust_undo(0))
        self.assertEqual([lap.source for lap in race.get_active_laps()[0]], [LapSource.API])
        self.assertEqual((node.enter_at_level, node.exit_at_level), (120, 115))

        race.discard_laps()

    def test_replace_laps_keeps_peaks(self):
        self.auto_adjust_heat()
        race, node = self.start_race_with_lap()
        server.RHAPI.race.stop()
        def peaks():
            return [lap.peak_rssi for lap in race.node_laps[0]]

        # laps committed from the Run page popup (a manual lap has no peak)
        laps = [{'lap_time_stamp': 5000, 'lap_time': 5000, 'source': LapSource.REALTIME, 'deleted': False, 'peak_rssi': 141},
                {'lap_time_stamp': 9000, 'lap_time': 0, 'source': LapSource.REALTIME, 'deleted': True, 'peak_rssi': 88},
                {'lap_time_stamp': 20000, 'lap_time': 15000, 'source': LapSource.MANUAL, 'deleted': False}]
        self.client.emit('replace_current_laps', {'seat': 0, 'laps': laps, 'enter_at': 120, 'exit_at': 115})
        self.assertEqual(peaks(), [141, 88, None])
        self.assertEqual([lap.lap_number for lap in race.node_laps[0]], [0, 1, 1])
        self.assertTrue(all(lap.lap_time_formatted for lap in race.node_laps[0]))

        # Auto Adjust and undo
        node.history_values, node.history_times = three_pass_trace(race.start_time_monotonic)
        self.assertIsNotNone(server.RHAPI.race.seat_auto_adjust(0))
        self.assertEqual([lap.peak_rssi for lap in race.node_laps[0] if lap.source == LapSource.RECALC], [110, 110, 110])
        self.assertTrue(server.RHAPI.race.seat_auto_adjust_undo(0))
        self.assertEqual(peaks(), [141, 88, None])

        # RHAPI
        server.RHAPI.race.laps_replace(0, [{'lap_time_stamp': 5000, 'lap_time': 5000, 'peak_rssi': 99},
                                           {'lap_time_stamp': 20000, 'lap_time': 15000}])
        self.assertEqual(peaks(), [99, None])

        # saved race, and the copy of the last race after its laps are changed
        server.RHAPI.race.save()
        saved_race = server.RHAPI.db.races[-1]
        run = next(run for run in server.RHAPI.db.pilotruns_by_race(saved_race.id) if run.node_index == 0)
        self.assertEqual([lap.peak_rssi for lap in server.RHAPI.db.laps_by_pilotrun(run.id)], [99, None])
        server.RaceContext.rhdata.resave_pilotrun(run.id, laps=laps)
        self.assertEqual([lap.peak_rssi for lap in server.RHAPI.db.laps_by_pilotrun(run.id)], [141, 88, None])
        self.assertEqual([lap.peak_rssi for lap in server.RaceContext.last_race.node_laps[0]], [141, 88, None])

        gevent.sleep(1)  # let the result cache rebuilds finish
        server.RHAPI.db.races_clear()  # a saved race would block the heat/pilot delete tests

    def test_auto_adjust_keeps_final_lap(self):
        self._restore_race_after()
        values, times = three_pass_trace(1000.0)
        def suggest(race_time_sec):
            suggestion, _ = calibration.suggest_calibration(values, times, 1000.0, False, race_time_sec, 10000, 0, 0)
            return [(round(lap['lap_time_stamp'] / 1000), lap['deleted']) for lap in suggestion.laps], suggestion.lap_count
        # the first pass after the race time is the final lap, also when the race time ends during it
        for race_time_sec in (60, 64.5, 65.5):
            self.assertEqual(suggest(race_time_sec), ([(5, False), (35, False), (65, False)], 3))

        # race with the last pass after its 60 s race time
        self.auto_adjust_heat()
        server.RHAPI.race.raceformat = server.RHAPI.db.raceformat_add(name='60 seconds', unlimited_time=0, race_time_sec=60).id
        race, _ = self.start_race_with_lap()
        race.node_laps[0] = []
        server.RHAPI.race.stop()
        self.assertEqual(server.RHAPI.race.seat_auto_adjust(0)['lap_count'], 3)
        self.assertEqual([round(lap.lap_time_stamp / 1000) for lap in race.node_laps[0]], [5, 35, 65])

        # the same race saved
        server.RHAPI.race.save()
        saved_race = server.RHAPI.db.races[-1]
        run = next(run for run in server.RHAPI.db.pilotruns_by_race(saved_race.id) if run.node_index == 0)
        self.assertEqual(server.RHAPI.db.pilotrun_auto_adjust(run.id)['lap_count'], 3)
        gevent.sleep(1)  # let the result cache rebuilds finish
        server.RHAPI.db.races_clear()  # a saved race would block the heat/pilot delete tests

    def test_seat_auto_adjust_not_racing(self):
        self.auto_adjust_heat()
        server.RaceContext.race.discard_laps()
        self.assertIsNone(server.RHAPI.race.seat_auto_adjust(0))
        self.client.get_received()
        self.client.emit('auto_adjust_laps', {'node': 0})
        reply = self.replies('laps_auto_adjusted')[0]
        self.assertEqual((reply['enter_at'], reply['reason']), (None, calibration.NoSuggestion.NOT_RACING))

    def test_lap_insert(self):
        self.auto_adjust_heat()
        race, node = self.start_race_with_lap()
        race.add_lap(node, race.start_time_monotonic + 65.0, LapSource.API)

        # a lap between the two renumbers the later lap and shortens its lap time
        lap_index = server.RHAPI.race.lap_insert(0, 50000)
        self.assertEqual(race.node_laps[0][lap_index].lap_time_stamp, 50000)
        self.assertEqual([(lap.lap_number, round(lap.lap_time)) for lap in race.get_active_laps()[0]],
                         [(0, 35000), (1, 15000), (2, 15000)])

        race.discard_laps()
        self.assertIsNone(server.RHAPI.race.lap_insert(0, 20000))

    def test_fastest_lap_skips_ignored_laps(self):
        self.auto_adjust_heat()
        config = server.RaceContext.serverconfig
        self.addCleanup(config.set_item, 'TIMING', 'MinLapBehavior', config.get_item_int('TIMING', 'MinLapBehavior'))
        config.set_item('TIMING', 'MinLapBehavior', 2)  # ignore lower peaks
        race, node = self.start_race_with_lap()
        race.node_laps[0] = []

        # each gate pass is recorded twice, and the lower peak of the two is ignored
        for seconds, peak in ((5, 80), (6, 100), (36, 100), (38, 80), (61, 100), (62, 80)):
            race.add_lap(node, race.start_time_monotonic + seconds, LapSource.REALTIME, peak=peak)

        seat = race.get_lap_results()['node_index'][0]
        self.assertEqual([lap['deleted'] for lap in seat['laps']], [True, False, False, True, False, True])
        # laps are 30 and 25 s; the ignored passes and the first crossing are not the fastest lap
        self.assertEqual(seat['fastest_lap_index'], 4)

        race.discard_laps()

    def test_resave_laps_socket(self):
        pilot = server.RHAPI.db.pilot_add()
        heat = server.RHAPI.db.heat_add()
        slots = server.RHAPI.db.slots_by_heat(heat.id)
        server.RHAPI.db.slot_alter(slots[0].id, pilot=pilot.id)
        server.RHAPI.race.heat = heat.id
        self.stage_race()
        server.RHAPI.race.stop()
        server.RHAPI.race.save()

        race = server.RHAPI.db.races[-1]
        run = server.RHAPI.db.pilotruns_by_race(race.id)[0]

        self.client.emit('resave_laps', {
            'heat_id': race.heat_id,
            'round_id': race.round_id,
            'callsign': 'Test Pilot',
            'race_id': race.id,
            'pilotrace_id': run.id,
            'seat': run.node_index,
            'pilot_id': run.pilot_id,
            'laps': [
                {'lap_time_stamp': 3000, 'lap_time': 3000, 'source': LapSource.MANUAL, 'deleted': False},
            ],
            'enter_at': 123,
            'exit_at': 45,
        })

        altered = server.RHAPI.db.pilotrun_by_id(run.id)
        self.assertEqual(altered.enter_at, 123)
        self.assertEqual(altered.exit_at, 45)

        new_laps = server.RHAPI.db.laps_by_pilotrun(run.id)
        self.assertEqual(len(new_laps), 1)
        self.assertEqual(new_laps[0].lap_time, 3000)
        self.assertTrue(new_laps[0].lap_time_formatted)

    def test_rhapi_frequencyset(self):
        original_set = server.RHAPI.race.frequencyset
        num_sets = len(server.RHAPI.db.frequencysets)
        frequencyset_1 = server.RHAPI.db.frequencyset_add()
        frequencyset_2 = server.RHAPI.db.frequencyset_add()
        self.assertEqual(num_sets + 2, len(server.RHAPI.db.frequencysets))
        self.assertNotEqual(frequencyset_1.id, frequencyset_2.id)
        server.RHAPI.race.frequencyset = frequencyset_1.id
        self.assertEqual(server.RHAPI.race.frequencyset.id, frequencyset_1.id)
        server.RHAPI.race.frequencyset = frequencyset_2.id
        self.assertEqual(server.RHAPI.race.frequencyset.id, frequencyset_2.id)
        server.RHAPI.race.frequencyset = original_set.id
        result = server.RHAPI.db.frequencyset_delete(frequencyset_1)
        self.assertEqual(result, True)
        result = server.RHAPI.db.frequencyset_delete(frequencyset_2.id)
        self.assertEqual(result, True)
        self.assertEqual(num_sets, len(server.RHAPI.db.frequencysets))

    def test_rhapi_format(self):
        server.RHAPI.race.stop()
        server.RHAPI.race.clear()
        num_formats = len(server.RHAPI.db.raceformats)
        format_1 = server.RHAPI.db.raceformat_add(name="RaceFormat Test {}".format(num_formats + 1))
        format_2 = server.RHAPI.db.raceformat_add(name="RaceFormat Test {}".format(num_formats + 2))
        self.assertEqual(num_formats + 2, len(server.RHAPI.db.raceformats))
        self.assertNotEqual(format_1.id, format_2.id)
        server.RHAPI.race.raceformat = format_1.id
        self.assertEqual(server.RHAPI.db.raceformat_by_id(format_1.id).name, server.RHAPI.race.raceformat.name)
        server.RHAPI.race.raceformat = format_2.id
        self.assertEqual(server.RHAPI.db.raceformat_by_id(format_2.id).name, server.RHAPI.race.raceformat.name)
        server.RHAPI.race.raceformat = 1
        result = server.RHAPI.db.raceformat_delete(format_1.id)
        self.assertEqual(result, True)
        result = server.RHAPI.db.raceformat_delete(format_2.id)
        self.assertEqual(result, True)
        self.assertEqual(num_formats, len(server.RHAPI.db.raceformats))

    def test_sensors_api(self):
        self.assertGreaterEqual(len(server.RHAPI.sensors.sensors_dict), 0)
        self.assertEqual(server.RHAPI.sensors.sensor_names[0], 'TestSensor')
        self.assertGreaterEqual(len(server.RHAPI.sensors.sensor_objs), 0)
        sensor = server.RHAPI.sensors.sensor_obj(server.RHAPI.sensors.sensor_names[0])
        self.assertEqual(sensor.getName(), server.RHAPI.sensors.sensor_names[0])
        self.assertEqual(sensor.getAddress(), 123)
        readings = sensor.getReadings()
        count = readings['counter']['value']
        sensor.update()
        readings = sensor.getReadings()
        self.assertEqual(readings['counter']['value'], count+1)

    def test_set_frequency_fills_band_channel(self):
        self.client.emit('set_frequency', {'node': 0, 'frequency': 5800})
        freqs = json.loads(server.RaceContext.race.profile.frequencies)
        self.assertEqual((freqs['b'][0], freqs['c'][0], freqs['f'][0]), ('F', 4, 5800))

    def test_fill_frequency_bands(self):
        rhdata = server.RaceContext.rhdata
        profile = rhdata.get_profile(server.RaceContext.race.profile.id)
        # stored directly, as an older database holds it; alter_profile() would fill it in
        profile.frequencies = json.dumps({'b': [None, 'B', None, 0], 'c': [None, 8, None, 0],
                                          'f': [5658, 5866, 0, 5800]})
        rhdata.commit()
        self.assertTrue(rhdata.fill_frequency_bands())
        freqs = json.loads(rhdata.get_profile(profile.id).frequencies)
        self.assertEqual(freqs['b'][:4], ['R', 'B', None, 'F'])
        self.assertEqual(freqs['c'][:4], [1, 8, None, 4])
        self.assertFalse(rhdata.fill_frequency_bands())

    def test_frequency_utils_api(self):
        utils = server.RHAPI.utils
        self.assertEqual(utils.band_channel_frequencies['R1'], 5658)
        self.assertEqual(list(utils.band_channel_frequencies)[:2], ['R1', 'R2'])
        self.assertEqual(utils.band_channel_for_frequency(5880), ('R', 7))
        self.assertEqual(utils.band_channel_for_frequency(5555), (None, None))
        self.assertEqual(utils.frequency_for_band_channel('F', 4), 5800)
        self.assertEqual(utils.frequency_for_band_channel('U', 0), 5300)
        self.assertIsNone(utils.frequency_for_band_channel('R', 9))
        self.assertIsNone(utils.frequency_for_band_channel(None, None))

    def test_frequencyset_alter_fills_band_channel(self):
        db = server.RHAPI.db
        set_id = db.frequencysets[0].id
        db.frequencyset_alter(set_id, frequencies={'b': [None, None], 'c': [None, None], 'f': [5732, 5555]})
        freqs = json.loads(db.frequencyset_by_id(set_id).frequencies)
        self.assertEqual(freqs['b'][:2], ['R', None])
        self.assertEqual(freqs['c'][:2], [3, None])

    def test_page_frequency_table(self):
        # rendered without a request, as a handled request stops later tests registering blueprints
        with server.APP.test_request_context('/'):
            table = render_template_string('{{ freq_table | tojson }}')
        # in table order, which decides shared frequencies
        self.assertEqual([tuple(pair) for pair in json.loads(table)],
                         list(frequencies.BAND_CHANNEL_FREQUENCIES.items()))
        for layout in ('layout.html', 'layout-basic.html'):
            source = server.APP.jinja_env.loader.get_source(server.APP.jinja_env, layout)[0]
            self.assertIn('{{ freq_table | tojson }}.forEach(function (pair) { freq.frequencies[pair[0]] = pair[1]; });', source)

    def test_callout_tokens_registered(self):
        # every token 'doReplace' substitutes must be in 'ALL_TOKENS', or it would survive
        #  unfilled and be spoken as raw text
        import RHData
        src = inspect.getsource(RHData)
        used = set(re.findall(r"\.replace\('(%[A-Z_0-9]+%)'", src))
        # the shared helpers take the value token and derive its '_CALL' name at runtime
        for token in re.findall(r"replace\w+Tokens\((?:rhapi, )?text, '(%[A-Z_0-9]+%)'", src):
            used.add(token)
            used.add(token[:-1] + '_CALL%')
        self.assertTrue(used, 'found no callout tokens to check')
        missing = sorted(used - set(RHData.ALL_TOKENS))
        self.assertEqual(missing, [], 'callout tokens missing from ALL_TOKENS: ' + str(missing))
        stale = sorted(set(RHData.ALL_TOKENS) - used)
        self.assertEqual(stale, [], 'ALL_TOKENS entries no longer substituted: ' + str(stale))

    def test_callout_tokens_documented(self):
        # a token with no User Guide row is invisible to whoever writes the callouts
        import RHData
        doc_path = os.path.join(_SRC_DIR, '..', 'doc', 'User Guide.md')
        with open(doc_path, encoding='utf-8') as doc_file:
            doc_text = doc_file.read()
        undocumented = sorted(t for t in RHData.ALL_TOKENS if t not in doc_text)
        self.assertEqual(undocumented, [],
                         'callout tokens missing from the User Guide: ' + str(undocumented))

    def test_unfilled_callout_tokens_cleared(self):
        import RHData
        # no pilot is named, so the per-pilot tokens have no data
        text = RHData.doReplace(server.RHAPI, 'Laps %LAP_COUNT% place %POSITION_CALL% done', {}, False)
        self.assertEqual(text, 'Laps  place  done')

if __name__ == '__main__':
    unittest.main()

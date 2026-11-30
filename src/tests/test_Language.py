'''python -m unittest discover'''
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace

SERVER_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'server')
sys.path.append(SERVER_DIR)

import Language


class FakeConfig():
    def __init__(self, lang=''):
        self.lang = lang

    def get_item(self, section, key):
        return self.lang


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, 'w', encoding='utf8') as f:
        json.dump(obj, f, ensure_ascii=False)


class LanguageTest(unittest.TestCase):
    def setUp(self):
        self.program_dir = tempfile.mkdtemp()
        self.config = FakeConfig()

    def tearDown(self):
        shutil.rmtree(self.program_dir)

    def make_language(self):
        racecontext = SimpleNamespace(
            serverstate=SimpleNamespace(program_dir=self.program_dir),
            serverconfig=self.config)
        return Language.Language(racecontext)

    def test_loads_one_file_per_language(self):
        write_json(os.path.join(self.program_dir, 'translations', 'de.json'),
                   {'name': 'Deutsch', 'values': {'Save': 'Speichern'}})
        write_json(os.path.join(self.program_dir, 'translations', 'it.json'),
                   {'name': 'Italiano', 'values': {'Save': 'Salva'}})
        language = self.make_language()

        self.assertEqual(language.getLanguages(),
                         [{'id': 'de', 'name': 'Deutsch'}, {'id': 'it', 'name': 'Italiano'}])
        self.config.lang = 'de'
        self.assertEqual(language.__('Save'), 'Speichern')
        self.assertEqual(language.__('Unknown'), 'Unknown')
        self.config.lang = 'it'
        self.assertEqual(language.__('Save'), 'Salva')
        self.config.lang = ''
        self.assertEqual(language.__('Save'), 'Save')

    def test_invalid_file_is_skipped(self):
        write_json(os.path.join(self.program_dir, 'translations', 'de.json'),
                   {'name': 'Deutsch', 'values': {'Save': 'Speichern'}})
        with io.open(os.path.join(self.program_dir, 'translations', 'xx.json'), 'w') as f:
            f.write('{ not json')
        language = self.make_language()

        self.assertEqual(list(language.getAllLanguages()), ['de'])

    def test_missing_directory_uses_defaults(self):
        language = self.make_language()
        self.config.lang = 'de'
        self.assertEqual(language.getLanguages(), [])
        self.assertEqual(language.__('Save'), 'Save')

    def test_layers_override_in_order(self):
        data_dir = os.path.join(self.program_dir, 'data')
        plugin_dir = os.path.join(self.program_dir, 'plugin')
        write_json(os.path.join(self.program_dir, 'translations', 'de.json'),
                   {'name': 'Deutsch', 'values': {'Save': 'Sichern', 'Clear': 'Frei', 'Heat': 'Lauf'}})
        write_json(os.path.join(plugin_dir, 'translations', 'de.json'),
                   {'values': {'Save': 'Speichern', 'Clear': 'Löschen', 'Plugin Text': 'Plugin-Text'}})
        write_json(os.path.join(plugin_dir, 'translations', 'eo.json'),
                   {'values': {'Save': 'Konservi'}})
        write_json(os.path.join(data_dir, 'translations', 'de.json'),
                   {'name': 'Deutsch (lokal)', 'values': {'Clear': 'Leeren'}})
        racecontext = SimpleNamespace(
            serverstate=SimpleNamespace(program_dir=self.program_dir, data_dir=data_dir),
            serverconfig=self.config)
        language = Language.Language(racecontext)

        self.config.lang = 'de'
        self.assertEqual(language.__('Save'), 'Sichern')
        self.assertEqual(language.__('Clear'), 'Leeren')

        self.assertTrue(language.add_plugin_translations('my_plugin', plugin_dir))
        self.assertEqual(language.__('Save'), 'Speichern')       # plugin overrides core
        self.assertEqual(language.__('Clear'), 'Leeren')         # local overrides plugin
        self.assertEqual(language.__('Heat'), 'Lauf')            # untouched core value
        self.assertEqual(language.__('Plugin Text'), 'Plugin-Text')
        self.assertEqual(language.getLanguages(),
                         [{'id': 'de', 'name': 'Deutsch (lokal)'}, {'id': 'eo', 'name': 'eo'}])
        self.config.lang = 'eo'
        self.assertEqual(language.__('Save'), 'Konservi')

    def test_plugin_without_translations(self):
        language = self.make_language()
        self.assertFalse(language.add_plugin_translations('my_plugin', os.path.join(self.program_dir, 'none')))

    def test_shipped_translations_load(self):
        racecontext = SimpleNamespace(
            serverstate=SimpleNamespace(program_dir=SERVER_DIR),
            serverconfig=FakeConfig('de'))
        language = Language.Language(racecontext)
        self.assertIn('de', language.getAllLanguages())
        self.assertEqual(language.__('Save'), 'Speichern')


if __name__ == '__main__':
    unittest.main()

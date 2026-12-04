#
# Translation functions
#
# Translations are merged from several layers, each one overriding the previous:
#   1. core translations shipped with the server ('<program_dir>/translations')
#   2. translations provided by plugins ('<plugin_dir>/translations'), in plugin load order
#   3. local overrides ('<data_dir>/translations')
# Each layer holds one file per language, named by language id (e.g. 'de.json'), with the
# structure {"name": "Deutsch", "values": {"<english text>": "<translation>"}}. Files in the
# plugin and local layers may contain only some values, and may omit "name".
#
import logging
import json
import io
import os

logger = logging.getLogger(__name__)

TRANSLATIONS_DIR_NAME = 'translations'

class Language():
    Languages = {}

    def __init__(self, racecontext):
        self._racecontext = racecontext
        self._core_dir = os.path.join(racecontext.serverstate.program_dir, TRANSLATIONS_DIR_NAME)
        data_dir = getattr(racecontext.serverstate, 'data_dir', None)
        self._local_dir = os.path.join(data_dir, TRANSLATIONS_DIR_NAME) if data_dir else None

        self._InitResultStr = None
        self._InitResultLogLevel = logging.INFO

        self._Languages = {}
        self._core_layer = {}
        self._plugin_layers = []  # list of (plugin name, layer)
        self._local_layer = {}

        # Load core language files
        if os.path.isdir(self._core_dir):
            self._core_layer, errors = self._load_layer(self._core_dir)
            if errors:
                self._InitResultStr = 'Unable to load language file(s): {}'.format(', '.join(errors))
                self._InitResultLogLevel = logging.ERROR
            elif self._core_layer:
                self._InitResultStr = 'Language files imported: {}'.format(', '.join(self._core_layer))
                self._InitResultLogLevel = logging.DEBUG
            else:
                self._InitResultStr = 'No language files found, using defaults'
                self._InitResultLogLevel = logging.WARN
        else:
            self._InitResultStr = 'No translations directory found, using defaults'
            self._InitResultLogLevel = logging.WARN

        # Load local overrides
        if self._local_dir and os.path.isdir(self._local_dir):
            self._local_layer, errors = self._load_layer(self._local_dir)
            if self._local_layer:
                self._InitResultStr += '; local overrides: {}'.format(', '.join(self._local_layer))
            if errors:
                self._InitResultStr += '; unable to load local language file(s): {}'.format(', '.join(errors))
                self._InitResultLogLevel = max(self._InitResultLogLevel, logging.WARN)

        self._merge_layers()

    @staticmethod
    def _list_translation_files(dir_path):
        # (language id, path) for each '<id>.json' file in the directory, sorted by id
        files = []
        for entry in os.scandir(dir_path):
            if entry.is_file() and entry.name.lower().endswith('.json'):
                files.append((entry.name[:-len('.json')], entry.path))
        files.sort()
        return files

    @classmethod
    def _load_layer(cls, dir_path):
        # load all language files of a directory; returns ({lang id: {name?, values}}, [errors])
        layer = {}
        errors = []
        for lang_id, file_path in cls._list_translation_files(dir_path):
            try:
                with io.open(file_path, 'r', encoding="utf8") as f:
                    lang = json.load(f)
                if not isinstance(lang, dict) or not isinstance(lang.get('values'), dict):
                    raise ValueError("missing 'values' object")
                if 'name' in lang and not isinstance(lang['name'], str):
                    raise ValueError("'name' is not a string")
                layer[lang_id] = lang
            except (IOError, ValueError) as ex:
                errors.append("{} ({})".format(os.path.basename(file_path), ex))
        return layer, errors

    def _merge_layers(self):
        layers = [self._core_layer] + [layer for _name, layer in self._plugin_layers] + [self._local_layer]
        merged = {}
        for layer in layers:
            for lang_id, lang in layer.items():
                target = merged.setdefault(lang_id, {'name': None, 'values': {}})
                if lang.get('name'):
                    target['name'] = lang['name']
                target['values'].update(lang['values'])
        for lang_id, lang in merged.items():
            if not lang['name']:
                lang['name'] = lang_id
        self._Languages = dict(sorted(merged.items()))

    def add_plugin_translations(self, plugin_name, plugin_dir):
        # merge translations from '<plugin_dir>/translations', if present; returns True if any were added
        dir_path = os.path.join(plugin_dir, TRANSLATIONS_DIR_NAME)
        if not os.path.isdir(dir_path):
            return False
        layer, errors = self._load_layer(dir_path)
        if errors:
            logger.warning("Unable to load language file(s) of plugin '{}': {}".format(plugin_name, ', '.join(errors)))
        if not layer:
            return False
        self._plugin_layers.append((plugin_name, layer))
        self._merge_layers()
        logger.info("Loaded translations of plugin '{}': {}".format(plugin_name, ', '.join(layer)))
        return True

    # Writes a log message describing the result of the module initialization.
    def logInitResultMessage(self):
        if self._InitResultStr:
            logger.log(self._InitResultLogLevel, self._InitResultStr)

    def __(self, text, domain=''):
        # return translated string
        if not domain:
            lang = self._racecontext.serverconfig.get_item('UI', 'currentLanguage')

            if lang:
                if lang in self._Languages:
                    if text in self._Languages[lang]['values']:
                        return self._Languages[lang]['values'][text]
        return text

    def getLanguages(self):
        # get list of available languages
        langs = []
        for lang in self._Languages:
            l = {}
            l['id'] = lang
            l['name'] = self._Languages[lang]['name']
            langs.append(l)
        return langs

    def getAllLanguages(self):
        # return full language dictionary
        return self._Languages

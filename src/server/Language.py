#
# Translation functions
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
        self._translations_dir = os.path.join(racecontext.serverstate.program_dir, TRANSLATIONS_DIR_NAME)

        self._InitResultStr = None
        self._InitResultLogLevel = logging.INFO

        # Load language files (one file per language, named by language id, e.g. 'de.json')
        self._Languages = {}
        if os.path.isdir(self._translations_dir):
            errors = []
            for lang_id, file_path in self._list_translation_files(self._translations_dir):
                try:
                    with io.open(file_path, 'r', encoding="utf-8-sig") as f:  # accepts files with or without a byte-order mark
                        lang = json.load(f)
                    if not isinstance(lang, dict) or not isinstance(lang.get('values'), dict):
                        raise ValueError("missing 'values' object")
                    if not lang.get('name'):
                        lang['name'] = lang_id  # show language id if no name given
                    self._Languages[lang_id] = lang
                except (IOError, ValueError) as ex:
                    errors.append("{} ({})".format(os.path.basename(file_path), ex))

            if errors:
                self._InitResultStr = 'Unable to load language file(s): {}'.format(', '.join(errors))
                self._InitResultLogLevel = logging.ERROR
            elif self._Languages:
                self._InitResultStr = 'Language files imported: {}'.format(', '.join(self._Languages))
                self._InitResultLogLevel = logging.DEBUG
            else:
                self._InitResultStr = 'No language files found, using defaults'
                self._InitResultLogLevel = logging.WARN
        else:
            self._InitResultStr = 'No translations directory found, using defaults'
            self._InitResultLogLevel = logging.WARN

    @staticmethod
    def _list_translation_files(dir_path):
        # (language id, path) for each '<id>.json' file in the directory, sorted by id
        files = []
        for entry in os.scandir(dir_path):
            if entry.is_file() and entry.name.lower().endswith('.json'):
                files.append((entry.name[:-len('.json')], entry.path))
        files.sort()
        return files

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

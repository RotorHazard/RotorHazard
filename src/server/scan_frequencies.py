'''Frequencies scanned by the band scanner, their channel names, and the scan settings that the server and the pages'
   own scanning (with a local port) both use; running this module writes them to the script used by the pages, and
   increments the build number shown on the pages if any of their files have changed'''

import hashlib
import json
import os
import re
import sys

import frequencies

NODE_BANDS = 'FEABRL'  # bands scanned (with fill-in values) using a node, as by the ArduVidRx band scanner
LABEL_BANDS = 'RFEABL'  # bands used for channel names, in order of preference
NODE_EDGE_MHZ = 37  # scan (and the graph for a band) continues this far past the lowest and highest channels
C5_MIN_MHZ = 5345  # range an ESP32-C5 can tune to
C5_MAX_MHZ = 5945
C5_FILL_MIN_MHZ = 3  # minimum distance of a filled-in frequency from any other one
C5_FILL_CHANNEL_MHZ = 5  # minimum distance of a filled-in frequency from a channel
VIEW_BANDS = 'LR'  # bands that may be selected on the page (either or both)
SINGLE_FREQ_VIEW = 'freq'  # selected instead of a band to show a single frequency
SINGLE_FREQ_RANGES = {'node': (5000, 6001), 'esp32': (C5_MIN_MHZ, C5_MAX_MHZ)}  # (for a node: as on the Settings page)
FILL_PASS_INTERVAL = 3  # nodes (and seats) scan the values filled in between channels only on every third pass
# ESP32-C5 module running Widscan58 firmware, in its monitor mode
C5_ROTATION_HZ = 300  # limit for measurements per second sent by the module
C5_READINGS = 3  # measurements averaged for each result
C5_MAX_OFFSET_MHZ = 22  # farthest a channel can be from the receiver's tuning
C5_BLOCK_MHZ = 13  # three of these are within the 40 MHz that can be measured with one receiver tuning
C5_CHANNEL_NAMES = 'ABCDEFGH'  # names of the frequencies measured at a time
C5_FRAME_LEVELS = 6  # frame type with channel levels
# ESP32-C5 module running FPVGate firmware, in its scanner mode
GATE_READINGS = 20  # measurements used for each result (the median); about 1000 per second are sent by the module
GATE_GROUP_SIZE = 8  # frequencies measured at a time
# ESP32-C5 module scanning with all of its seats (in 'race' sample mode, or if it has no scanner mode that can be used);
#  after a seat is tuned its RSSI is 1 until its filter is filled again (about 95 ms with FPVGate, 255 ms with Widscan58)
C5_SEAT_WAIT_MS = 85  # time before checking for readings
C5_SEAT_MAX_WAIT_MS = 1000  # time after which a seat is taken to have no reading (usually 250 to 500 ms with Widscan58)
C5_SEAT_NO_RSSI = 1
PAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'bandscanner')
CONFIG_SCRIPT_PATH = os.path.join(PAGE_DIR, 'scan_config.js')
BUILD_SCRIPT_PATH = os.path.join(PAGE_DIR, 'build_info.js')


def channel_frequencies(bands):
    '''Returns {frequency: channel name} for the given bands; the first band with a channel on it gives the name'''
    channels = {}
    for band in bands:
        for name, freq in frequencies.BAND_CHANNEL_FREQUENCIES.items():
            if name[0] == band:
                channels.setdefault(freq, name)
    return channels

def node_scan_frequencies():
    '''Returns the frequencies to scan with a node: the channels, with values filled in where they are far apart'''
    freqs = sorted(channel_frequencies(NODE_BANDS))
    freqs = [freqs[0] - NODE_EDGE_MHZ] + freqs + [freqs[-1] + NODE_EDGE_MHZ]
    result = []
    for freq, next_freq in zip(freqs, freqs[1:]):
        gap = next_freq - freq
        parts = 4 if gap > 35 else (3 if gap > 22 else (2 if gap > 9 else 1))
        result.extend(freq + gap * part // parts for part in range(parts))
    return result + [freqs[-1]]

def c5_scan_frequencies():
    '''Returns the frequencies to scan with an ESP32-C5: those for a node, with more filled in to be spaced more evenly,
       but none of these near a channel'''
    channels = channel_frequencies(NODE_BANDS)
    freqs = node_scan_frequencies()
    added = []
    for freq, next_freq in zip(freqs, freqs[1:]):
        options = [value for value in range(freq + C5_FILL_MIN_MHZ, next_freq - C5_FILL_MIN_MHZ + 1) if \
                   all(abs(value - chan_freq) >= C5_FILL_CHANNEL_MHZ for chan_freq in channels)]
        if options:
            added.append(min(options, key=lambda value: abs(value * 2 - freq - next_freq)))
    return [freq for freq in sorted(freqs + added) if C5_MIN_MHZ <= freq <= C5_MAX_MHZ]

def band_range(band):
    '''Returns the (lowest, highest) frequency to show for the given band'''
    freqs = channel_frequencies(band)
    return min(freqs) - NODE_EDGE_MHZ, max(freqs) + NODE_EDGE_MHZ

def view_bands(freq):
    '''Returns the bands (that may be selected on the page) whose range includes the given frequency'''
    ranges = {band: band_range(band) for band in VIEW_BANDS}
    return ''.join(band for band, (low, high) in ranges.items() if low <= freq <= high)

def labeled_frequencies(freqs):
    '''Returns [[frequency, channel name or None, bands whose range includes it, name of a second channel with the
       same frequency (such as F8 for R7) or None], ...] for the page'''
    channels = channel_frequencies(LABEL_BANDS)
    last_channels = channel_frequencies(LABEL_BANDS[::-1])
    return [[freq, channels.get(freq), view_bands(freq), last_channels[freq] if channels.get(freq) != last_channels.get(freq) \
             else None] for freq in freqs]

def local_scan_frequencies():
    '''Returns the frequencies for the page to use when scanning by itself, with a node on a local port'''
    return {'node': labeled_frequencies(node_scan_frequencies()), 'esp32': labeled_frequencies(c5_scan_frequencies())}

def scan_settings():
    '''Returns the scan settings for the pages' own scanning, with the node timing of the RotorHazard interface'''
    import RHInterface
    def msecs(secs):
        value = round(secs * 1000, 3)
        return int(value) if value == int(value) else value
    return {'tune_ms': msecs(RHInterface.SCAN_TUNE_SECS), 'filter_samples': RHInterface.SCAN_FILTER_SAMPLES,
            'min_loop_ms': msecs(RHInterface.SCAN_MIN_LOOP_SECS), 'max_loop_ms': msecs(RHInterface.SCAN_MAX_LOOP_SECS),
            'fill_pass_interval': FILL_PASS_INTERVAL,
            'c5_rotation_hz': C5_ROTATION_HZ, 'c5_readings': C5_READINGS, 'c5_max_offset_mhz': C5_MAX_OFFSET_MHZ,
            'c5_block_mhz': C5_BLOCK_MHZ, 'c5_channel_names': C5_CHANNEL_NAMES, 'c5_frame_levels': C5_FRAME_LEVELS,
            'c5_seat_wait_ms': C5_SEAT_WAIT_MS, 'c5_seat_max_wait_ms': C5_SEAT_MAX_WAIT_MS, 'c5_seat_no_rssi': C5_SEAT_NO_RSSI,
            'gate_readings': GATE_READINGS, 'gate_group_size': GATE_GROUP_SIZE,
            'single_freq_ranges': SINGLE_FREQ_RANGES}

def config_script():
    '''Returns the script with the frequencies and settings for the pages' own scanning'''
    return "// Band scanner frequencies and settings; generated by running 'python scan_frequencies.py' in src/server\n" \
           "const SCAN_FREQS = " + json.dumps(local_scan_frequencies(), separators=(',', ':')) + ";\n" \
           "const SCAN_SETTINGS = " + json.dumps(scan_settings(), separators=(',', ':')) + ";\n" \
           "const SCAN_CHANNELS = " + json.dumps(list(frequencies.BAND_CHANNEL_FREQUENCIES.items()), separators=(',', ':')) + ";\n"

def page_files():
    '''Returns the names of all files in the directory of the pages, relative to it'''
    return sorted(os.path.relpath(os.path.join(path, name), PAGE_DIR).replace(os.sep, '/')
                  for path, _, names in os.walk(PAGE_DIR) for name in names)

def page_files_hash():
    '''Returns a hash of the files of the pages (other than the one with the build number), ignoring the type of line endings'''
    result = hashlib.sha256()
    for name in page_files():
        path = os.path.join(PAGE_DIR, name)
        if path != os.path.normpath(BUILD_SCRIPT_PATH):
            with open(path, 'rb') as page_file:
                data = page_file.read().replace(b'\r\n', b'\n')
            result.update('{}:{}:'.format(name, len(data)).encode() + data)
    return result.hexdigest()[:16]

def read_build():
    '''Returns (build number, hash of the files it is for)'''
    with open(BUILD_SCRIPT_PATH) as script_file:
        script = script_file.read()
    return int(re.search(r'BAND_SCAN_BUILD = (\d+);', script).group(1)), re.search(r'files: (\w*)', script).group(1)

def update_build():
    '''Increments the build number if the files have changed; returns the build number'''
    build, files_hash = read_build()
    if files_hash != page_files_hash():
        build += 1
        with open(BUILD_SCRIPT_PATH, 'w', newline='\r\n') as script_file:
            script_file.write("// Band scanner build number; incremented by running 'python scan_frequencies.py' in src/server after changes\n"
                              "const BAND_SCAN_BUILD = {};  // files: {}\n".format(build, page_files_hash()))
    return build


if __name__ == '__main__':
    sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'interface'))
    with open(CONFIG_SCRIPT_PATH, 'w', newline='\r\n') as script_file:
        script_file.write(config_script())
    print("Wrote " + CONFIG_SCRIPT_PATH)
    print("Build number is {}".format(update_build()))

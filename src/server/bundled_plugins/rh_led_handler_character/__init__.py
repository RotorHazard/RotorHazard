'''LED visual effects'''

# To use this LED-panel plugin see:
#   https://github.com/RotorHazard/RotorHazard/blob/main/doc/Software%20Setup.md#led-panel-support

import logging
from dataclasses import asdict
from eventmanager import Evt
from led_event_manager import LEDEffect, LEDEvent, Color, ColorVal, effect_delay
from RHRace import RaceStatus, Crossing

import gevent
from time import monotonic

logger = logging.getLogger(__name__)

try:
    from PIL import Image, ImageFont, ImageDraw
except ModuleNotFoundError as ex:
    logger.debug(str(ex) + " ('pillow' module needed to use '" + __name__ + "')")
    raise ModuleNotFoundError("'pillow' module not found") from ex

def dataHandler(args):
    if 'data' in args:
        if 'lap' in args and isinstance(args['lap'], Crossing):
            args['lap'] = asdict(args['lap'])

        if args['data'] == 'staging':
            args['time'] = 0
            if not args['hide_stage_timer']:
                start_time = args['pi_starts_at_s']

                while monotonic() < start_time:
                    diff = start_time - monotonic()
                    diff_to_s = diff % 1
                    if diff:
                        effect_delay(diff_to_s * 1000.0, args)
                        args['text'] = int(diff)
                        printCharacter(args)
                    else:
                        break

            else:
                args['text'] = 'X'
                printCharacter(args)

        # standard methods
        elif args['data'] == 'lap_number':
            if args['lap']['lap_number'] > 0:
                args['text'] = args['lap']['lap_number']
            else:
                return False

        elif args['data'] == 'lap_time':
            args['text'] = '{0:.1f}'.format(args['lap']['lap_time'] / 1000)

        elif args['data'] == 'position':
            if 'results' in args and args['results']:
                result = args['results']
            elif 'RACE' in args and hasattr(args['RACE'], 'results'):
                result = args['RACE'].results
            else:
                return False

            if 'meta' in result and 'primary_leaderboard' in result['meta']: 
                leaderboard = result[result['meta']['primary_leaderboard']]
                if not len(leaderboard):
                    return False
            else:
                return False

            for line in leaderboard:
                if args['node_index'] == line['node']:
                    args['text'] = line['position']
                    break

        elif args['data'] == 'heat_id':
            args['text'] = args['heat_id']

        elif args['data'] == 'message':
            args['text'] = args['message']

        printCharacter(args)
    else:
        return False

def printCharacter(args):
    if 'strip' in args:
        strip = args['strip']
    else:
        return False

    if 'text' in args:
        text = str(args['text'])
    else:
        return False

    if 'color' in args and args['color']:
        color = convertColor(args['color'])
    else:
        color = convertColor(ColorVal.WHITE)

    panel = getPanelImg(strip, args['RHAPI'].config)

    use_small_flag = True
    if panel['height'] >= 16:
        font = ImageFont.truetype(args['RHAPI'].server.program_dir + '/static/fonts/RotorHazardPanel16.ttf', 16)
        _, _, w, h = font.getbbox(text)
        if w <= panel['width'] - 1:
            use_small_flag = False
            h = 16

    if use_small_flag:
        font = ImageFont.truetype(args['RHAPI'].server.program_dir + '/static/fonts/RotorHazardPanel8.ttf', 8)
        _, _, w, h = font.getbbox(text)
        h = 8

    panel['draw'].text((int((panel['width']-w)/2), int((panel['height']-h)/2)), text, font=font, fill=(color))

    img = panel['im'].rotate(90 * args['RHAPI'].config.get('LED', 'PANEL_ROTATE', as_int=True), expand=True)

    setPixels(strip, img, panel['width'], args['RHAPI'].config)
    strip.show()

def scrollText(args):
    if 'strip' in args:
        strip = args['strip']
    else:
        return False

    if args['data'] == 'message':
        text = str(args['message'])
    elif args['data'] == 'lap_time':
        if 'lap' in args and isinstance(args['lap'], Crossing):
            args['lap'] = asdict(args['lap'])

        text = str(args['lap']['lap_time_formatted'])
    else:
        return False

    if 'color' in args and args['color']:
        color = convertColor(args['color'])
    else:
        color = convertColor(ColorVal.WHITE)

    panel = getPanelImg(strip, args['RHAPI'].config)

    if panel['height'] >= 16:
        font = ImageFont.truetype(args['RHAPI'].server.program_dir + '/static/fonts/RotorHazardPanel16.ttf', 16)
        _, _, w, h = font.getbbox(text)
        h = 16
    else:
        font = ImageFont.truetype(args['RHAPI'].server.program_dir + '/static/fonts/RotorHazardPanel8.ttf', 8)
        _, _, w, h = font.getbbox(text)
        h = 8

    draw_y = int((panel['height']-h)/2)

    for i in range(-panel['width'], w + panel['width']):
        panel['draw'].rectangle((0, 0, panel['width'], panel['height']), fill=(0, 0, 0))
        panel['draw'].text((-i, draw_y), text, font=font, fill=(color))
        img = panel['im'].rotate(90 * args['RHAPI'].config.get('LED', 'PANEL_ROTATE', as_int=True), expand=True)
        setPixels(strip, img, panel['width'], args['RHAPI'].config)
        strip.show()
        effect_delay(10, args)

def multiLapGrid(args):
    if 'strip' in args:
        strip = args['strip']
    else:
        return False

    if 'RHAPI' in args:
        result = args['RHAPI'].race.results
    else:
        return False

    if result and 'meta' in result and 'primary_leaderboard' in result['meta']: 
        leaderboard = result[result['meta']['primary_leaderboard']]
        if not len(leaderboard):
            return False
    else:
        return False

    panel = getPanelImg(strip, args['RHAPI'].config)
    if panel['height'] < 16:
        return False

    half_height = panel['height']/2
    half_width = panel['width']/2

    if panel['height'] >= 32:
        font = ImageFont.truetype(args['RHAPI'].server.program_dir + '/static/fonts/RotorHazardPanel16.ttf', 16)
        font_h = 16
    else:
        font = ImageFont.truetype(args['RHAPI'].server.program_dir + '/static/fonts/RotorHazardPanel8.ttf', 8)
        font_h = 8

    active_nodes = []
    for line in leaderboard:
        active_nodes.append(line['node'])

    active_nodes.sort()

    for line in leaderboard:
        if active_nodes.index(line['node']) < 4:
            if line['laps']:
                if line['laps'] <= 19:
                    text = str(line['laps'])
                else:
                    text = '+'
            else:
                if args['RHAPI'].race.status == RaceStatus.DONE:
                    text = str(line['laps'])
                else:
                    # first callsign character
                    text = line['callsign'][0]

            _, _, w, h = font.getbbox(text)
            h = font_h
            color = convertColor(args['manager'].getDisplayColor(line['node'], from_result=True))

            # draw positions
            if active_nodes.index(line['node']) == 0:
                pos_x = int((half_width - w)/2)
                pos_y = int(((half_height) - h)/2)
            elif active_nodes.index(line['node']) == 1:
                pos_x = int(((half_width - w)/2) + half_width)
                pos_y = int(((half_height) - h)/2)
            elif active_nodes.index(line['node']) == 2:
                pos_x = int((half_width - w)/2)
                pos_y = int((((half_height) - h)/2) + half_height)
            elif active_nodes.index(line['node']) == 3:
                pos_x = int(((half_width - w)/2) + half_width)
                pos_y = int((((half_height) - h)/2) + half_height)

            panel['draw'].text((pos_x + 1, pos_y), text, font=font, fill=color)

    img = panel['im'].rotate(90 * args['RHAPI'].config.get('LED', 'PANEL_ROTATE', as_int=True), expand=True)
    setPixels(strip, img, panel['width'], args['RHAPI'].config)
    strip.show()

def getPanelImg(strip, config):
    panel_w = config.get('LED', 'LED_COUNT', as_int=True) // config.get('LED', 'LED_ROWS', as_int=True)
    panel_h = config.get('LED', 'LED_ROWS', as_int=True)

    if config.get('LED', 'PANEL_ROTATE', as_int=True) % 2:
        width = panel_h
        height = panel_w
    else:
        width = panel_w
        height = panel_h

    im = Image.new('RGB', [width, height])
    return {
        'width': width,
        'height': height,
        'im': im,
        'draw': ImageDraw.Draw(im)
    }

def setPixels(strip, img, panel_w, config):
    pos = 0
    for row in range(0, img.height):
        for col in range(0, img.width):
            if pos >= strip.numPixels():
                return

            c = col
            if config.get('LED', 'INVERTED_PANEL_ROWS', as_int=True):
                if row % 2 == 0:
                    c = (panel_w - 1) - col

            px = img.getpixel((c, row))
            strip.setPixelColor(pos, Color(px[0], px[1], px[2]))
            pos += 1

def clearPixels(strip):
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, ColorVal.NONE)

def convertColor(color):
    return color >> 16, (color >> 8) % 256, color % 256

def discover(rhapi):
    effects = [
    LEDEffect(
        "Text: Lap Count",
        dataHandler, {
            'manual': False,
            'include': [Evt.RACE_LAP_RECORDED],
            'exclude': [Evt.ALL],
            'recommended': [Evt.RACE_LAP_RECORDED]
        }, {
        'data': 'lap_number',
        'time': 4
        },
        name='textLapNumber',
    ),
    LEDEffect(
        "Text: Lap Time",
        dataHandler, {
            'manual': False,
            'include': [Evt.RACE_LAP_RECORDED],
            'exclude': [Evt.ALL],
            'recommended': [Evt.RACE_LAP_RECORDED]
        }, {
        'data': 'lap_time',
        'time': 4
        },
        name='textLapTime',
    ),
    LEDEffect(
        "Text: Position",
        dataHandler, {
            'manual': False,
            'include': [Evt.RACE_LAP_RECORDED],
            'exclude': [Evt.ALL],
            'recommended': [Evt.RACE_LAP_RECORDED]
        }, {
        'data': 'position',
        'time': 4
        },
        name='textPosition',
    ),
    LEDEffect(
        "Text Scroll: Lap Time",
        scrollText, {
            'manual': False,
            'include': [Evt.RACE_LAP_RECORDED],
            'exclude': [Evt.ALL],
            'recommended': [Evt.RACE_LAP_RECORDED]
        }, {
        'data': 'lap_time',
        'time': 2
        },
        name='scrollLapTime',
    ),
    LEDEffect(
        "Text Scroll: Message",
        scrollText, {
            'manual': False,
            'include': [Evt.MESSAGE_INTERRUPT, Evt.MESSAGE_STANDARD, Evt.STARTUP, Evt.CLUSTER_JOIN],
            'exclude': [Evt.ALL],
            'recommended': [Evt.MESSAGE_INTERRUPT, Evt.MESSAGE_STANDARD, Evt.STARTUP, Evt.CLUSTER_JOIN]
        }, {
        'data': 'message',
        'time': 0
        },
        name='textMessage',
    ),
    LEDEffect(
        "Text Scroll: Race Winner",
        scrollText, {
            'manual': False,
            'include': [Evt.RACE_WIN],
            'exclude': [Evt.ALL],
            'recommended': [Evt.RACE_WIN]
        }, {
        'data': 'message',
        'time': 2
        },
        name='textRaceWin',
    ),
    LEDEffect(
        "Text: Countdown",
        dataHandler, {
            'manual': False,
            'include': [Evt.RACE_STAGE],
            'exclude': [Evt.ALL],
            'recommended': [Evt.RACE_STAGE]
        }, {
        'data': 'staging',
        'time': 5
        },
        name='textStaging',
    ),
    ]

    if (rhapi.config.get('LED', 'LED_ROWS', as_int=True) >= 16):
        effects.append(
            LEDEffect(
                "Text: 4-Seat Lap Count",
                multiLapGrid, {
                    'include': [LEDEvent.IDLE_DONE, LEDEvent.IDLE_RACING],
                    'recommended': [
                        Evt.RACE_STAGE,
                        Evt.RACE_LAP_RECORDED,
                        Evt.RACE_FINISH,
                        Evt.RACE_WIN,
                        Evt.RACE_STOP]
                }, {
                'time': 4
                },
                name='textLapGrid',
            )
        )

    return effects

def register_handlers(args):
    for led_effect in discover(args['RHAPI']):
        args['register_fn'](led_effect)

def initialize(rhapi):
    rhapi.events.on(Evt.LED_INITIALIZE, register_handlers, {'RHAPI': rhapi})


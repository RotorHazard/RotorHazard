var sound_buzzer = $('#sound_buzzer')[0];
var sound_beep = $('#sound_beep')[0];
var sound_stage = $('#sound_stage')[0];

// bitmask values for 'phonetic_split_call' function
const SPLMSK_PILOT_NAME = 0x01;
const SPLMSK_SPLIT_ID = 0x02;
const SPLMSK_SPLIT_TIME = 0x04;

// minimum value in logarithmic volume range and limit value for "zero" volume
const MIN_LOG_VOLUME = 0.01;
const MIN_LOG_VOL_LIM = MIN_LOG_VOLUME + MIN_LOG_VOLUME/1000.0;
const MAX_LOG_VOLUME = 1.0;

const LEADER_FLAG_CHAR = 'L';
const WINNER_FLAG_CHAR = 'W';

// Display sync warning above (ms)
const SYNC_WARNING_THRESHOLD_1 = 2;
const SYNC_WARNING_THRESHOLD_3 = 10;
const SYNC_WARNING_THRESHOLD_10 = 60;

const RACING_MODE_INDV = 0;   // INDIVIDUAL
const RACING_MODE_TEAM = 1;   // TEAM_ENABLED
const RACING_MODE_COOP = 2;   // COOP_ENABLED

var speakObjsQueue = [];
var checkSpeakQueueFlag = true;
var checkSpeakQueueCntr = 0;
var speakQueuePausedFlag = false;
var speakQueuePauseTimer = null;
// cleared by layout-basic.html so stream-overlay pages stay silent
var speakServerTextFlag = true;
// cleared by pages that must not sound the staging and race tones
var playRaceTonesFlag = true;
// true until the first 'race_status' after load, to resume a race already running
var raceTimerResumeCheck = true;
// false while another tab on this machine plays the audio (see claimAudio)
var audioOwnerFlag = true;
var audioOwnerConfirmed = false;
var audioOwnerReplyTimer = null;
const AUDIO_OWNER_REPLY_TIMEOUT_MS = 5000;
var reloading = false;

/* global functions */
function supportsLocalStorage() {
	try {
		return 'localStorage' in window && window['localStorage'] !== null;
	} catch(e){
		return false;
	}
}

// Returns the named URL-query parameter, or 'false' if not found
//  From: https://stackoverflow.com/questions/19491336/how-to-get-url-parameter-using-jquery-or-plain-javascript
function getUrlParameter(sParam) {
	var sPageURL = window.location.search.substring(1);
	var sURLVariables = sPageURL.split('&');
	var sParameterName, i;
	for (i = 0; i < sURLVariables.length; i++) {
		sParameterName = sURLVariables[i].split('=');
		if (sParameterName[0] === sParam) {
			return sParameterName[1] === undefined ? true : decodeURIComponent(sParameterName[1]);
		}
	}
	return false;
}

function median(arr){
	values = arr.concat()
	values.sort(function(a,b){
		return a-b;
	});
	if(values.length ===0) return 0;
	var half = Math.floor(values.length / 2);
	if (values.length % 2) return values[half];
	return (values[half - 1] + values[half]) / 2.0;
}

// Pad to 2 or 3 digits, default is 2
function pad(n, z=2) {
	return ('000000' + n).slice(-z);
}

function formatTimeMillis(s, timeformat='{m}:{s}.{d}') {
	s = Math.round(s);
	var ms = s % 1000;
	s = (s - ms) / 1000;
	var secs = s % 60;
	var mins = (s - secs) / 60;

	if (!formatted_time) {
		timeformat = '{m}:{s}.{d}';
	}
	var formatted_time = timeformat.replace('{d}', pad(ms, 3));
	formatted_time = formatted_time.replace('{s}', pad(secs));
	formatted_time = formatted_time.replace('{m}', mins)

	return formatted_time;
}

function colorvalToHex(color) {
	return '#' + pad(color.toString(16), 6);
}

function convertColor(color) {
	if(color.substring(0,1) == '#') {
		color = color.substring(1);
	}
	var rgbColor = {};
	rgbColor.r = parseInt(color.substring(0,2),16);
	rgbColor.g = parseInt(color.substring(2,4),16);
	rgbColor.b = parseInt(color.substring(4),16);
	return rgbColor;
}

function contrastColor(hexcolor) {
	hex = hexcolor.replace(/[^0-9A-F]/gi, '');
	var bigint = parseInt(hex, 16);
	var r = (bigint >> 16) & 255;
	var g = (bigint >> 8) & 255;
	var b = bigint & 255;

	var brightness = ((r * 299) + (g * 587) + (b * 114)) / 255000;

	// values range from 0 to 1
	// anything greater than 0.5 should be bright enough for dark text
	if (brightness >= 0.5) {
		return "#000000"
	} else {
		return "#ffffff"
	}
}

function rgbtoHex(rgb) {
	rgb = rgb.match(/^rgb\((\d+),\s*(\d+),\s*(\d+)\)$/);
	function hex(x) {
		return ("0" + parseInt(x).toString(16)).slice(-2);
	}
	return "#" + hex(rgb[1]) + hex(rgb[2]) + hex(rgb[3]);
}

function hslToHex(h, s, l) {
	h = parseInt(h.replace(/[^0-9\.]/gi, '')) / 360;
	s = parseInt(s.replace(/[^0-9\.]/gi, '')) / 100;
	l = parseInt(l.replace(/[^0-9\.]/gi, '')) / 100;

	let r, g, b;
	if (s === 0) {
		r = g = b = l; // achromatic
	} else {
		const hue2rgb = (p, q, t) => {
			if (t < 0) t += 1;
			if (t > 1) t -= 1;
			if (t < 1 / 6) return p + (q - p) * 6 * t;
			if (t < 1 / 2) return q;
			if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
			return p;
		};
		const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
		const p = 2 * l - q;
		r = hue2rgb(p, q, h + 1 / 3);
		g = hue2rgb(p, q, h);
		b = hue2rgb(p, q, h - 1 / 3);
	}
	const toHex = x => {
		const hex = Math.round(x * 255).toString(16);
		return hex.length === 1 ? '0' + hex : hex;
	};
	return `#${toHex(r)}${toHex(g)}${toHex(b)}`;
}

function hexToHsl(hex) {
	regex = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i
	var result = regex.exec(hex);
	if (result) {
		r = parseInt(result[1], 16);
		g = parseInt(result[2], 16);
		b = parseInt(result[3], 16);
		r /= 255, g /= 255, b /= 255;
		var max = Math.max(r, g, b), min = Math.min(r, g, b);
		var h, s, l = (max + min) / 2;
		if(max == min){
			h = s = 0; // achromatic
		}else{
			var d = max - min;
			s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
			switch(max){
				case r: h = (g - b) / d + (g < b ? 6 : 0); break;
				case g: h = (b - r) / d + 2; break;
				case b: h = (r - g) / d + 4; break;
			}
			h /= 6;
		}
	} else {
		h = 0;
		s = 0;
		l = 0.5;
	}
	var HSL = new Object();
	HSL['h']=h * 360;
	HSL['s']=s * 100;
	HSL['l']=l * 100;
	return HSL;
}

function LogSlider(options) {
   options = options || {};
   this.minpos = options.minpos || 0;
   this.maxpos = options.maxpos || 100;
   this.minlval = Math.log(options.minval || 1);
   this.maxlval = Math.log(options.maxval || 100000);

   this.scale = (this.maxlval - this.minlval) / (this.maxpos - this.minpos);
}
LogSlider.prototype = {
   // Calculate value from a slider position
   value: function(position) {
	  return Math.exp((position - this.minpos) * this.scale + this.minlval);
   },
   // Calculate slider position from a value
   position: function(value) {
	  return this.minpos + (Math.log(value) - this.minlval) / this.scale;
   }
};

if ( !window.performance || !window.performance.now ) {
	Date.now || ( Date.now = function () {
		return new this().getTime();
	});

	( window.performance ||
		( window.performance = {} ) ).now = function () {
			return Date.now() - offset;
		};

	var offset = ( window.performance.timing ||
		( window.performance.timing = {} ) ).navigatorStart ||
			( window.performance.timing.navigatorStart = Date.now() );
}

var keyCodeMap = {
		48:"0", 49:"1", 50:"2", 51:"3", 52:"4", 53:"5", 54:"6", 55:"7", 56:"8", 57:"9", 59:";",
		65:"a", 66:"b", 67:"c", 68:"d", 69:"e", 70:"f", 71:"g", 72:"h", 73:"i", 74:"j", 75:"k", 76:"l",
		77:"m", 78:"n", 79:"o", 80:"p", 81:"q", 82:"r", 83:"s", 84:"t", 85:"u", 86:"v", 87:"w", 88:"x", 89:"y", 90:"z",
		96:"0", 97:"1", 98:"2", 99:"3", 100:"4", 101:"5", 102:"6", 103:"7", 104:"8", 105:"9"
}

$.fn.setup_navigation = function(settings) {

	settings = jQuery.extend({
		menuHoverClass: 'show-menu',
	}, settings);

	// Add ARIA role to menubar and menu items
	$(this).attr('role', 'menubar').find('li').attr('role', 'menuitem');

	var top_level_links = $(this).find('> li > a');

	// Added by Terrill: (removed temporarily: doesn't fix the JAWS problem after all)
	// Add tabindex="0" to all top-level links
	// Without at least one of these, JAWS doesn't read widget as a menu, despite all the other ARIA
	//$(top_level_links).attr('tabindex','0');

	// Set tabIndex to -1 so that top_level_links can't receive focus until menu is open
	$(top_level_links).next('ul')
		.attr('data-test','true')
		.attr({ 'aria-hidden': 'true', 'role': 'menu' })
		.find('a')
		.attr('tabIndex',-1);

	// Adding aria-haspopup for appropriate items
	$(top_level_links).each(function(){
		if($(this).next('ul').length > 0)
			$(this).parent('li').attr('aria-haspopup', 'true');
	});

	$(top_level_links).hover(function(){
		$(this).closest('ul')
			.attr('aria-hidden', 'false')
			.find('.'+settings.menuHoverClass)
			.attr('aria-hidden', 'true')
			.removeClass(settings.menuHoverClass)
			.find('a')
			.attr('tabIndex',-1);
		$(this).next('ul')
			.attr('aria-hidden', 'false')
			.addClass(settings.menuHoverClass)
			.find('a').attr('tabIndex',0);
	});

	$(top_level_links).focus(function(){
		$(this).closest('ul')
			// Removed by Terrill
			// The following was adding aria-hidden="false" to root ul since menu is never hidden
			// and seemed to be causing flakiness in JAWS (needs more testing)
			// .attr('aria-hidden', 'false')
			.find('.'+settings.menuHoverClass)
			.attr('aria-hidden', 'true')
			.removeClass(settings.menuHoverClass)
			.find('a')
			.attr('tabIndex',-1);

	$(this).next('ul')
			.attr('aria-hidden', 'false')
			.addClass(settings.menuHoverClass)
			.find('a').attr('tabIndex',0);
	});

	// Bind arrow keys for navigation
	$(top_level_links).keydown(function(e){
		if(e.keyCode == 37) {
			e.preventDefault();
			// This is the first item
			if($(this).parent('li').prev('li').length == 0) {
				$(this).parents('ul').find('> li').last().find('a').first().focus();
			} else {
				$(this).parent('li').prev('li').find('a').first().focus();
			}
		} else if(e.keyCode == 38) {
			e.preventDefault();
			if($(this).parent('li').find('ul').length > 0) {
				$(this).parent('li').find('ul')
					.attr('aria-hidden', 'false')
					.addClass(settings.menuHoverClass)
					.find('a').attr('tabIndex',0)
					.last().focus();
			}
		} else if(e.keyCode == 39) {
			e.preventDefault();
			// This is the last item
			if($(this).parent('li').next('li').length == 0) {
				$(this).parents('ul').find('> li').first().find('a').first().focus();
			} else {
				$(this).parent('li').next('li').find('a').first().focus();
			}
		} else if(e.keyCode == 40) {
			e.preventDefault();
			if($(this).parent('li').find('ul').length > 0) {
				$(this).parent('li').find('ul')
					.attr('aria-hidden', 'false')
					.addClass(settings.menuHoverClass)
					.find('a').attr('tabIndex',0)
					.first().focus();
			}
		} else if(e.keyCode == 13 || e.keyCode == 32) {
			// If submenu is hidden, open it
			var sub_items = $(this).parent('li').find('ul[aria-hidden=true]');
			if (sub_items.length) {
				e.preventDefault();
				$(this).parent('li').find('ul[aria-hidden=true]')
					.attr('aria-hidden', 'false')
					.addClass(settings.menuHoverClass)
					.find('a').attr('tabIndex',0)
					.first().focus();
			}
		} else if(e.keyCode == 27) {
			e.preventDefault();
			$('.'+settings.menuHoverClass)
				.attr('aria-hidden', 'true')
				.removeClass(settings.menuHoverClass)
				.find('a')
				.attr('tabIndex',-1);
		} else {
			$(this).parent('li').find('ul[aria-hidden=false] a').each(function(){
				if($(this).text().substring(0,1).toLowerCase() == keyCodeMap[e.keyCode]) {
					$(this).focus();
					return false;
				}
			});
		}
	});


	var links = $(top_level_links).parent('li').find('ul').find('a');
	$(links).keydown(function(e){
		if(e.keyCode == 38) {
			e.preventDefault();
			// This is the first item
			if($(this).parent('li').prev('li').length == 0) {
				$(this).parents('ul').parents('li').find('a').first().focus();
			} else {
				$(this).parent('li').prev('li').find('a').first().focus();
			}
		} else if(e.keyCode == 40) {
			e.preventDefault();
			if($(this).parent('li').next('li').length == 0) {
				$(this).parents('ul').parents('li').find('a').first().focus();
			} else {
				$(this).parent('li').next('li').find('a').first().focus();
			}
		} else if(e.keyCode == 27 || e.keyCode == 37) {
			e.preventDefault();
			$(this)
				.parents('ul').first()
					.prev('a').focus()
					.parents('ul').first().find('.'+settings.menuHoverClass)
					.attr('aria-hidden', 'true')
					.removeClass(settings.menuHoverClass)
					.find('a')
					.attr('tabIndex',-1);
		} else if(e.keyCode == 32) {
			e.preventDefault();
			window.location = $(this).attr('href');
		} else {
			var found = false;
			$(this).parent('li').nextAll('li').find('a').each(function(){
				if($(this).text().substring(0,1).toLowerCase() == keyCodeMap[e.keyCode]) {
					$(this).focus();
					found = true;
					return false;
				}
			});

			if(!found) {
				$(this).parent('li').prevAll('li').find('a').each(function(){
					if($(this).text().substring(0,1).toLowerCase() == keyCodeMap[e.keyCode]) {
						$(this).focus();
						return false;
					}
				});
			}
		}
	});


	// Hide menu if click or focus occurs outside of navigation
	$(this).find('a').last().keydown(function(e){
		if(e.keyCode == 9) {
			// If the user tabs out of the navigation hide all menus
			$('.'+settings.menuHoverClass)
				.attr('aria-hidden', 'true')
				.removeClass(settings.menuHoverClass)
				.find('a')
					.attr('tabIndex',-1);
		}
	});

	$(document).click(function(){ $('.'+settings.menuHoverClass).attr('aria-hidden', 'true').removeClass(settings.menuHoverClass).find('a').attr('tabIndex',-1); });

	$(this).click(function(e){
		e.stopPropagation();
	});
}


var globalAudioCtx = new (window.AudioContext || window.webkitAudioContext || window.audioContext);

var node_tone = [
	440,
	466.2,
	493.9,
	523.3,
	554.4,
	587.3,
	622.3,
	659.3
];

// context unlocking
function webAudioUnlock (context) {
	return new Promise(function (resolve, reject) {
		if (context.state === 'suspended') {
			var unlock = function() {
				context.resume().then(function() {
					$(document).off('touchstart', unlock);
					$(document).off('touchend', unlock);
					$(document).off('mouseup', unlock);

					resolve(true);
				},
				function (reason) {
					reject(reason);
				});
			};

			$(document).on('touchstart', unlock);
			$(document).on('touchend', unlock);
			$(document).on('mouseup', unlock);
		} else {
			resolve(false);
		}
	});
}

webAudioUnlock(globalAudioCtx);

// test for Firefox (has broken RamptoValue audio function)
var isFirefox = navigator.userAgent.toLowerCase().indexOf('firefox') > -1;

// starts the race clock from the server's staging/start times, so the tones follow the
//  race rather than whichever page happens to be showing it
function race_timer_kickoff(msg) {
	rotorhazard.timer.stopAll();

	var staging_start_pi = (msg.pi_staging_at_s * 1000); // convert seconds (pi) to millis (JS)
	var race_start_pi = (msg.pi_starts_at_s * 1000); // convert seconds (pi) to millis (JS)

	rotorhazard.timer.race.hidden_staging = Boolean(msg.hide_stage_timer);
	rotorhazard.timer.race.count_up = Boolean(msg.unlimited_time);
	rotorhazard.timer.race.duration_tenths = msg.race_time_sec * 10;

	rotorhazard.timer.race.staging_tones = msg.staging_tones;

	rotorhazard.timer.race.start(race_start_pi, staging_start_pi);

	rotorhazard.winner_declared_flag = false;
}

//Generate tone. All arguments are optional:
//duration of the tone in milliseconds. Default is 500
//frequency of the tone in hertz. default is 440
//type of tone. Possible values are sine, square, sawtooth, triangle, and custom. Default is sine.
//callback to use on end of tone
/* https://stackoverflow.com/questions/879152/how-do-i-make-javascript-beep/29641185#29641185 */
function play_beep(duration, frequency, volume, type, fadetime, callback) {
	if (!audioAllowed()) {
		return;
	}
	if (volume && volume > MIN_LOG_VOL_LIM) {
		var oscillator = globalAudioCtx.createOscillator();
		var gainNode = globalAudioCtx.createGain();
	
		oscillator.connect(gainNode);
		gainNode.connect(globalAudioCtx.destination);
	
		if (!duration)
			duration = 500;
	
		gainNode.gain.value = volume;
	
		if (frequency)
			oscillator.frequency.value = frequency;
		if (type)
			oscillator.type = type;
		if (!fadetime)
			fadetime = 1;
		if (callback)
			oscillator.onended = callback;
	
		if(isFirefox)
			fadetime = 0;
	
		oscillator.start();
		setTimeout(function(gNode, fade){
			gNode.gain.exponentialRampToValueAtTime(0.00001, globalAudioCtx.currentTime + fade);
		}, duration, gainNode, fadetime);

		/*
		setTimeout(function(){
			oscillator.stop();
		}, duration + (fadetime * 1000));*/
	}
};

function play_mp3_beep(audio_obj, volume) {
	if (!audioAllowed()) {
		return;
	}
	if (volume && volume > MIN_LOG_VOL_LIM) {
		audio_obj.volume = volume;
		audio_obj.play();
	}
};

function playLeaderTone() {
	if (rotorhazard.use_mp3_tones) {
		play_mp3_beep(sound_leader, rotorhazard.indicator_beep_volume);
	}
	else {
		play_beep(75, 1200, rotorhazard.indicator_beep_volume, 'square');
		setTimeout(function(tone){
			play_beep(100, 1800, rotorhazard.indicator_beep_volume, 'square');
		}, 75, 0);
	}
};

function playWinnerTone() {
	if (rotorhazard.use_mp3_tones) {
		play_mp3_beep(sound_winner, rotorhazard.indicator_beep_volume);
	}
	else {
		play_beep(50, 1200, rotorhazard.indicator_beep_volume, 'square');
		setTimeout(function(tone) {
			play_beep(75, 1800, rotorhazard.indicator_beep_volume, 'square');
		}, 50, 0);
		setTimeout(function(tone) {
			play_beep(50, 1200, rotorhazard.indicator_beep_volume, 'square');
		}, 125, 0);
		setTimeout(function(tone) {
			play_beep(75, 1800, rotorhazard.indicator_beep_volume, 'square');
		}, 175, 0);
		setTimeout(function(tone) {
			play_beep(50, 1200, rotorhazard.indicator_beep_volume, 'square');
		}, 250, 0);
		setTimeout(function(tone) {
			play_beep(100, 1800, rotorhazard.indicator_beep_volume, 'square');
		}, 300, 0);
	}
};

function doSpeak(obj) {
	if (obj.startsWith(LEADER_FLAG_CHAR)) {
		obj = obj.substring(1);
		playLeaderTone();
	}
	else if (obj.startsWith(WINNER_FLAG_CHAR)) {
		obj = obj.substring(1);
		playWinnerTone();
	}
	if (rotorhazard.voice_volume && rotorhazard.voice_volume > MIN_LOG_VOL_LIM) {
		if (obj.length > 0) {
			$(obj).articulate('setVoice','name', rotorhazard.voice_language).articulate('speak');
			return true;
		}
	}
	return false;
};

// Pauses speak-queue processing, resumed by resumeSpeakQueue(), by a priority callout arriving, or by the timeout
function pauseSpeakQueue(timeout_secs) {
	speakQueuePausedFlag = true;
	if (speakQueuePauseTimer) {
		clearTimeout(speakQueuePauseTimer);
	}
	speakQueuePauseTimer = setTimeout(resumeSpeakQueue, (timeout_secs || 5) * 1000);
};

function resumeSpeakQueue() {
	speakQueuePausedFlag = false;
	if (speakQueuePauseTimer) {
		clearTimeout(speakQueuePauseTimer);
		speakQueuePauseTimer = null;
	}
};

// Empties the speak queue and stops any callout being spoken; a pause stays in effect
function clearSpeakQueue() {
	speakObjsQueue.length = 0;
	checkSpeakQueueFlag = true;
	checkSpeakQueueCntr = 0;
	$().articulate('stop');
};

// Gives true if this tab may play audio; the server says which tabs may play
function audioAllowed() {
	return audioOwnerFlag || !audioClaimsEnabled();
};

// Gives true if this tab takes part in choosing its machine's audio tab; pages kept silent stay out
function audioClaimsEnabled() {
	return speakServerTextFlag && playRaceTonesFlag;
};

// Claims the machine's audio for this tab; an active claim takes over, a passive one only registers
function claimAudio(active) {
	if (!socket || !socket.connected || !audioClaimsEnabled()) {
		return;
	}
	if (active) {
		if (globalAudioCtx.state != 'running') {  // a tab whose audio is still locked cannot play
			active = false;
		}
		else if (audioOwnerFlag && audioOwnerConfirmed) {
			return;
		}
		else {
			audioOwnerFlag = true;
		}
	}
	socket.emit('claim_audio', {'active': active});
	clearTimeout(audioOwnerReplyTimer);
	// with no reply, play rather than stay silent
	audioOwnerReplyTimer = setTimeout(function() { audioOwnerFlag = true; }, AUDIO_OWNER_REPLY_TIMEOUT_MS);
};

function audioWasOwner() {
	try {
		return sessionStorage.getItem('rh_audio_owner') == '1';
	} catch (e) {
		return false;
	}
};

function speak(obj, priority) {
	if (!audioAllowed()) {
		return;
	}
	if (typeof(priority)=='undefined')
		priority = false;

	if (priority) {
		speakObjsQueue.unshift(obj);
	} else {
		speakObjsQueue.push(obj);
	}
};

function initSpeak(event) {
	if (event.type == "click") {
		doSpeak(' ');
		$('#audio-unlock').remove();
	}
}

$(document).on('click', function(event){
	initSpeak(event);
});

// focus number input when its spin buttons are clicked (Firefox does not)
$(document).on('mousedown', 'input[type=number]', function() {
	if (document.activeElement !== this) {
		this.focus();
	}
});

function __(text) {
	// return translated string
	if (rotorhazard.language_strings[rotorhazard.interface_language]) {
		if (rotorhazard.language_strings[rotorhazard.interface_language]['values'][text]) {
			return rotorhazard.language_strings[rotorhazard.interface_language]['values'][text]
		}
	}
	return text
}

function __l(text) {
	// return translated string for local voice
	var lang = rotorhazard.voice_string_language;
	if (rotorhazard.voice_string_language == 'match-timer') {
		lang = rotorhazard.interface_language;
	}

	if (rotorhazard.language_strings[lang]) {
		if (rotorhazard.language_strings[lang]['values'][text]) {
			return rotorhazard.language_strings[lang]['values'][text]
		}
	}
	return text
}

/* Data model for nodes */
function nodeModel() {
	this.trigger_rssi = false;
	this.fObj = {
		key: '—',
		fString: 0,
		band: null,
		channel: null,
		frequency: 0
	};
	this.node_peak_rssi = false;
	this.node_nadir_rssi = false;
	this.pass_peak_rssi = false;
	this.pass_nadir_rssi = false;
	this.graphing = false;
	this.enter_at_level = false;
	this.exit_at_level = false;

	this.canvas = false;
	this.graph = new SmoothieChart({
		responsive: true,
		millisPerPixel:50,
		grid:{
			strokeStyle:'rgba(255,255,255,0.25)',
			sharpLines:true,
			verticalSections:0,
			borderVisible:false
		},
		labels:{
			precision:0
		},
		maxValue: 1,
		minValue: 0,
	});
	this.series = new TimeSeries();
	this.crossingSeries = new TimeSeries();

	this.graphPausedTime = false;
	this.graphPaused = false;
	this.pauseSeries = new TimeSeries();
}
nodeModel.prototype = {
	checkValues: function(){
		if (!this.frequency) {
			return null;
		}

		var warnings = [];

		if (this.node_nadir_rssi > 0 && this.node_nadir_rssi < this.node_peak_rssi - 20) {
			// assume node data is invalid unless nadir and peak are minimally separated
			if (this.enter_at_level > this.node_peak_rssi) {
				warnings.push(__('EnterAt is higher than NodePeak: <strong>Passes may not register</strong>. <em>Complete a lap pass before adjusting node values.</em>'));
			} else if (this.enter_at_level >= this.node_peak_rssi - 5) {
				warnings.push(__('EnterAt is very near NodePeak: <strong>Passes may not register</strong>. <em>Complete a lap pass before adjusting node values.</em>'));
			}
		}

		if (this.node_nadir_rssi > 0 && this.exit_at_level <= this.node_nadir_rssi) {
			warnings.push('ExitAt is lower than NodeNadir: <strong>Passes WILL NOT register</strong>.');
		}

		if (this.enter_at_level <= this.exit_at_level) {
			warnings.push(__('EnterAt must be greater than ExitAt: <strong>Passes WILL NOT register correctly</strong>.'));
		} else if (this.enter_at_level <= this.exit_at_level + 10) {
			warnings.push(__('EnterAt is very near ExitAt: <strong>Passes may register too frequently</strong>.'));
		}

		if (this.exit_at_level < this.pass_nadir_rssi) {
			warnings.push(__('ExitAt is lower than PassNadir: <strong>Passes may not complete</strong>.'));
		} else if (this.exit_at_level <= this.pass_nadir_rssi + 5) {
			warnings.push(__('ExitAt is very near PassNadir: <strong>Passes may not complete</strong>.'));
		}

		var output = '';
		if (warnings.length) {
			var output = $('<ul class="node-warnings">');
			for (i in warnings) {
				output.append('<li>' + warnings[i] + '</li>')
			}
		}
		return output;
	},
	setup: function(element){
		this.graph.addTimeSeries(this.series, rotorhazard.seriesStyle.rssi);
		this.graph.addTimeSeries(this.crossingSeries, rotorhazard.seriesStyle.crossing);
		this.graph.streamTo(element, 200); // match delay value to heartbeat in server.py
	},
	updateThresholds: function(){
		this.graph.options.horizontalLines = [
			{color:'hsl(8.2, 86.5%, 53.7%)', lineWidth:1.7, value: this.enter_at_level}, // red
			{color:'hsl(25, 85%, 55%)', lineWidth:1.7, value: this.exit_at_level}, // orange
			// {color:'#999', lineWidth:1.7, value: this.node_peak_rssi},
			// {color:'#666', lineWidth:1.7, value: this.pass_nadir_rssi},
		];
		if (this.graphPaused) {
			this.graph.render(this.canvas, this.graphPausedTime);
		}
	}
}

/* Data model for timer */

function timerModel() {
	// interval control
	this.interval = 100; // in ms
	this.min_interval = 10; // skip interval if too soon

	this.timeout = false;
	this.expected = false;
	this.next_interval = 100; // in ms

	this.callbacks = {
		'start': false,
		'stop': false,
		'step': false,
		'expire': false,
	};
	this.staging_cb_tic = null; // prevent double callbacks

	this.running = false;
	this.remote_zero_time = null; // timestamp for server's t=0 point (race start)
	this.remote_staging_start_time = null; // timestamp for server's staging start time
	this.local_zero_time = null; // timestamp for local T=0 point (race start)
	this.local_staging_start_time = null; // timestamp for local staging start time
	this.phased_staging = false; // timer counts independently in staging
	this.hidden_staging = false; // display 'ready' message instead of showing time remaining
	this.staging_tones = 0; // sound tones during staging
	this.time = null; // start-relative time in ms
	this.time_tenths = null; // race-relative display time in tenths (inverts when counting down)
	this.time_staging_tenths = null; // staging-relative time
	this.count_up = false; // use fixed-length timer
	this.duration_tenths = 0; // fixed-length duration, in tenths
	this.initial_disp_tenths = null; // time value to show before start
	this.has_looped = false; // prevent expire callbacks until timer runs 1 loop
	this.allow_expire = false; // prevent multiple expire callbacks

	this.drift_history = [];
	this.drift_history_samples = 10;
	this.drift_correction = 0;

	this.warn_until = 0; // display sync warning

	var self = this;

	function step() { // timer control
		var now = window.performance.now();
		self.time = now - self.local_zero_time;
		var continue_timer = true;

		self.time_staging_tenths = Math.round((now - self.local_staging_start_time) / 100);

		if (self.time > self.interval / -2) {
			// time is positive or zero
			if (!self.count_up) {
				var new_time_tenths = self.duration_tenths - Math.round(self.time / 100);

				if (new_time_tenths != self.time_tenths) { // prevent double callbacks
					self.time_tenths = new_time_tenths;

					if (self.time_tenths <= 0) {
						// continue_timer = false;
						// self.running = false;
						if (self.has_looped && self.allow_expire && self.callbacks.expire instanceof Function) {
							self.callbacks.expire(self);
							self.allow_expire = false;
						} else if (self.callbacks.step instanceof Function) {
							self.callbacks.step(self);
						}
					} else {
						if (self.callbacks.step instanceof Function) {
							self.callbacks.step(self);
						}
					}
				}
			} else {
				var new_time_tenths = Math.round(self.time / 100);

				if (new_time_tenths != self.time_tenths) { // prevent double callbacks
					self.time_tenths = new_time_tenths;

					if (self.callbacks.step instanceof Function) {
						self.callbacks.step(self);
					}
				}
			}
		} else {
			// negative
			var new_time_tenths = Math.round(self.time / 100);

			if (new_time_tenths != self.time_tenths) { // prevent double callbacks
				self.time_tenths = new_time_tenths;

				if (self.callbacks.step instanceof Function) {
					self.callbacks.step(self);
				}
			}
		}

		self.has_looped = true;

		if (self.running && continue_timer) {
			now = window.performance.now();
			var drift = now - self.expected;
			if (drift > self.interval) {
				// self-resync if timer is interrupted (tab change, device goes to sleep, etc.)
				if (self.callbacks.self_resync instanceof Function) {
					self.callbacks.self_resync(self);
				}
				self.continue();
			} else {
				self.get_next_step(now);
				self.timeout = setTimeout(step, Math.max(0, self.next_interval - self.drift_correction));

				self.drift_history.push(drift + self.drift_correction);
				self.drift_correction = median(self.drift_history);
				if (self.drift_history.length >= self.drift_history_samples) {
					self.drift_history.shift();
				}
			}
		}
	}

	function run_after_sync() {
		// check for sync
		if (self.local_zero_time != null) {
			// initialize expiration allowance
			now = window.performance.now();
			self.allow_expire = (!self.count_up && now < self.local_zero_time);

			// start timing loop
			self.continue();

			// do callback
			if (self.callbacks.start instanceof Function) {
				self.callbacks.start(self);
			}
		} else {
			self.timeout = setTimeout(run_after_sync, 100);
		}
	}

	this.get_next_step = function(now){
		// find current differential
		var diff = self.local_zero_time - now;

		if (diff >= 0) {
			// waiting for zero
			var to_next = diff % self.interval;
		} else {
			// timer past zero
			var to_next = self.interval + (diff % self.interval);
		}

		self.expected = now + to_next;
		self.next_interval = to_next;

		if (to_next < self.min_interval) { // skip tic if too short (prevents extra tics from delay compensation)
			self.expected += self.interval;
			self.next_interval += self.interval;
		}
	}

	this.start = function(server_start_time, server_staging_start_time=null){
		// reset simplified time and staging callback
		self.time_tenths = false;
		self.staging_cb_tic = null;

		self.remote_zero_time = server_start_time;
		self.remote_staging_start_time = server_staging_start_time;
		self.sync(rotorhazard.server_time_differential);

		// begin timing once sync is established
		run_after_sync();
	}

	this.continue = function(race_start_ms) {
		// begin timing loop from unknown position
		var now = window.performance.now();
		if (self.running) {
			clearTimeout(self.timeout);
		}

		self.get_next_step(now);

		self.timeout = setTimeout(step, self.next_interval);
		self.running = true;
	}

	this.sync = function() {
		// set local timer based on remote and calculated differential
		// only valid when both components provided
		var local_remote_differential = rotorhazard.server_time_differential; // get diff from shared store

		self.local_zero_time = null;
		self.local_staging_start_time = null;
		
		if (local_remote_differential != null) {
			if (self.remote_zero_time != null) {
				self.local_zero_time = self.remote_zero_time - local_remote_differential;

				if (self.remote_staging_start_time != null) {
					self.local_staging_start_time = self.remote_staging_start_time - local_remote_differential;
				} else {
					self.local_staging_start_time = self.remote_zero_time - local_remote_differential;
				}
			}
		}
	}

	this.stop = function(){
		// stop timing
		clearTimeout(self.timeout);
		self.running = false;
		if (self.callbacks.stop instanceof Function) {
			self.callbacks.stop(self);
		}
		self.time = 0;  // clear to make sure sure 'Ready' message doesn't get stuck showing on timer
	}

	this.renderHTML = function() {
		var active_time_tenths = 0;
		if (self.local_zero_time == null || typeof self.time_tenths != 'number' || !self.running) {
			if (self.initial_disp_tenths) {
				active_time_tenths = self.initial_disp_tenths;
			} else {
				return '--:--';
			}
		} else {
			self.initial_disp_tenths = null;
		}

		if (self.hidden_staging && self.time < 0) {
			return __l('Ready');
		}

		if (!active_time_tenths) {
			active_time_tenths = self.time_tenths;

			// hold timer during prestage
			if (self.phased_staging && self.time_staging_tenths < 0) {
				active_time_tenths = Math.trunc((self.local_staging_start_time - self.local_zero_time) / 100);
			}
		}

		var active_time_s = Math.trunc(active_time_tenths / 10);
		var display_time = Math.abs(active_time_s);

		if (self.time < 0 && active_time_tenths < 0) {
			var sign = '';
		} else {
			var sign = active_time_tenths >= 0 ? '' : '-';
		}

		var hour = Math.floor(display_time / 3600);
		display_time = display_time % 3600;
		var minute = Math.floor(display_time / 60);
		var second = display_time % 60;
		var decimal = Math.abs(active_time_tenths % 10);

		second = (second < 10) ? '0' + second : second; // Pad zero if under 10
		minute = (minute < 10) ? '0' + minute : minute;

		if (hour) {
			return sign + hour + ':' + minute + ':' + second + '.' + decimal;
		} else {
			return sign + minute + ':' + second + '.' + decimal;
		}
	}

	this.renderHTMLandUpdate = function() {
		$('.time-display').html(self.renderHTML());
	}
}

function parseJsonStr(str) {
	try {
		var retVal = JSON.parse(str);
		if (retVal == null) {
  			throw 'Null data found';
		}
		return retVal;
	} catch(ex) {
		console.error('Error parsing data ("' + str + '") - ' + ex);
		return null;
	}
}

function parseIntOrBoolean(str) {
	if (str == 'false') {
		return 0;
	}
	if (str == 'true') {
		return 1;
	}
	try {
		var retVal = JSON.parse(str);
		if (retVal == null) {
  			throw 'Null data found';
		}
		return retVal;
	} catch(ex) {
		console.error('Error parsing data ("' + str + '") int/bool - ' + ex);
		return 0;
	}
}

function parseIntDefault(str, defaultVal=0) {
	var retVal = parseInt(str);
	return isNaN(retVal) ? defaultVal : retVal;
}

/* rotorhazard object for local settings/storage */
var rotorhazard = {
	raceMode: {
		0: 'Fixed time',
		1: 'No Time Limit',
	},
	startBehavior: {
		0: 'Hole Shot',
		1: 'First Lap',
		2: 'Staggered Start',
	},
	winCondition: {
		1: 'Most Laps in Fastest Time',
		5: 'Most Laps Only',
		6: 'Most Laps Only with Overtime',
		2: 'First to X Laps',
		3: 'Fastest Lap',
		4: 'Fastest Consecutive Laps',
		0: 'None',
	},
	stagingTones: {
		2: 'Each Second',
		1: 'One',
		0: 'None',
	},
	//
	event: {}, // race data
	options: {}, // server options
	plugins: {}, // plugin data

	language_strings: {},
	interface_language: '',
	// text-to-speech callout options
	voice_string_language: 'match-timer', // text source language
	voice_language: '', // speech synthesis engine (browser-supplied)
	voice_volume: 1.0, // voice call volume
	voice_rate: 1.25,  // voice call speak pitch
	voice_pitch: 1.0,  // voice call speak rate
	voice_callsign: 1, // speak pilot callsigns
	voice_lap_count: 2, // speak pilot lap counts
	voice_team_lap_count: 1, // speak team lap counts
	voice_lap_time: 1, // speak lap times
	voice_race_timer: 2, // speak race timer
	voice_race_winner: 1, // speak race winner
	voice_split_timer: 0, // split timer
	voice_if_node_finished: 0, // call laps after pilot completed
	voice_race_leader: 0, // speak race leader pilot name

	tone_volume: 1.0, // race stage/start tone volume
	beep_crossing_entered: false, // beep node crossing entered
	beep_crossing_exited: false, // beep node crossing exited
	beep_manual_lap_button: false, // beep when manual lap button bit
	beep_race_leader_lap: false, // beep on lap by race leader
	beep_race_winner_declared: false, // beep on race winner declared
	beep_cluster_connect: false, // cluster timer connect / disconnect
	use_mp3_tones: false, //use mp3 tones instead of synthetic tones during Races
	beep_on_first_pass_button: false, // beep during the first pass where not voice announcment is played

	schedule_m: 0, //time in minutes for scheduled races
	schedule_s: 10, //time in seconds for scheduled races
	indicator_beep_volume: 0.5, // indicator beep volume

	//display options
	display_lap_id: false, //enables the display of the lap id
	display_time_start: false, //shows the timestamp of the lap since the race was started
	display_time_first_pass: false, //shows the timestamp of the lap since the first pass was recorded
	display_laps_reversed: false, //shows race laps in reverse order
	display_chan_freq: true, //shows node channel and frequency (Current Race page only)
	hide_graphs: false, //hides RSSI graphs on Run page
	require_hotkey_modifiers: false, //require Ctrl+Alt for character shortcuts on Run and Marshal
	display_late_laps_cur: false, //shows "late" laps on Current Race page
	band_scan_bands: 'R',  // band(s) shown on Band Scanner page: 'R', 'L' or 'LR', or 'freq' for a single frequency
	band_scan_freq: '',  // single frequency for Band Scanner page, with its channel name (if not entered as a number): 'R1:5658' or ':5700'
	band_scan_graph: 'line',  // type of graph on Band Scanner page: 'line', 'bar', 'both' or 'history'
	band_scan_audio: 'none',  // when to play the tone on Band Scanner page: 'none', 'peak' or 'all'
	band_scan_sample_mode: 'scanner',  // sample mode on Band Scanner page with a local port: 'scanner' or 'race'
	band_scan_port: '',  // local serial port used by Band Scanner page (empty to use the server's nodes)

	min_lap: 0, // minimum lap time
	admin: false, // whether to show admin options in nav
	show_messages: true, // whether to display messages
	graphing: false, // currently graphing RSSI
	primaryPilot: -1, // restrict voice calls to single pilot (default: all)
	nodes: [], // node array
	heats: {}, // heats object
	race_format: {}, // current format object

	panelstates: {}, // collapsible panel state

	// all times in ms (decimal micros if available)
	pi_time_request: false,
	server_time_differential: null,
	server_time_differential_samples: [], // stored previously acquired offsets
	has_server_sync: false,
	sync_within: Infinity,
	winner_declared_flag: false,

	// graph globals
	seriesStyle: {
		rssi: {lineWidth:1.7,
			strokeStyle:'hsl(214, 53%, 60%)',
			fillStyle:'hsla(214, 53%, 60%, 0.4)'
		},
		crossing: {
			lineWidth:1.7,
			strokeStyle:'none',
			fillStyle:'hsla(136, 71%, 70%, 0.3)'
		}
	},

	timer: {
		deferred: new timerModel(),
		race: new timerModel(),
		stopAll: function() {
			this.deferred.stop();
			this.race.stop();
		},
		running: function() {
			return (this.deferred.running || this.race.running);
		}
	},
	rhStorageItems : [
		{ name: 'rotorhazard.voice_string_language', getVal: function() {return rotorhazard.voice_string_language;}, setVal: function(val) {rotorhazard.voice_string_language = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_language', getVal: function() {return rotorhazard.voice_language;}, setVal: function(val) {rotorhazard.voice_language = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_volume', getVal: function() {return rotorhazard.voice_volume;}, setVal: function(val) {rotorhazard.voice_volume = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_rate', getVal: function() {return rotorhazard.voice_rate;}, setVal: function(val) {rotorhazard.voice_rate = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_pitch', getVal: function() {return rotorhazard.voice_pitch;}, setVal: function(val) {rotorhazard.voice_pitch = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_callsign', getVal: function() {return rotorhazard.voice_callsign;}, setVal: function(val) {rotorhazard.voice_callsign = parseIntOrBoolean(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_lap_count', getVal: function() {return rotorhazard.voice_lap_count;}, setVal: function(val) {rotorhazard.voice_lap_count = parseIntOrBoolean(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_team_lap_count', getVal: function() {return rotorhazard.voice_team_lap_count;}, setVal: function(val) {rotorhazard.voice_team_lap_count = parseIntOrBoolean(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_lap_time', getVal: function() {return rotorhazard.voice_lap_time;}, setVal: function(val) {rotorhazard.voice_lap_time = parseIntOrBoolean(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_race_timer', getVal: function() {return rotorhazard.voice_race_timer;}, setVal: function(val) {rotorhazard.voice_race_timer = parseIntOrBoolean(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_race_winner', getVal: function() {return rotorhazard.voice_race_winner;}, setVal: function(val) {rotorhazard.voice_race_winner = parseIntOrBoolean(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_if_node_finished', getVal: function() {return rotorhazard.voice_if_node_finished;}, setVal: function(val) {rotorhazard.voice_if_node_finished = parseIntOrBoolean(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_split_timer', getVal: function() {return rotorhazard.voice_split_timer;}, setVal: function(val) {rotorhazard.voice_split_timer = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.voice_race_leader', getVal: function() {return rotorhazard.voice_race_leader;}, setVal: function(val) {rotorhazard.voice_race_leader = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.tone_volume', getVal: function() {return rotorhazard.tone_volume;}, setVal: function(val) {rotorhazard.tone_volume = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.beep_crossing_entered', getVal: function() {return rotorhazard.beep_crossing_entered;}, setVal: function(val) {rotorhazard.beep_crossing_entered = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.beep_crossing_exited', getVal: function() {return rotorhazard.beep_crossing_exited;}, setVal: function(val) {rotorhazard.beep_crossing_exited = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.beep_manual_lap_button', getVal: function() {return rotorhazard.beep_manual_lap_button;}, setVal: function(val) {rotorhazard.beep_manual_lap_button = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.beep_race_leader_lap', getVal: function() {return rotorhazard.beep_race_leader_lap;}, setVal: function(val) {rotorhazard.beep_race_leader_lap = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.beep_race_winner_declared', getVal: function() {return rotorhazard.beep_race_winner_declared;}, setVal: function(val) {rotorhazard.beep_race_winner_declared = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.beep_cluster_connect', getVal: function() {return rotorhazard.beep_cluster_connect;}, setVal: function(val) {rotorhazard.beep_cluster_connect = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.use_mp3_tones', getVal: function() {return rotorhazard.use_mp3_tones;}, setVal: function(val) {rotorhazard.use_mp3_tones = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.beep_on_first_pass_button', getVal: function() {return rotorhazard.beep_on_first_pass_button;}, setVal: function(val) {rotorhazard.beep_on_first_pass_button = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.schedule_m', getVal: function() {return rotorhazard.schedule_m;}, setVal: function(val) {rotorhazard.schedule_m = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.schedule_s', getVal: function() {return rotorhazard.schedule_s;}, setVal: function(val) {rotorhazard.schedule_s = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.indicator_beep_volume', getVal: function() {return rotorhazard.indicator_beep_volume;}, setVal: function(val) {rotorhazard.indicator_beep_volume = parseJsonStr(val);}, isAudio: true },
		{ name: 'rotorhazard.min_lap', getVal: function() {return rotorhazard.min_lap;}, setVal: function(val) {rotorhazard.min_lap = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.admin', getVal: function() {return rotorhazard.admin;}, setVal: function(val) {rotorhazard.admin = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.primaryPilot', getVal: function() {return rotorhazard.primaryPilot;}, setVal: function(val) {rotorhazard.primaryPilot = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.hide_graphs', getVal: function() {return rotorhazard.hide_graphs;}, setVal: function(val) {rotorhazard.hide_graphs = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.require_hotkey_modifiers', getVal: function() {return rotorhazard.require_hotkey_modifiers;}, setVal: function(val) {rotorhazard.require_hotkey_modifiers = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.display_lap_id', getVal: function() {return rotorhazard.display_lap_id;}, setVal: function(val) {rotorhazard.display_lap_id = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.display_time_start', getVal: function() {return rotorhazard.display_time_start;}, setVal: function(val) {rotorhazard.display_time_start = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.display_time_first_pass', getVal: function() {return rotorhazard.display_time_first_pass;}, setVal: function(val) {rotorhazard.display_time_first_pass = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.display_laps_reversed', getVal: function() {return rotorhazard.display_laps_reversed;}, setVal: function(val) {rotorhazard.display_laps_reversed = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.display_chan_freq', getVal: function() {return rotorhazard.display_chan_freq;}, setVal: function(val) {rotorhazard.display_chan_freq = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.display_late_laps_cur', getVal: function() {return rotorhazard.display_late_laps_cur;}, setVal: function(val) {rotorhazard.display_late_laps_cur = parseIntOrBoolean(val);}, isAudio: false },
		{ name: 'rotorhazard.band_scan_bands', getVal: function() {return rotorhazard.band_scan_bands;}, setVal: function(val) {rotorhazard.band_scan_bands = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.band_scan_freq', getVal: function() {return rotorhazard.band_scan_freq;}, setVal: function(val) {rotorhazard.band_scan_freq = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.band_scan_graph', getVal: function() {return rotorhazard.band_scan_graph;}, setVal: function(val) {rotorhazard.band_scan_graph = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.band_scan_audio', getVal: function() {return rotorhazard.band_scan_audio;}, setVal: function(val) {rotorhazard.band_scan_audio = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.band_scan_sample_mode', getVal: function() {return rotorhazard.band_scan_sample_mode;}, setVal: function(val) {rotorhazard.band_scan_sample_mode = parseJsonStr(val);}, isAudio: false },
		{ name: 'rotorhazard.band_scan_port', getVal: function() {return rotorhazard.band_scan_port;}, setVal: function(val) {rotorhazard.band_scan_port = parseJsonStr(val);}, isAudio: false }
	],
	getRaceHotkey: function(e) {
		if (!e.key || e.metaKey || e.originalEvent?.isComposing) {
			return;
		}
		if (this.require_hotkey_modifiers && e.key.length === 1) {
			// Handle the chord on keydown in case Ctrl or Alt is released first.
			if (e.type !== 'keydown' || !e.ctrlKey || !e.altKey) {
				return;
			}
			// The Run page also needs repeated spaces to suppress native clicks.
			if (e.code === 'Space' || e.key === ' ') {
				return ' ';
			}
			if (e.originalEvent?.repeat) {
				return;
			}
			// Option or AltGr may produce a symbol. Use the reported letter
			// in that case, not the physical key position on a US keyboard.
			if (!/^[a-z]$/i.test(e.key) && e.which >= 65 && e.which <= 90) {
				return String.fromCharCode(e.which).toLowerCase();
			}
			return e.key.toLowerCase();
		}
		// Preserve the original timing for unmodified shortcuts.
		if (!e.ctrlKey && !e.altKey && e.type === (e.key === ' ' ? 'keydown' : 'keyup')) {
			return e.key;
		}
	},
	saveData: function() {
		if (!supportsLocalStorage()) {
			return false;
		}
		for (var idx in this.rhStorageItems) {
			var entry = this.rhStorageItems[idx];
			localStorage[entry.name] = JSON.stringify(entry.getVal());
		}
		return true;
	},
	restoreData: function(dataType) {
		if (supportsLocalStorage()) {
			for (var idx in this.rhStorageItems) {
				var entry = this.rhStorageItems[idx];
				if (localStorage[entry.name]) {
					entry.setVal(localStorage[entry.name]);
				}
			}
			return true;
		}
		return false;
	},
	loadVoiceStrings: function() {
		// request language strings for the selected voice language
		socket.emit('load_data', {'load_types': ['all_languages'], 'voice_language': rotorhazard.voice_string_language});
	},
	importAudioSettingsDataStr: function(dataStr) {
		try {
			if (dataStr) {
				var lines_arr = dataStr.split("\n");
				for (var line_idx in lines_arr) {
					var line_str = lines_arr[line_idx];
					if (line_str && line_str.length > 0 && line_str[0] != '#') {
						var keyValArr = line_str.split("=");
						if (keyValArr.length > 1) {
							var matchedFlag = false;
							for (var idx in rotorhazard.rhStorageItems) {
								var entry = rotorhazard.rhStorageItems[idx];
								if (entry.isAudio && keyValArr[0] == entry.name) {
									entry.setVal(keyValArr[1]);
									matchedFlag = true;
									break;
								}
							}
							if (!matchedFlag) {
								console.error("Error importing audio settings; invalid key: " + keyValArr[0])
							}
						}
					}
				}
				rotorhazard.saveData();
				rotorhazard.loadVoiceStrings();
				return true;
			}
		} catch(ex) {
			console.error("Error importing audio settings: " + ex)
		}
		return false;
	},
	importAudioSettingsFile: function(fileNameStr, callBackFn) {
		try {
			var fr = new FileReader();
			fr.onload = function () {
				rotorhazard.importAudioSettingsDataStr(fr.result);
				if (callBackFn) {
					callBackFn();
				}
			}
			fr.readAsText(fileNameStr);
		} catch(ex) {
			console.error("Error loading audio settings file: " + ex)
		}
	},
	getAudioSettingsStr: function(date) {
		var outData = "";
		if (date) {
			outData += "# RotorHazard Audio Settings " + this.getCurDateTimeLongStr(date) + "\n";
		}
		for (var idx in rotorhazard.rhStorageItems) {
			var entry = rotorhazard.rhStorageItems[idx];
			if (entry.isAudio) {
				outData += entry.name + "=" + JSON.stringify(entry.getVal()) + "\n";
			}
		}
		return outData;
	},
	getCurDateTimeLongStr: function(date) {
		var options = { year: "numeric", month: "short", day: "numeric",
						hour: "2-digit", minute: "2-digit", second: "2-digit" };
		return date.toLocaleTimeString("en-us", options);
	},
	getCurDateTimeNumStr: function(date) {
	function pad2(number) { return (number < 10 ? '0' : '') + number }
	return date.getFullYear() + pad2(date.getMonth()) + pad2(date.getDay()) + '_' +
			pad2(date.getHours()) + pad2(date.getMinutes()) + pad2(date.getSeconds());
	},
	loadDefaultAudioSettings: function() {
		return rotorhazard.importAudioSettingsDataStr(defaultAudioSettingsStr);
	},
};

var defaultAudioSettingsStr = rotorhazard.getAudioSettingsStr(null);

// deferred timer callbacks (time until race)
rotorhazard.timer.deferred.callbacks.start = function(timer){
}
rotorhazard.timer.deferred.callbacks.step = function(timer){
	if (!rotorhazard.timer.race.running){  // defer timing to staging/race timers
		if (rotorhazard.has_server_sync && timer.warn_until < window.performance.now()) {
			$('.timing-clock .warning').hide();
		}
		if (rotorhazard.voice_race_timer != 0) {
			if (timer.time_tenths < -36000 && !(timer.time_tenths % -36000)) { // 2+ hour callout
				var hours = timer.time_tenths / -36000;
				speak('<div>' + __l('Next race begins in') + ' ' + hours + ' ' + __l('Hours') + '</div>', true);
			} else if (timer.time_tenths == -36000) {
				speak('<div>' + __l('Next race begins in') + ' 1 ' + __l('Hour') + '</div>', true);
			} else if (timer.time_tenths == -18000) {
				speak('<div>' + __l('Next race begins in') + ' 30 ' + __l('Minutes') + '</div>', true);
			} else if (timer.time_tenths == -6000) {
				speak('<div>' + __l('Next race begins in') + ' 10 ' + __l('Minutes') + '</div>', true);
			} else if (timer.time_tenths < -600 && timer.time_tenths >= -3000 && !(timer.time_tenths % 600)) { // 2–5 min callout
				var minutes = timer.time_tenths / -600;
				speak('<div>' + __l('Next race begins in') + ' ' + minutes + ' ' + __l('Minutes') + '</div>', true);
			} else if (timer.time_tenths == -600) {
				speak('<div>' + __l('Next race begins in') + ' 1 ' + __l('Minute') + '</div>', true);
			} else if (timer.time_tenths == -300) {
				speak('<div>' + __l('Next race begins in') + ' 30 ' + __l('Seconds') + '</div>', true);
			} else if (timer.time_tenths == -100) {
				speak('<div>' + __l('Next race begins in') + ' 10 ' + __l('Seconds') + '</div>', true);
			}else if (timer.time_tenths == -50) {
				speak('<div>' + __l('Next race begins in') + ' 5 ' + __l('Seconds') + '</div>', true);
			}
		}

		$('.time-display').html(timer.renderHTML());
	}
}
rotorhazard.timer.deferred.callbacks.stop = function(timer){
	if (!rotorhazard.timer.race.running) {  // defer timing to staging/race timers
		$('.timing-clock .warning').hide();
		$('.time-display').html(timer.renderHTML());
	}
}
rotorhazard.timer.deferred.callbacks.expire = function(timer){
	rotorhazard.timer.deferred.stop();
	if (!rotorhazard.timer.race.running) {  // defer timing to staging/race timers
	    $('.time-display').html(__('Wait'));
	}
}
rotorhazard.timer.deferred.callbacks.self_resync = function(timer){
	if (!rotorhazard.timer.race.running) {  // defer timing to staging/race timers
		// display resync warning
		if (rotorhazard.has_server_sync) {
			$('.timing-clock .warning .value').text(__('recovery'));
		}
		timer.warn_until = window.performance.now() + 3000;
		$('.timing-clock .warning').show();
	}
}

// race/staging timer callbacks
rotorhazard.timer.race.phased_staging = true;

rotorhazard.timer.race.callbacks.start = function(timer){
	$('.time-display').html(timer.renderHTML());
	rotorhazard.timer.deferred.stop(); // cancel lower priority timer
}

rotorhazard.timer.race.callbacks.step = function(timer){
	if (rotorhazard.has_server_sync && timer.warn_until < window.performance.now()) {
		$('.timing-clock .warning').hide();
	}
	if (timer.time_tenths < 0) {
		// time before race begins (staging)
		if (timer.time_staging_tenths < (timer.staging_tones*10)
			&& timer.time_staging_tenths >= 0
			&& timer.time_staging_tenths % 10 == 0
			&& timer.time_staging_tenths != timer.staging_cb_tic) {
			timer.staging_cb_tic = timer.time_staging_tenths;
			if (playRaceTonesFlag) {
				if (rotorhazard.use_mp3_tones) {
					play_mp3_beep(sound_stage, rotorhazard.tone_volume);
				}
				else {
					play_beep(100, 440, rotorhazard.tone_volume, 'triangle');
				}
			}
		}
	} else if (timer.time_tenths == 0 ||
		(!timer.count_up && timer.time_tenths == timer.duration_tenths)
		) {
		// play start tone
		if (playRaceTonesFlag) {
			if (rotorhazard.use_mp3_tones) {
				play_mp3_beep(sound_buzzer, rotorhazard.tone_volume);
			}
			else {
				play_beep(700, 880, rotorhazard.tone_volume, 'triangle', 0.25);
			}
		}
	} else {
		if (!timer.count_up) {
			if (timer.time_tenths <= 50 && timer.time_tenths > 0) { // Final seconds
				if (timer.time_tenths % 10 == 0) {
					if (playRaceTonesFlag) {
						if (rotorhazard.use_mp3_tones) {
							play_mp3_beep(sound_stage, rotorhazard.tone_volume);
						}
						else {
							play_beep(100, 440, rotorhazard.tone_volume, 'triangle');
						}
					}
				}
			} else if (timer.time_tenths == 100) { // announce 10s only when counting down
				if (rotorhazard.voice_race_timer != 0)
					speak('<div>10 ' + __l('Seconds') + '</div>', true);
			}
		}

		if (rotorhazard.voice_race_timer == 1 ||
				(rotorhazard.voice_race_timer == 2 && (!timer.count_up))) {
			if (timer.time_tenths > 36000 && !(timer.time_tenths % 36000)) { // 2+ hour callout (endurance)
				var hours = timer.time_tenths / 36000;
				speak('<div>' + hours + ' ' + __l('Hours') + '</div>', true);
			} else if (timer.time_tenths == 36000) {
				speak('<div>1 ' + __l('Hour') + '</div>', true);
			} else if (timer.time_tenths == 18000) {
				speak('<div>30 ' + __l('Minutes') + '</div>', true);
			} else if (timer.time_tenths > 600 && timer.time_tenths <= 3000 && !(timer.time_tenths % 600)) { // 2–5 min callout
				var minutes = timer.time_tenths / 600;
				speak('<div>' + minutes + ' ' + __l('Minutes') + '</div>', true);
			} else if (timer.time_tenths == 600) {
				speak('<div>1 ' + __l('Minute') + '</div>', true);
			} else if (timer.time_tenths == 300) {
				speak('<div>30 ' + __l('Seconds') + '</div>', true);
			}
		}
	}
	$('.time-display').html(timer.renderHTML());
}
rotorhazard.timer.race.callbacks.stop = function(timer){
	$('.timing-clock .warning').hide();
	$('.time-display').html(timer.renderHTML());
}
rotorhazard.timer.race.callbacks.expire = function(timer){
	// play expired tone
	if (playRaceTonesFlag) {
		if (rotorhazard.use_mp3_tones) {
			play_mp3_beep(sound_buzzer, rotorhazard.tone_volume);
		}
		else {
			play_beep(700, 880, rotorhazard.tone_volume, 'triangle', 0.25);
		}
	}
	$('.time-display').html(timer.renderHTML());
}
rotorhazard.timer.race.callbacks.self_resync = function(timer){
	// display resync warning
	if (rotorhazard.has_server_sync) {
		$('.timing-clock .warning .value').text(__('recovery'));
	}
	timer.warn_until = window.performance.now() + 3000;
	$('.timing-clock .warning').show();
}

/* global page behaviors */
var socket = false;
var standard_message_queue = [];
var interrupt_message_queue = [];
var system_messages = [];

function get_standard_message() {
	if (rotorhazard.show_messages) {
		msg = standard_message_queue[0];
		$('#banner-msg .message').html(msg);
		$('#banner-msg').slideDown();
		setTimeout(function(){
			$('#banner-msg').slideUp(400, function(){
				standard_message_queue.shift()
				if (standard_message_queue.length) {
					get_standard_message()
				}
			});
		}, 4000);
	}
}

function get_interrupt_message() {
	if (rotorhazard.show_messages) {
		msg = interrupt_message_queue[0];

		var message_el = $('<div class="priority-message-interrupt popup">');
		message_el.append('<h2>' + __('Alert') + '</h2>');
		message_el.append('<div class="popup-content"><p>' + msg + '</p></div>');

		$.magnificPopup.open({
			items: {
				src: message_el,
				type: 'inline',
			},
			callbacks: {
				afterClose: function(){
					interrupt_message_queue.shift()
					if (interrupt_message_queue.length)
						get_interrupt_message()
				}
			}
		});
	}
}

function push_message(message, interrupt=false) {
	system_messages.push(message);
	if (interrupt) {
		interrupt_message_queue.push(message);
		if (interrupt_message_queue.length == 1) {
			get_interrupt_message();
		}
	} else {
		standard_message_queue.push(message);
		if (standard_message_queue.length == 1) {
			get_standard_message();
		}
	}

	update_system_message_display();
	$('#message-notification').prop('hidden', false);
}

/* serial-port setup (Advanced Settings and Settings pages) */

// shows the given text in a notice popup (not an alert); returns the popup element
function show_serial_port_popup(text) {
	var popup_el = $('<div class="popup serial-port-notice">');
	popup_el.append($('<h2>').text(__('Notice')));
	$('<div class="popup-content">').append($('<p>').text(text)).appendTo(popup_el);
	$.magnificPopup.open({
		items: {
			src: popup_el,
			type: 'inline',
		}
	});
	return popup_el;
}

// closes the given notice popup if it is still shown; returns true if it was
function close_serial_port_popup(popup_el) {
	if (popup_el && $.magnificPopup.instance.isOpen && $.contains(document, popup_el[0])) {
		$.magnificPopup.close();
		return true;
	}
	return false;
}

// sends a request that connects to a serial port, then calls 'reply_fn(result, lost_flag)' with the reply; if the
//  server connection is lost meanwhile (so no reply will arrive) then 'lost_flag' is true
function emit_serial_port_request(name, data, reply_fn) {
	var done_flag = false;
	function finish(result, lost_flag) {
		if (!done_flag) {
			done_flag = true;
			socket.off('disconnect', on_disconnect);
			reply_fn(result, lost_flag);
		}
	}
	function on_disconnect() {
		finish(null, true);
	}
	socket.on('disconnect', on_disconnect);
	socket.emit(name, data, function (result) {
		finish(result, false);
	});
}

// saves the given serial-ports list; for added ports a popup is shown while connecting and then (if not closed
//  by the user) the outcome (an ESP32 module without timer firmware is offered for flash-update); 'done_fn(result)' is called when finished;
//  if 'add_flag' then the given ports are added to the configured ones; if 'remove_flag' then they are removed
function save_serial_ports_config(values, added, done_fn, add_flag, remove_flag) {
	var connecting_msg = null;
	if (added.length) {
		connecting_msg = show_serial_port_popup(
			__('Connecting to serial port {0}...').replace('{0}', added.join(', ')));
	}
	var data = {
		section: 'GENERAL',
		key: 'SERIAL_PORTS',
		value: values,
		add_flag: !!add_flag,
		remove_flag: !!remove_flag
	};
	emit_serial_port_request('set_config', data, function (result, lost_flag) {
		// the outcome is only shown if the 'Connecting' popup is still displayed
		var show_flag = close_serial_port_popup(connecting_msg);
		if (lost_flag) {
			if (show_flag) {
				show_serial_port_popup(__('The connection to the server was lost. Check whether serial port {0} was added.').replace('{0}', added.join(', ')));
			}
		} else if (result && result.rejected == 'race') {
			if (show_flag || !connecting_msg) {
				show_serial_port_popup(__('Serial ports cannot be added or removed while a race is running or not yet saved. Save or discard the race first, then try again.'));
			}
		} else if (show_flag) {
			var messages = [];
			var esp32_ports = (result && result.esp32_ports) || [];
			var failed_ports = ((result && result.failed) || []).filter(function (port) {
				return esp32_ports.indexOf(port) == -1;
			});
			if (failed_ports.length) {
				messages.push(__('Unable to connect to a node on serial port {0}; the port was not added.').replace('{0}', failed_ports.join(', ')));
			}
			if (result && result.denied_msgs) {
				messages = messages.concat(result.denied_msgs.map(function (msg) { return msg + '.'; }));
			}
			if (result && result.restart_ports && result.restart_ports.length) {
				messages.push(__('Serial port {0} was added, but the server must be restarted to finish setting it up.').replace('{0}', result.restart_ports.join(', ')));
			}
			if (messages.length) {
				show_serial_port_popup(messages.join(' '));
			}
			if (esp32_ports.length) {
				confirm_esp32_flash_update(esp32_ports[0]);
			}
		}
		if (done_fn) {
			done_fn(result);
		}
	});
}

// asks before setting up an ESP32 module (without timer firmware) for flash-update; on OK the port is
//  added and the Update Nodes page is shown, on Cancel the port is left out
function confirm_esp32_flash_update(port) {
	var popup_el = $('<div class="priority-message-interrupt popup serial-port-wide-popup">');
	popup_el.append($('<h2>').text(__('ESP32 Module Detected')));
	var content_el = $('<div class="popup-content">').appendTo(popup_el);
	content_el.append($('<p>').text(__('An ESP32 module without timer firmware was detected on serial port {0}. The module will be flash-updated with timer firmware.').replace('{0}', port)));
	var buttons_el = $('<p>').appendTo(content_el);
	$('<button type="button">').text(__('OK')).on('click', function () {
		$.magnificPopup.close();
		socket.emit('setup_esp32_fwupd_port', {port: port}, function (result) {
			if (result && result.ok) {
				window.location.href = '/updatenodes';
			} else if (result && result.rejected == 'race') {
				show_serial_port_popup(__('Serial ports cannot be added or removed while a race is running or not yet saved. Save or discard the race first, then try again.'));
			} else if (result && result.message) {
				show_serial_port_popup(result.message);
			} else {
				show_serial_port_popup(__('Unable to set up serial port {0} for flash-update.').replace('{0}', port));
			}
		});
	}).appendTo(buttons_el);
	buttons_el.append(' ');
	$('<button type="button" class="cancel">').text(__('Cancel')).appendTo(buttons_el);
	$.magnificPopup.open({
		items: {
			src: popup_el,
			type: 'inline',
		}
	});
}

// returns the text describing a port in the reply to 'list_serial_ports'
function get_serial_port_desc(port) {
	var desc = [];
	if (port.description) desc.push(port.description);
	if (port.serial_number) desc.push('S/N ' + port.serial_number);
	if (port.vid && port.pid) desc.push('VID:PID ' + port.vid + ':' + port.pid);
	return desc.join(', ');
}

// shows a popup listing the serial ports, with a button (labeled 'button_text') for each port not excluded
//  by 'skip_fn(port)' (which returns the text to show instead, or null), and an entry field for a port address
//  with the same button; 'select_fn(port)' is called on click
function show_serial_port_list_popup(title, button_text, skip_fn, select_fn) {
	var popup_el = $('<div class="popup serial-port-list-popup">');
	popup_el.append($('<h2>').text(title));
	var content_el = $('<div class="popup-content">').appendTo(popup_el);
	var list_el = $('<div>').appendTo(content_el);
	// last row of the port table, kept over list refreshes
	var entry_row = $('<tr class="serial-port-entry">');
	var entry_input = $('<input type="text" autocomplete="off" spellcheck="false">')
		.attr('placeholder', __('New port'))
		.attr('aria-label', __('New port'))
		.appendTo($('<td colspan="2">').appendTo(entry_row));
	var entry_btn = $('<button type="button">').text(button_text)
		.appendTo($('<td>').appendTo(entry_row));
	function select_entry() {
		var port = entry_input.val().trim();
		if (port) {
			$.magnificPopup.close();
			select_fn(port);
		}
		return false;
	}
	entry_btn.on('click', select_entry);
	entry_input.on('keydown', function (e) {
		if (e.key == 'Enter') {
			return select_entry();
		}
	});
	var buttons_el = $('<p>').appendTo(content_el);
	var refresh_btn = $('<button type="button">').text(__('Refresh')).on('click', function () {
		load_list();
		return false;
	}).appendTo(buttons_el);
	buttons_el.append(' ');
	$('<button type="button" class="cancel">').text(__('Cancel')).appendTo(buttons_el);
	$.magnificPopup.open({
		items: {
			src: popup_el,
			type: 'inline',
		}
	});
	load_list();

	// requests the serial ports and shows them in the list
	function load_list() {
		refresh_btn.prop('disabled', true);
		entry_row.detach();
		list_el.empty().append($('<p>').text(__('Loading...')));
		socket.emit('list_serial_ports', {}, function (msg) {
			refresh_btn.prop('disabled', false);
			list_el.empty();
			var table = $('<table class="serial-port-list-table">');
			if (!msg || !msg.ports || !msg.ports.length) {
				list_el.append($('<p>').text(msg ? __('No serial ports found') : __('Unable to list serial ports')));
				table.append(entry_row);
				$('<div class="table-wrap">').append(table).appendTo(list_el);
				return;
			}
			$('<tr>')
				.append($('<th>').text(__('Port')))
				.append($('<th>').text(__('Description')))
				.append($('<th>').append($('<span class="screen-reader-text">').text(__('Actions'))))
				.appendTo(table);
			msg.ports.forEach(function (port) {
				var row = $('<tr>').appendTo(table);
				$('<td>').append($('<code>').text(port.device)).appendTo(row);
				$('<td>').text(get_serial_port_desc(port)).appendTo(row);
				var action_cell = $('<td>').appendTo(row);
				var skip_text = skip_fn ? skip_fn(port) : null;
				if (skip_text) {
					action_cell.text(skip_text);
				} else {
					$('<button type="button">')
						.text(button_text)
						.attr('title', port.recommended)
						.attr('aria-label', button_text + ' ' + port.recommended)
						.on('click', function () {
							$.magnificPopup.close();
							select_fn(port.recommended);
						})
						.appendTo(action_cell);
				}
			});
			table.append(entry_row);
			$('<div class="table-wrap">').append(table).appendTo(list_el);
		});
	}
}

// lists the serial ports, with an 'Add' button for each that configures it (as on the Advanced Settings page)
function show_select_nodes_popup() {
	show_serial_port_list_popup(__('Select Nodes Port'), __('Add'), function (port) {
		return port.configured ? __('Configured') : null;
	}, function (port) {
		save_serial_ports_config([port], [port], null, true);
	});
}

// shows a popup with a 'Remove Port' button for each of the given serial ports that is still configured, and a link to the
//  serial ports on the Advanced Settings page
function show_remove_ports_popup(ports) {
	socket.emit('get_serial_port_status', {}, function (status) {
		ports = ports.filter(function (port) { return status && status[port]; });
		if (!ports.length) {
			return;
		}
		var popup_el = $('<div class="popup serial-port-wide-popup">');
		popup_el.append($('<h2>').text(__('Remove Serial Port')));
		var content_el = $('<div class="popup-content">').appendTo(popup_el);
		ports.forEach(function (port) {
			var text = __('Port {0} cannot be accessed, remove it?').replace('{0}', port);
			var nodes = status[port].nodes || [];
			if (nodes.length) {
				text += ' ' + __('Its nodes ({0}) will be removed, and any nodes after them will move up to the freed seats.')
					.replace('{0}', __('Node') + ' ' + nodes.join(', '));
			}
			content_el.append($('<p>').text(text));
			$('<button type="button" class="btn-danger">').text(__('Remove Port'))
				.attr('aria-label', __('Remove Port') + ' ' + port)
				.on('click', function () {
					$.magnificPopup.close();
					save_serial_ports_config([port], [], null, false, true);
				})
				.appendTo($('<p>').appendTo(content_el));
		});
		$('<p>')
			.append($('<a class="button-like" href="/advanced-settings#serial-port-setup">')
				.text(__('Hardware Settings')))
			.append(' ')
			.append($('<button type="button" class="cancel">').text(__('Cancel')))
			.appendTo(content_el);
		$.magnificPopup.open({
			items: {
				src: popup_el,
				type: 'inline',
			}
		});
	});
}

// 'Remove Port' link in the missing-port server message
$(document).on('click', '.remove-ports-link', function () {
	show_remove_ports_popup($(this).data('ports'));
	return false;
});

// 'Select Nodes' link in the "no receiver nodes found" server message
$(document).on('click', '.select-nodes-link', function () {
	show_select_nodes_popup();
	return false;
});

function update_system_message_display() {
	$('#message-count').html(system_messages.length);
	$('#message-queue').empty();
	if (system_messages.length) {
		for (var m in system_messages) {
			var sysmsg = system_messages[m];
			$('#message-queue').append('<li><div class="message">' + sysmsg + '</div><button class="no-style">×<span class="screen-reader-text"> dismiss</span></button></li>');
		}
	} else {
		$('#message-notification').prop('hidden', true);
	}
}

/* Restore a deleted race round, after a confirmation */
var restore_race_confirm_el = $('<div class="priority-message-interrupt popup">');
restore_race_confirm_el.append('<h2>' + __('Restore Race') + '</h2>');
restore_race_confirm_el.append('<div class="popup-content"><p class="restore-race-text"></p>' +
	'<p><button class="restore-race-confirm-btn">' + __('Restore') + '</button> ' +
	'<button class="cancel">' + __('Cancel') + '</button></p></div>');

function confirm_restore_deleted_race(deleted_race_id, label, on_confirm=false) {
	// the server checks the race can still be restored, and says why not, before the confirmation opens
	socket.emit('check_deleted_race', {'id': deleted_race_id}, function (reply) {
		if (!reply || !reply.ok) {
			return;
		}
		restore_race_confirm_el.find('.restore-race-text').text(__('Restore {0}?').replace('{0}', label));
		restore_race_confirm_el.find('.restore-race-confirm-btn').off('click').on('click', function () {
			$.magnificPopup.close();
			if (typeof on_confirm === 'function') {
				on_confirm();
			}
			socket.emit('restore_deleted_race', {'id': deleted_race_id});
		});
		$.magnificPopup.open({
			items: {
				src: restore_race_confirm_el,
				type: 'inline',
			}
		});
	});
}

// copies the text of the given element to the clipboard; 'done_fn' is called with true if successful
function copy_element_text(element, done_fn) {
	function copy_selection() {
		var range = document.createRange();
		range.selectNodeContents(element);
		var selection = window.getSelection();
		selection.removeAllRanges();
		selection.addRange(range);
		var ok_flag = false;
		try {
			ok_flag = document.execCommand('copy');
		} catch (ex) {
		}
		if (ok_flag) {
			selection.removeAllRanges();
		}  // (if not copied then text is left selected)
		done_fn(ok_flag);
	}
	if (navigator.clipboard && window.isSecureContext) {
		navigator.clipboard.writeText(element.textContent).then(function () { done_fn(true); }, copy_selection);
	} else {  // clipboard API is not available on plain HTTP pages
		copy_selection();
	}
}

// shows popup with details about server and host system
function show_server_details_popup() {
	socket.emit('get_server_details', {}, function (text) {
		if (!text) {
			return;
		}
		var popup_el = $('<div class="popup server-details-popup">');
		popup_el.append($('<h2>').text(__('Server Information')));
		var content_el = $('<div class="popup-content">').appendTo(popup_el);
		var text_el = $('<pre>').text(text).appendTo(content_el);
		var copy_btn = $('<button type="button">').text(__('Copy Text')).on('click', function () {
			copy_element_text(text_el[0], function (ok_flag) {
				copy_btn.text(ok_flag ? __('Copied') : __('Unable to copy'));
				setTimeout(function () { copy_btn.text(__('Copy Text')); }, 2000);
			});
		});
		$('<p>')
			.append(copy_btn)
			.append(' ')
			.append($('<button type="button" class="cancel">').text(__('Close')))
			.appendTo(content_el);
		$.magnificPopup.close();  // close 'About' popup
		$.magnificPopup.open({
			items: {
				src: popup_el,
				type: 'inline',
			}
		});
	});
}

$(document).on('click', '#server-details-button', show_server_details_popup);

function init_popup_generics() {
	$('.open-mfp-popup').magnificPopup({
		type:'inline',
		midClick: true,
	});
}

function get_default_articulate_voice() {
	var voices = $().articulate('getVoices');
	for (var i in voices) {
		var voice = voices[i]
		if (voice && voice.name && voice.name.includes && voice.name.includes('English')) {
			return voice.name;
		}
	}
	return null;
}

// restore local settings
rotorhazard.voice_language = get_default_articulate_voice();  // set initial default voice
rotorhazard.restoreData();

// Keep open Run and Marshal tabs in sync before they save other settings.
window.addEventListener('storage', function(event) {
	if (event.key === 'rotorhazard.require_hotkey_modifiers') {
		rotorhazard.require_hotkey_modifiers = event.newValue === 'true';
		const checkbox = document.getElementById('require_hotkey_modifiers');
		if (checkbox) {
			checkbox.checked = rotorhazard.require_hotkey_modifiers;
		}
	}
});

// push settings into the speech plugin (so the audio-sliders settings are applied on all pages)
if (typeof jQuery != 'undefined') {
	$().articulate('volume', rotorhazard.voice_volume);
	$().articulate('rate', rotorhazard.voice_rate);
	$().articulate('pitch', rotorhazard.voice_pitch);
}

if (typeof jQuery != 'undefined') {
jQuery(document).ready(function($){
	// display admin options
	if (rotorhazard.admin) {
		$('*').removeClass('admin-hide');
	}

	// populate SVG logo
	$('.rh-logo').html(svg_asset.logo);

	// header collapsing (hamburger)
	if ($('#nav-main').length) {
		$('#timer-name').after('<button class="hamburger">' + __('Menu') + '</button>');

		$('.hamburger').on('click', function(event) {
			if ($('body').hasClass('nav-over')) {
				$('#header-extras').css('display', '');
				$('#nav-main').css('display', '');
				$('body').removeClass('nav-over');
			} else {
				$('#header-extras').show();
				$('#nav-main').show();
				$('body').addClass('nav-over');
			}
		});

		$('.hamburger').on('mouseenter', function(event){
			$('#header-extras').show();
			$('#nav-main').show();
			setTimeout(function(){
				$('body').addClass('nav-over');
			}, 1);
		});

		$('body>header').on('mouseleave', function(event){
			$('#header-extras').css('display', '');
			$('#nav-main').css('display', '');
			$('body').removeClass('nav-over');
		});

		$(document).on('click', function(event) {
			if (!$(event.target).closest('body>header').length) {
				$('#header-extras').css('display', '');
				$('#nav-main').css('display', '');
				$('body').removeClass('nav-over');
			}
		});

		// Accessible dropdown menu
		$('#nav-main>ul').setup_navigation();

		var $menu = $('#menu'),
			$menulink = $('.menu-link'),
			$menuTrigger = $('.has-subnav > a');

		$menulink.click(function(e) {
			e.preventDefault();
			$menulink.toggleClass('active');
			$menu.toggleClass('active');
		});

		$menuTrigger.click(function(e) {
			e.preventDefault();
			var $this = $(this);
			$this.toggleClass('active').next('ul').toggleClass('active');
		});
	}

	// responsive tables
	$('table').wrap('<div class="table-wrap">');

	// Panel collapsing

	$(document).on('click', '.collapsing .panel-header', function() {
		var thisitem = $(this).parent();
		var this_id = thisitem.attr('id')
		if (thisitem.hasClass('open')) {
			thisitem.removeClass('open');
			thisitem.children('.panel-content').stop().slideUp();
			if (this_id) {
				rotorhazard.panelstates[this_id] = false;
			}
		} else {
			thisitem.addClass('open');
			thisitem.children('.panel-content').stop().slideDown();
			if (this_id) {
				rotorhazard.panelstates[this_id] = true;
			}
		}
	});

	if ($('.collapsing').length) {
		$('.collapsing').each(function(){
			var el = $(this)
			$(el).addClass('active');

			el.find('.panel-content').hide();
			el.find('.panel-header>*').wrapInner('<button class="no-style">');
		});

		if(window.location.hash) {
			var panel = $(window.location.hash);
			if (panel.length && panel.children().hasClass('panel-header')) {
				panel.addClass('open').find('.panel-content').show();
				location.hash = window.location.hash;
			}
		}
	}

	// Popup generics
	init_popup_generics();

	$(document).on('click', '.cancel', function(el) {
		$.magnificPopup.close();
	});

	// startup socket connection
	socket = io.connect(location.protocol + '//' + document.domain + ':' + location.port);

	// audio plays in one tab per machine: the most recently viewed one
	socket.on('connect', function () {
		audioOwnerConfirmed = false;
		claimAudio(audioWasOwner() || document.visibilityState == 'visible');
	});

	socket.on('audio_owner', function (msg) {
		clearTimeout(audioOwnerReplyTimer);
		audioOwnerConfirmed = true;
		if (audioOwnerFlag && !msg.owner) {  // another tab took over
			clearSpeakQueue();
		}
		audioOwnerFlag = Boolean(msg.owner);
		try {
			sessionStorage.setItem('rh_audio_owner', audioOwnerFlag ? '1' : '');
		} catch (e) {}
	});

	$(document).on('visibilitychange', function () {
		if (document.visibilityState == 'visible') {
			claimAudio(true);
		}
	});

	$(window).on('focus', function () {
		claimAudio(true);
	});

	globalAudioCtx.addEventListener('statechange', function () {
		if (globalAudioCtx.state == 'running' && document.visibilityState == 'visible') {
			claimAudio(true);
		}
	});

	// reconnect when visibility is regained
	$(document).on('visibilitychange', function(){
		if (!document['hidden']) {
			if (!socket.connected) {
 				socket.connect();
			}
		}
	});

	// display socket status
	function socket_listener() {
		if (socket.connected) {
			$('.socket-warning').slideUp();
		} else {
			$('.socket-warning').slideDown();
		}
	}
	setInterval(socket_listener, 1000);

	// popup messaging
	socket.on('priority_message', function (msg) {
		if (!msg.admin_only || rotorhazard.admin) {
			push_message(msg.message, msg.interrupt);
		}
	});

	$(document).on('click', 'a.restore-deleted-race-link', function (event) {
		event.preventDefault();
		confirm_restore_deleted_race($(this).data('id'), $(this).data('label'));
	});

	// speech pushed from the server
	socket.on('phonetic_text', function (msg) {
		if (!speakServerTextFlag) {
			return;
		}
		if (msg.winner_flag) {
			if (rotorhazard.beep_race_winner_declared) {
				speak(WINNER_FLAG_CHAR);
			}
			rotorhazard.winner_declared_flag = true;
		}
		if (msg.text) {
			if (!msg.domain || rotorhazard['voice_' + msg.domain]) {
				speak('<div class="speech">' + __l(msg.text) + '</div>', msg.priority);
			}
		}
		if (msg.resume_queue) {  // the awaited reply arrived, so stop holding the queue
			resumeSpeakQueue();
		}
	});

	// process the speak queue
	socket.on('heartbeat', function (msg) {
		if (speakQueuePausedFlag) {
			return;
		}
		if (speakObjsQueue.length > 0) {
			var isSpeakingFlag = $().articulate('isSpeaking');
			if (checkSpeakQueueFlag) {
				if (!isSpeakingFlag) {
					var obj = speakObjsQueue.shift();
					if (speakObjsQueue.length > 0) {  //if more items in queue then
						checkSpeakQueueFlag = false;  //don't check again until speaking begins
						checkSpeakQueueCntr = 10;     //set timeout counter to make sure the wait is not indefinite
					}
					if (!doSpeak(obj)) {                  //if speaking not triggered then
						checkSpeakQueueFlag = true;       //don't wait for it
					}
				}
			}  //make sure previous speak has started before checking queue again (up to timeout)
			else if (isSpeakingFlag || --checkSpeakQueueCntr <= 0) {
				checkSpeakQueueFlag = true;
				checkSpeakQueueCntr = 0;
			}
		}
	});

	socket.on('pause_speaking_queue', function (msg) {
		pauseSpeakQueue(msg ? msg.timeout : undefined);
	});

	socket.on('resume_speaking_queue', function () {
		resumeSpeakQueue();
	});

	socket.on('clear_priority_messages', function () {
		clear_system_messages();
	});

	// server time sync, needed before the race clock can run; every page does it so the
	//  clock and its tones work wherever the browser is sitting
	rotorhazard.pi_time_request = window.performance.now();
	socket.emit('get_pi_time');

	socket.on('pi_time', function (msg) {
		var max_samples = 10;
		var response_time = window.performance.now();
		var server_delay = response_time - rotorhazard.pi_time_request;
		var server_oneway = server_delay ? server_delay / 2 : server_delay;

		var server_time_differential = {
			'differential': (msg.pi_time_s * 1000) - response_time - server_oneway, // convert seconds (pi) to millis (JS)
			'response': parseFloat(server_delay)
		}

		// store sync sample
		rotorhazard.server_time_differential_samples.push(server_time_differential);

		// sort stored samples
		rotorhazard.server_time_differential_samples.sort(function(a, b){
			return a.response - b.response;
		})

		// remove unusable samples
		var diff_min = rotorhazard.server_time_differential_samples[0].differential - rotorhazard.server_time_differential_samples[0].response
		var diff_max = rotorhazard.server_time_differential_samples[0].differential + rotorhazard.server_time_differential_samples[0].response

		rotorhazard.server_time_differential_samples = rotorhazard.server_time_differential_samples.filter(function(value, index, array) {
			return value.differential >= diff_min && value.differential <= diff_max;
		});

		// get filtered value
		var a = [];
		for (var i in rotorhazard.server_time_differential_samples) {
			a.push(rotorhazard.server_time_differential_samples[i].differential);
		}
		rotorhazard.server_time_differential = median(a);

		// pass current sync to timers
		rotorhazard.timer.race.sync();
		rotorhazard.timer.deferred.sync();

		// continue sampling for sync to improve accuracy
		if (rotorhazard.server_time_differential_samples.length < max_samples) {
			setTimeout(function(){
				rotorhazard.pi_time_request = window.performance.now();
				socket.emit('get_pi_time');
			}, (Math.random() * 500) + 250); // 0.25 to 0.75s delay
		}

		// update server info
		var a = Infinity;
		for (var i in rotorhazard.server_time_differential_samples) {
			a = Math.min(a, rotorhazard.server_time_differential_samples[i].response);
		}
		rotorhazard.sync_within = Math.ceil(a);

		$('#server-lag').html('<p>Sync quality: within ' + rotorhazard.sync_within + 'ms (' + rotorhazard.server_time_differential_samples.length + '/' + max_samples + ' samples)</p>');

		if (
			(max_samples >= 10 && SYNC_WARNING_THRESHOLD_10 > rotorhazard.sync_within) ||
			(max_samples >= 3 && SYNC_WARNING_THRESHOLD_3 > rotorhazard.sync_within) ||
			SYNC_WARNING_THRESHOLD_1 > rotorhazard.sync_within) {
			rotorhazard.has_server_sync = true;
			if (!rotorhazard.timer.running()) {
				$('.timing-clock .warning').hide();
			}
		} else {
			$('.timing-clock .warning .value').text(rotorhazard.sync_within + 'ms');
		}
	});

	// race clock, driven here so every page runs it and sounds the tones
	socket.on('stage_ready', function (msg) {
		race_timer_kickoff(msg);
	});

	socket.on('stop_timer', function () {
		rotorhazard.timer.race.stop();
	});

	// picks up a race already under way when the page loads; later starts arrive
	//  as 'stage_ready', so this fires once
	socket.on('race_status', function (msg) {
		if (raceTimerResumeCheck) {
			raceTimerResumeCheck = false;
			if (msg.race_status == 1 || msg.race_status == 3) {
				race_timer_kickoff(msg);
			}
		}
	});

	$(document).on('click', '#message-dismiss-all', function(el){
		clear_system_messages();
	});

	$(document).on('click', '#message-queue button', function(el){
		var index = $(this).parent().index();
		system_messages.splice(index, 1);
		update_system_message_display();
	});

	function clear_system_messages() {
		system_messages = [];
		update_system_message_display();
		$.magnificPopup.close();
	}

	document.onkeyup = function(e) {
		if (e.which == 27) {
			if ($('#banner-msg').is(':visible')) {
				$('#banner-msg').slideUp(400, function(){
					standard_message_queue.shift()
					if (standard_message_queue.length) {
						get_standard_message()
					}
				});
			}
		}
	};

	// hard reset
	socket.on('database_restore_done', function (msg) {
		location.reload();
	});

	// server restart
	$('button#restart_server').click(function (event) {
		socket.emit('restart_server');
		return false;
	});

	socket.on('restart_required', function (msg) {
		$('.restart-warning').slideDown();
	});

	$('button#cancel_restart_required').click(function (event) {
		socket.emit('cancel_restart_required');
		return false;
	});

	$(document).on('click', 'button.clear-errors-logged', function (event) {
		socket.emit('clear_errors_logged');
		return false;
	});

	socket.on('restart_not_required', function (msg) {
		$('.restart-warning').slideUp();
	});

	// load needed data from server when required
	socket.on('load_all', function (msg) {
		if (!reloading) {
			if (rotorhazard.server_instance_token && rotorhazard.server_instance_token != msg.server_instance_token) {
				setTimeout(() => {  // do delay to avoid possible race condition
					reloading = false;
					location.reload(true);
				}, 500);
				reloading = true;
				rotorhazard.server_instance_token = null;  // make sure we don't end up in a refresh loop
			} else {
				rotorhazard.server_instance_token = msg.server_instance_token;
				if (typeof(data_dependencies) != "undefined") {
					socket.emit('load_data', {'load_types': data_dependencies, 'voice_language': rotorhazard.voice_string_language});
				}
			}
		}
	});

	socket.on('refresh_page', function (msg) {
		location.reload(true);
	});

	// store language strings
	socket.on('all_languages', function (msg) {
		Object.assign(rotorhazard.language_strings, msg.languages);
	});
});
}

/* Leaderboards */
function format_top_speed(speed) {
	if (speed === null || typeof(speed) === 'undefined')
		return '&#8212;';
	return speed.toFixed(2);
}

function format_avg_speed(row) {
	if (!row.speed_count)
		return '&#8212;';
	return (row.speed_total / row.speed_count).toFixed(2);
}

function format_source_text(source) {
	if (!source)
		return 'None';
	if (source.round)
		return source.displayname + ' / ' + __('Round') + ' ' + source.round;
	return source.displayname;
}

function format_lap_source_text(source) {
	// source text plus the lap(s) of that race the value comes from
	var text = format_source_text(source);
	if (!source)
		return text;
	if (source.lap_start && source.lap_end) {
		if (source.lap_start == source.lap_end)
			return text + ' / ' + __('Lap') + ' ' + source.lap_start;
		return text + ' / ' + __('Laps') + ' ' + source.lap_start + '-' + source.lap_end;
	}
	if (source.lap)
		return text + ' / ' + __('Lap') + ' ' + source.lap;
	return text;
}

function sort_by_top_speed(leaderboard) {
	// ranked copies for the "Fastest Speeds" board, pilots without a speed omitted
	var rows = [];
	for (var i in leaderboard) {
		if (leaderboard[i].top_speed != null) {
			rows.push(Object.assign({}, leaderboard[i]));
		}
	}
	rows.sort(function(a, b){ return b.top_speed - a.top_speed; });
	var last_speed = null;
	var last_position = null;
	for (var i = 0; i < rows.length; i++) {
		rows[i].position = (rows[i].top_speed === last_speed) ? last_position : i + 1;
		last_speed = rows[i].top_speed;
		last_position = rows[i].position;
	}
	return rows;
}

function build_leaderboard(leaderboard, display_type, meta, display_starts=false, display_avg_speed=false, display_top_speed=false) {
	if (typeof(display_type) === 'undefined')
		var display_type = 'by_race_time';
	if (typeof(meta) === 'undefined') {
		var meta = new Object;
		meta.team_racing_mode = RACING_MODE_INDV;
		meta.start_behavior = 0;
		meta.consecutives_count = 0;
		meta.primary_leaderboard = null;
	}

	if (display_type == 'round') {
		var show_points = true;
	} else {
		var show_points = false;
	}

	if (meta.start_behavior == 2) {
		var total_label = __('Laps Total');
	} else {
		var total_label = __('Total');
	}

	var twrap = $('<div class="responsive-wrap">');
	var table = $('<table class="leaderboard">');
	var header = $('<thead>');
	var header_row = $('<tr>');
	header_row.append('<th class="pos"><span class="screen-reader-text">' + __('Rank') + '</span></th>');
	header_row.append('<th class="pilot">' + __('Pilot') + '</th>');
	if (meta.team_racing_mode == RACING_MODE_TEAM) {
		header_row.append('<th class="team">' + __('Team') + '</th>');
	}
	if (display_starts == true) {
		header_row.append('<th class="starts">' + __('Starts') + '</th>');
	}
	if (display_type == 'by_race_time' ||
		display_type == 'heat' ||
		display_type == 'round' ||
		display_type == 'current') {
		header_row.append('<th class="laps">' + __('Laps') + '</th>');
		header_row.append('<th class="total">' + total_label + '</th>');
		header_row.append('<th class="avg">' + __('Avg.') + '</th>');
		if (display_avg_speed && meta.speed_data) {
			header_row.append('<th class="avg-speed">' + __('Avg. Speed') + '</th>');
		}
	}
	if (display_type == 'by_fastest_lap' ||
		display_type == 'heat' ||
		display_type == 'round' ||
		display_type == 'current') {
		header_row.append('<th class="fast">' + __('Fastest') + '</th>');
		if (display_type == 'by_fastest_lap') {
			header_row.append('<th class="source">' + __('Source') + '</th>');
		}
	}
	if (display_type == 'by_fastest_speed') {
		header_row.append('<th class="speed">' + __('Top Speed') + '</th>');
		header_row.append('<th class="source">' + __('Source') + '</th>');
	}
	if (display_type == 'by_consecutives' ||
		display_type == 'heat' ||
		display_type == 'round' ||
		display_type == 'current') {
		header_row.append('<th class="consecutive">' + __('Consecutive') + '</th>');
		if (display_type == 'by_consecutives') {
			header_row.append('<th class="source">' + __('Source') + '</th>');
		}
	}
	if (meta.speed_data &&
		(display_type == 'heat' ||
		display_type == 'round' ||
		(display_type == 'current' && display_top_speed))) {
		header_row.append('<th class="speed">' + __('Top Speed') + '</th>');
	}
	if (show_points && 'primary_points' in meta) {
		header_row.append('<th class="points">' + __('Points') + '</th>');
	}
	header.append(header_row);
	table.append(header);

	var body = $('<tbody>');

	for (var i in leaderboard) {
		var row = $('<tr>');
		row.data('entry', leaderboard[i]);  // lets a page enhance the cells, e.g. with links

		row.append('<td class="pos">'+ (leaderboard[i].position != null ? leaderboard[i].position : '-') +'</td>');
		row.append('<td class="pilot">'+ leaderboard[i].callsign +'</td>');
		if (meta.team_racing_mode == RACING_MODE_TEAM) {
			row.append('<td class="team">'+ leaderboard[i].team_name +'</td>');
		}
		if (display_starts == true) {
			row.append('<td class="starts">'+ leaderboard[i].starts +'</td>');
		}
		if (display_type == 'by_race_time' ||
		display_type == 'heat' ||
		display_type == 'round' ||
		display_type == 'current') {
			var lap = leaderboard[i].laps;
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';
			row.append('<td class="laps">'+ lap +'</td>');

			if (meta.start_behavior == 2) {
				var lap = leaderboard[i].total_time_laps;
			} else {
				var lap = leaderboard[i].total_time;
			}
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';
			row.append('<td class="total">'+ lap +'</td>');

			var lap = leaderboard[i].average_lap;
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';
			row.append('<td class="avg">'+ lap +'</td>');

			if (display_avg_speed && meta.speed_data) {
				row.append('<td class="avg-speed">'+ format_avg_speed(leaderboard[i]) +'</td>');
			}
		}
		if (display_type == 'by_fastest_lap' ||
		display_type == 'heat' ||
		display_type == 'round' ||
		display_type == 'current') {
			var lap = leaderboard[i].fastest_lap;
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';

			var el = $('<td class="fast">'+ lap +'</td>');

			var source = leaderboard[i].fastest_lap_source;
			var source_text = format_lap_source_text(source);

			if (source && (display_type == 'heat' || display_type == 'round')) {
				el.attr('title', source_text);
			}

			if ('min_lap' in rotorhazard
				&& rotorhazard.min_lap > 0
				&& leaderboard[i].fastest_lap_raw > 0
				&& (rotorhazard.min_lap * 1000) > leaderboard[i].fastest_lap_raw
				) {
				el.addClass('min-lap-warning');
			}

			row.append(el);

			if (display_type == 'by_fastest_lap') {
				row.append('<td class="source">'+ source_text +'</td>');
			}
		}
		if (display_type == 'by_fastest_speed') {
			var el = $('<td class="speed">'+ format_top_speed(leaderboard[i].top_speed) +'</td>');
			row.append(el);
			row.append('<td class="source">'+ format_lap_source_text(leaderboard[i].top_speed_source) +'</td>');
		}
		if (display_type == 'by_consecutives' ||
		display_type == 'heat' ||
		display_type == 'round' ||
		display_type == 'current') {
			var data = leaderboard[i];
			if (!data.consecutives || data.consecutives == '0:00.000') {
				lap = '&#8212;';
			} else {
				lap = data.consecutives_base + '/' + data.consecutives;
			}

			var el = $('<td class="consecutive">'+ lap +'</td>');

			var source = leaderboard[i].consecutives_source;
			var source_text = format_lap_source_text(source);

			if (source && (display_type == 'heat' || display_type == 'round')) {
				el.attr('title', source_text);
			}

			row.append(el);

			if (display_type == 'by_consecutives') {
				row.append('<td class="source">'+ source_text +'</td>');
			}
		}
		if (meta.speed_data &&
			(display_type == 'heat' ||
			display_type == 'round' ||
			(display_type == 'current' && display_top_speed))) {
			var el = $('<td class="speed">'+ format_top_speed(leaderboard[i].top_speed) +'</td>');
			var source = leaderboard[i].top_speed_source;
			if (source && (display_type == 'heat' || display_type == 'round')) {
				var source_text = format_lap_source_text(source);
				el.attr('title', source_text);
			}
			row.append(el);
		}

		if (show_points && 'primary_points' in meta) {
			row.append('<td class="points">' + leaderboard[i].points + '</td>');
		}
		body.append(row);
	}

	table.append(body);
	twrap.append(table);
	return twrap;
}
function build_team_leaderboard(leaderboard, display_type, meta) {
	if (typeof(display_type) === 'undefined')
		display_type = 'by_race_time';
	if (typeof(meta) === 'undefined') {
		meta = new Object;
		meta.team_racing_mode = RACING_MODE_TEAM;
		meta.consecutives_count = 0;
	}
	var coop_flag = (leaderboard.length == 1 && leaderboard[0].name == "Group")

	var twrap = $('<div class="responsive-wrap">');
	var table = $('<table class="leaderboard">');
	var header = $('<thead>');
	var header_row = $('<tr>');
	if (coop_flag) {
		header_row.append('<th class="team">' + __('Co-op') + '</th>');
	} else {
		header_row.append('<th class="pos"><span class="screen-reader-text">' + __('Rank') + '</span></th>');
		header_row.append('<th class="team">' + __('Team') + '</th>');
	}
	header_row.append('<th class="contribution">' + __('Contributors') + '</th>');
	if (display_type == 'by_race_time') {
		header_row.append('<th class="laps">' + __('Laps') + '</th>');
		header_row.append('<th class="total">' + __('Average Lap') + '</th>');
	}
	if (display_type == 'by_avg_fastest_lap') {
		header_row.append('<th class="fast">' + __('Average Fastest') + '</th>');
	}
	if (display_type == 'by_avg_consecutives') {
		header_row.append('<th class="consecutive">' + __('Average') + ' ' + meta.consecutives_count + ' ' + __('Consecutive') + '</th>');
	}
	header.append(header_row);
	table.append(header);

	var body = $('<tbody>');

	for (var i in leaderboard) {
		var row = $('<tr>');
		if (!coop_flag) {
			row.append('<td class="pos">'+ (leaderboard[i].position != null ? leaderboard[i].position : '-') +'</td>');
		}
		row.append('<td class="team">'+ leaderboard[i].name +'</td>');
		row.append('<td class="contribution">'+ leaderboard[i].contributing + '/' + leaderboard[i].members + '</td>');
		if (display_type == 'by_race_time') {
			var lap = leaderboard[i].laps;
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';
			row.append('<td class="laps">'+ lap +'</td>');

			var lap = leaderboard[i].average_lap;
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';
			row.append('<td class="total">'+ lap +'</td>');
		}
		if (display_type == 'by_avg_fastest_lap') {
			var lap = leaderboard[i].average_fastest_lap;
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';
			row.append('<td class="fast">'+ lap +'</td>');
		}
		if (display_type == 'by_avg_consecutives') {
			var lap = leaderboard[i].average_consecutives;
			if (!lap || lap == '0:00.000')
				lap = '&#8212;';
			row.append('<td class="consecutive">'+ lap +'</td>');
		}

		body.append(row);
	}

	table.append(body);
	twrap.append(table);
	return twrap;
}
function build_ranking(ranking) {
	var leaderboard = ranking.ranking;
	var meta = ranking.meta;

	if (!leaderboard || !meta?.rank_fields) {
		return $('<p>' + __(meta.method_label) + " " + __('did not produce a ranking.') + '</p>');
	}

	var twrap = $('<div class="responsive-wrap">');
	var table = $('<table class="leaderboard">');
	var header = $('<thead>');
	var header_row = $('<tr>');
	header_row.append('<th class="pos"><span class="screen-reader-text">' + __('Rank') + '</span></th>');
	header_row.append('<th class="pilot">' + __('Pilot') + '</th>');
	if ('team_racing_mode' in meta && meta.team_racing_mode == RACING_MODE_TEAM) {
		header_row.append('<th class="team">' + __('Team') + '</th>');
	}
	for (var f in meta.rank_fields) {
		field = meta.rank_fields[f];
		header_row.append('<th class="' + field.name + '">' + __(field.label) + '</th>');
	}
	header.append(header_row);
	table.append(header);

	var body = $('<tbody>');

	for (var i in leaderboard) {
		var row = $('<tr>');

		row.append('<td class="pos">'+ (leaderboard[i].position != null ? leaderboard[i].position : '-') +'</td>');
		row.append('<td class="pilot">'+ leaderboard[i].callsign +'</td>');
		if ('team_racing_mode' in meta && meta.team_racing_mode == RACING_MODE_TEAM) {
			row.append('<td class="team">'+ leaderboard[i].team_name +'</td>');
		}
		for (var f in meta.rank_fields) {
			field = meta.rank_fields[f];
			row.append('<td class="' + field.name + '">' + leaderboard[i][field.name] + '</td>');
		}
		body.append(row);
	}

	table.append(body);
	twrap.append(table);
	return twrap;
}
/* Frequency Table */
var freq = {
	// band/channel frequencies, filled in by the page layout from the server (frequencies.py)
	frequencies: {
	},
	getFObjbyFData: function(fData) {
		var keyNames = Object.keys(this.frequencies);

		if (fData.frequency == 0) {
			return {
				key: '—',
				fString: 0,
				band: null,
				channel: null,
				frequency: 0
			}
		}

		var fKey = "" + fData.band + fData.channel;
		if (fKey in this.frequencies) {
			if (this.frequencies[fKey] == fData.frequency) {
				return {
					key: fKey,
					fString: fKey + ':' + this.frequencies[fKey],
					band: fData.band,
					channel: fData.channel,
					frequency: fData.frequency
				}
			}
		}

		return this.findByFreq(fData.frequency)
	},
	getFObjbyKey: function(key) {
		var regex = /([A-Za-z]*)([0-9]*)/;
		var parts = key.match(regex);
		if (parts && parts.length == 3) {
			return {
				key: key,
				fString: key + ':' + this.frequencies[key],
				band: parts[1],
				channel: parts[2],
				frequency: this.frequencies[key]
			}
		}
		return false;
	},
	getFObjbyFString: function(fstring) {
		if (fstring == 0) {
			return {
				key: '—',
				fString: 0,
				band: null,
				channel: null,
				frequency: 0
			}
		}

		if (fstring == "n/a") {
			return {
				key: '**',
				fString: "n/a",
				band: null,
				channel: null,
				frequency: null
			}
		}
		var regex = /([A-Za-z]*)([0-9]*):([0-9]{4})/;
		var parts = fstring.match(regex);
		if (parts && parts.length == 4) {
			return {
				key: "" + parts[1] + parts[2],
				fString: fstring,
				band: parts[1],
				channel: parts[2],
				frequency: parts[3]
			}
		}
		return false;
	},
	getFObjbyKey: function(key) {
		var regex = /([A-Za-z]*)([0-9]*)/;
		var parts = key.match(regex);
		return {
			key: key,
			fString: key + ':' + this.frequencies[key],
			band: parts[1],
			channel: parts[2],
			frequency: this.frequencies[key]
		}
	},
	findByFreq: function(frequency) {
		if (frequency == 0) {
			return {
				key: '—',
				fString: 0,
				band: null,
				channel: null,
				frequency: 0
			}
		}
		var keyNames = Object.keys(this.frequencies);
		for (var i in keyNames) {
			if (this.frequencies[keyNames[i]] == frequency) {
				var fObj = this.getFObjbyKey(keyNames[i]);
				if (fObj) return fObj;
			}
		}
		return {
			key: '**',
			fString: "n/a",
			band: null,
			channel: null,
			frequency: frequency
		}
	},
	buildSelect: function() {
		var output = '<option value="0">' + __('Disabled') + '</option>';
		var keyNames = Object.keys(this.frequencies);
		for (var i in keyNames) {
			output += '<option value="' + keyNames[i] + ':' + this.frequencies[keyNames[i]] + '">' + keyNames[i] + ' ' + this.frequencies[keyNames[i]] + '</option>';
		}
		// shown when a seat is on a non-standard frequency, but never offered in the list
		output += '<option value="n/a" hidden>' + __('Custom') + '</option>';
		return output;
	},
	/*
	updateSelects: function() {
		for (var i in rotorhazard.nodes) {
			var freqExists = $('#f_table_' + i + ' option[value=' + rotorhazard.nodes[i].frequency + ']').length;
			if (freqExists) {
				$('#f_table_' + i).val(rotorhazard.nodes[i].frequency);
			} else {
				$('#f_table_' + i).val('n/a');
			}
		}
	},
	*/
	updateBlock: function(fObj, node_idx) {
		// populate channel block
		var channelBlock = $('.channel-block[data-node="' + node_idx + '"]');
		if (fObj === null || fObj.frequency == 0) {
			channelBlock.addClass('no-freq');
			channelBlock.children('.ch').html('—');
			channelBlock.children('.fr').html('');
			channelBlock.attr('title', '');
		} else {
			channelBlock.removeClass('no-freq');
			channelBlock.children('.ch').html(fObj.key);
			channelBlock.children('.fr').html(fObj.frequency);
			channelBlock.attr('title', fObj.frequency);
		}
	},
	updateBlocks: function() {
		// populate channel blocks
		for (var i in rotorhazard.nodes) {
			this.updateBlock(rotorhazard.nodes[i].fObj, i);
		}
		this.updateBlock(null, null);
	}
}

/* Color picker */
var color_picker_el = $('<div id="color-picker" class="popup">');
color_picker_el.append('<h2>' + __('Select Color') + '</h2>');
color_picker_el.append('<div id="color-picker-swatch">');
color_picker_el.append('<input type="range" id="color-picker-hue" min="0" max="359">');
color_picker_el.append('<input type="range" id="color-picker-sat" min="0" max="100">');
color_picker_el.append('<input type="range" id="color-picker-lum" min="25" max="100">');
color_picker_el.append('<input type="text" id="color-picker-hex" maxlength="7">');
color_picker_el.append('<button id="color-picker-confirm">' + __('Select') + '</button>');

function color_picker(loadColor=false, callback=false) {
	$.magnificPopup.open({
		items: {
			src: color_picker_el,
			type: 'inline',
		},
		closeOnBgClick: false,
		showCloseBtn: false,
		enableEscapeKey: true,
		callbacks: {
			open: function() {
				if (loadColor) {
					$('#color-picker-hex').val(loadColor)
					hslObj = hexToHsl(loadColor)
					$('#color-picker-hue').val(hslObj.h)
					$('#color-picker-sat').val(hslObj.s)
					$('#color-picker-lum').val(hslObj.l)
				} else {
					$('#color-picker-hue').val(212)
					$('#color-picker-sat').val(100)
					$('#color-picker-lum').val(50)
				}
				$('html').css('--color-picker-hue', $('#color-picker-hue').val());
				$('html').css('--color-picker-sat', $('#color-picker-sat').val() + '%');
				$('html').css('--color-picker-lum', $('#color-picker-lum').val() + '%');
			},
			beforeClose: function() {
				var hex = $('#color-picker-hex').val();
				if (typeof callback === 'function') {
					callback(hex);
				}
			}
		}
	});
}

$(document).on('input', '#color-picker-hue', function (event) {
	$('html').css('--color-picker-hue', $('#color-picker-hue').val());
	var hue = $('#color-picker-hue').val();
	var sat = $('#color-picker-sat').val();
	var lum = $('#color-picker-lum').val();
	$('#color-picker-hex').val(hslToHex(hue, sat, lum));
});

$(document).on('input', '#color-picker-sat', function (event) {
	$('html').css('--color-picker-sat', $('#color-picker-sat').val() + '%');
	var hue = $('#color-picker-hue').val();
	var sat = $('#color-picker-sat').val();
	var lum = $('#color-picker-lum').val();
	$('#color-picker-hex').val(hslToHex(hue, sat, lum));
});

$(document).on('input', '#color-picker-lum', function (event) {
	$('html').css('--color-picker-lum', $('#color-picker-lum').val() + '%');
	var hue = $('#color-picker-hue').val();
	var sat = $('#color-picker-sat').val();
	var lum = $('#color-picker-lum').val();
	$('#color-picker-hex').val(hslToHex(hue, sat, lum));
});

$(document).on('change', '#color-picker-hex', function (event) {
	var regex = /^(#?)([0-9A-F]{6})$/i;
	var input = $('#color-picker-hex').val()
	if (regex.test(input)) {
		var loadColor = input.match(regex)[2];
		hslObj = hexToHsl(loadColor)
		$('#color-picker-hue').val(hslObj.h)
		$('#color-picker-sat').val(hslObj.s)
		$('#color-picker-lum').val(hslObj.l)
		if (!input.match(regex)[1]) {
			$('#color-picker-hex').val('#' + input);
		}
	} else {
		$('#color-picker-hue').val(0);
		$('#color-picker-sat').val(0);
		$('#color-picker-lum').val(50);
		$('#color-picker-hex').val('');
	}
	$('html').css('--color-picker-hue', $('#color-picker-hue').val());
	$('html').css('--color-picker-sat', $('#color-picker-sat').val() + '%');
	$('html').css('--color-picker-lum', $('#color-picker-lum').val() + '%');
});

$(document).on('click', '#color-picker-confirm', function(){
	$.magnificPopup.close();
})

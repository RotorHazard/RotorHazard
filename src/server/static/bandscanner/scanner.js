/* Band Scanner page */

/* Bar graph of RSSI by frequency, drawn on the given canvas; calls 'on_select(freq)' when a bar is clicked */
function BandScanGraph(canvas, on_select) {
	const MARGIN_MHZ = 20;  // space at each side of the bars
	const PEAK_MIN_RISE = 15;  // peaks are shown if at least this far above the noise floor (the median level)
	const CLOSE_MHZ = 10;  // frequencies this close get the same signal, and are treated as one peak
	const PREFERRED_BANDS = 'RFL';  // for choosing between close frequencies with the same RSSI
	const MOVE_SCANS = 9;  // with fast scans, the peak moves to a close frequency if its median over this many scans
	const MOVE_RISE = 3;  //  is at least this much higher
	const FAST_MOVE_SCANS = 3;  //  or if it is, for this many scans in a row
	const FAST_MOVE_RISE = 10;  //  at least this much higher
	const SECOND_SCANS = 5;  // with fast scans, the second channel is chosen using the median over this many scans
	const SECOND_SHOW_RSSI = 5;  // a channel close to the peak is also shown if its RSSI is no further below than this
	const SECOND_HIDE_RSSI = 8;  //  and is then shown until it is further below than this
	const SECOND_MOVE_RISE = 3;  //  or until another one is at least this much higher
	const DEFAULT_TOP_RSSI = 200;  // upper limit of the graph
	const PAD = {left: 36, right: 10, top: 8, bottom: 22};
	const HISTORY_MS = 10000;  // time for the gray bar of a past peak to lower
	const HISTORY_DRAW_MS = 200;
	const LIGHT_COLORS = {background: '#fff', bar: '#000', past: '#f0f0f0', grid: '#ccc', axis: '#666', label: '#333',
		peak_label: '#000', highlight: '#0d0', position: 'rgb(40, 110, 220)'};
	const DARK_COLORS = {background: '#1e1e1e', bar: '#9a9a9a', past: '#383838', grid: '#444', axis: '#999', label: '#ccc',
		peak_label: '#eee', highlight: '#0d0', position: 'rgb(90, 160, 255)'};
	const dark_mode = window.matchMedia('(prefers-color-scheme: dark)');
	var freqs = [];
	var values = {};
	var prev_values = {};  // from the scan pass before
	var fast_scans = false;  // true if a peak needs to be there on two scan passes, and more to move to a close frequency
	var past_peaks = {};  // for each frequency with a gray bar: its starting level, the level it lowers to, and start time
	var history_timer = null;
	var names = {};
	var bar_mhz = 10;
	var highlight = null;
	var position = null;
	var peak = null;  // from the last 'getPeak()'
	var rivals = {};  // for frequencies close to the peak: how they compare to it
	var second = null;  // channel shown along with the peak
	var recent_values = {};  // for each frequency: those from the last scans (only with fast scans)
	var scan_times = {};
	var top_rssi = DEFAULT_TOP_RSSI;  // raised (until the page is closed) if a higher RSSI is received

	// sets the frequencies to show (in order), with 'new_names' having the names of those that are channels; if
	//  'fast_scans_flag' then peaks are only shown if there on two scan passes in a row (so not for brief noise)
	this.setFreqs = function (new_freqs, new_names, new_bar_mhz, fast_scans_flag) {
		fast_scans = fast_scans_flag;
		position = null;
		freqs = new_freqs;
		names = new_names;
		bar_mhz = new_bar_mhz;
		highlight = null;
		peak = null;
	};
	this.clear = function () {
		values = {};
		prev_values = {};
		past_peaks = {};
		recent_values = {};
		scan_times = {};
		peak = null;
	};
	// sets the RSSI values for the given list of [frequency, RSSI]
	this.setValues = items => {
		const min_rssi = minPeakRssi();
		const floor = min_rssi - PEAK_MIN_RISE;
		const now = performance.now();
		items.forEach(item => {
			const [freq, rssi] = item;
			const prev = values[freq];
			// a peak, or any signal above twice the noise floor, that has gone down leaves a gray bar, unless there
			//  is a higher one
			const strong_flag = floor > 0 && prev > floor * 2;
			if (prev > rssi && (strong_flag || steadyLevel(freq) >= min_rssi) && prev > pastPeakLevel(freq, now)) {
				past_peaks[freq] = {level: prev, floor: floor, time: now};
			}
			prev_values[freq] = prev;
			values[freq] = rssi;
			if (rssi > top_rssi) {
				top_rssi = Math.ceil((rssi + 5) / 10) * 10;
			}
			if (fast_scans) {
				recent_values[freq] = (recent_values[freq] || []).concat(rssi).slice(-MOVE_SCANS);
			}
			const prev_time = scan_times[freq];
			scan_times[freq] = now;
			if (freq == peak) {
				closeFreqs().filter(other => isNearestScan(freq, prev_time, other)).forEach(compareToPeak);
			} else if (this.isClose(freq, peak) && isNearestScan(freq, prev_time, peak)) {
				compareToPeak(freq);
			}
		});
	};

	// returns the frequencies close to the peak
	const closeFreqs = () => freqs.filter(freq => freq != peak && this.isClose(freq, peak) && values[freq] != undefined);

	// returns true if the last scan of 'other' was nearer in time to the present scan of 'freq' than to the one before
	//  (so each scan of a frequency is compared to only one scan of the other, made at about the same time)
	function isNearestScan(freq, prev_time, other) {
		return scan_times[other] - (prev_time || 0) > scan_times[freq] - scan_times[other];
	}

	// returns the median of the RSSI values from the last 'count' scans
	function medianLevel(freq, count) {
		const sorted = recent_values[freq].slice(-count).sort((a, b) => a - b);
		return (sorted[(sorted.length - 1) >> 1] + sorted[sorted.length >> 1]) / 2;
	}

	// returns how much higher the given frequency is than the peak, for choosing the second channel
	function riseOverPeak(freq) {
		return fast_scans ? medianLevel(freq, SECOND_SCANS) - medianLevel(peak, SECOND_SCANS) : values[freq] - values[peak];
	}

	// compares the given frequency to the peak, after both were scanned
	function compareToPeak(freq) {
		const rival = rivals[freq] = rivals[freq] || {scans: 0, fast_scans: 0};
		rival.scans++;
		rival.fast_scans = values[freq] - values[peak] >= FAST_MOVE_RISE ? rival.fast_scans + 1 : 0;
		rival.rise = riseOverPeak(freq);
		rival.time = performance.now();
		rival.move_flag = fast_scans && (rival.fast_scans >= FAST_MOVE_SCANS || (rival.scans >= MOVE_SCANS &&
			medianLevel(freq, MOVE_SCANS) - medianLevel(peak, MOVE_SCANS) >= MOVE_RISE));
	}

	// returns the RSSI to use for finding peaks (the lower one of the last two passes if both are needed), or undefined
	function steadyLevel(freq) {
		if (!fast_scans) {
			return values[freq];
		}
		return prev_values[freq] == undefined ? undefined : Math.min(values[freq], prev_values[freq]);
	}

	// returns the present level of the gray bar for a past peak (0 if none)
	function pastPeakLevel(freq, now) {
		const past = past_peaks[freq];
		if (!past) {
			return 0;
		}
		const remaining = 1 - (now - past.time) / HISTORY_MS;
		return remaining > 0 ? past.floor + (past.level - past.floor) * remaining : 0;
	}
	this.getValue = function (freq) {
		return values[freq];
	};
	// removes the scan-position indicator (until the next 'sweepTo()')
	this.clearPosition = function () {
		position = null;
	};

	// moves the scan position to the given frequency, which was just scanned; the (old) values of those skipped since the
	//  position before are limited to the average of the scanned values on each side, so as not to look like peaks
	this.sweepTo = function (freq) {
		const idx = freqs.indexOf(freq);
		if (idx < 0) {
			return;
		}
		const prev_idx = position == null ? idx : freqs.indexOf(position);
		if (idx > prev_idx) {
			limitValues(prev_idx + 1, idx, (values[position] + values[freq]) / 2);
		} else if (idx < prev_idx) {  // new sweep; those at the ends of the band have a scanned value on one side only
			limitValues(prev_idx + 1, freqs.length, values[position]);
			limitValues(0, idx, values[freq]);
		}
		position = freq;
	};

	function limitValues(start_idx, end_idx, limit) {
		for (const freq of freqs.slice(start_idx, end_idx)) {
			if (values[freq] > limit) {
				values[freq] = Math.round(limit);
			}
		}
	}
	this.setHighlight = function (freq) {
		highlight = freq;
	};

	// returns the lowest RSSI to show as a peak
	function minPeakRssi() {
		const sorted = freqs.map(freq => values[freq]).filter(val => val != undefined).sort((a, b) => a - b);
		return sorted.length ? sorted[Math.floor(sorted.length / 2)] + PEAK_MIN_RISE : Infinity;
	}

	// returns true if the frequencies are close enough to be the same peak
	this.isClose = function (freq1, freq2) {
		return freq1 != null && freq2 != null && Math.abs(freq1 - freq2) <= CLOSE_MHZ;
	};

	// returns true if 'freq1' has a higher RSSI than 'freq2', or the same RSSI and is on a preferred band
	function isStronger(freq1, freq2) {
		return values[freq1] > values[freq2] || (values[freq1] == values[freq2] && bandRank(freq1) < bandRank(freq2));
	}

	// returns the strongest of the frequencies close to the given one, or the given one if none is stronger
	const strongestClose = (freq, min_rssi) => {
		return freqs.filter(other => this.isClose(other, freq) && steadyLevel(other) >= min_rssi).reduce(
			(result, other) => isStronger(other, result) ? other : result, freq);
	};

	// returns the frequency for the present peak to move to, or the present one if it is to stay there; with fast scans
	//  a peak on a channel only moves if another one is clearly better
	function nextPeak(min_rssi) {
		if (!fast_scans || !names[peak]) {
			return strongestClose(peak, min_rssi);
		}
		return freqs.filter(freq => rivals[freq] && rivals[freq].move_flag && steadyLevel(freq) >= min_rssi).reduce(
			(result, freq) => isStronger(freq, result) ? freq : result, peak);
	}

	// returns the strongest channel close to the peak that has about the same RSSI (or higher), or null if there is none
	this.getSecond = function () {
		const found = freqs.filter(freq => rivals[freq] && names[freq] &&
			rivals[freq].rise >= -(freq == second ? SECOND_HIDE_RSSI : SECOND_SHOW_RSSI));
		const rank = (freq1, freq2) => rivals[freq2].rise - rivals[freq1].rise || bandRank(freq1) - bandRank(freq2);
		const best = found.length ? found.sort(rank)[0] : null;
		if (!found.includes(second) || rivals[best].rise >= rivals[second].rise + SECOND_MOVE_RISE) {
			second = best;
		}
		return second;
	};

	// returns the order of preference for a frequency: preferred bands, then other channels, then those in between
	function bandRank(freq) {
		if (!names[freq]) {
			return PREFERRED_BANDS.length + 1;
		}
		const idx = PREFERRED_BANDS.indexOf(names[freq][0]);
		return idx < 0 ? PREFERRED_BANDS.length : idx;
	}

	// returns the frequency with the highest RSSI (the middle one if it is several wide), or null if none is
	//  far enough above the noise floor; if it is close to the previous one then 'nextPeak()' determines if it moves
	this.getPeak = function () {
		let best = -1;
		for (let i = 0; i < freqs.length; i++) {
			if (steadyLevel(freqs[i]) != undefined && (best < 0 || steadyLevel(freqs[i]) > steadyLevel(freqs[best]))) {
				best = i;
			}
		}
		const min_rssi = minPeakRssi();
		let new_peak = null;
		if (best >= 0 && steadyLevel(freqs[best]) >= min_rssi) {
			const center = freqs[plateauCenter(best)];
			const same_flag = this.isClose(peak, center) && steadyLevel(peak) >= min_rssi;
			new_peak = same_flag ? nextPeak(min_rssi) : strongestClose(center, min_rssi);
		}
		if (new_peak != peak) {
			changePeak(new_peak);
		}
		return peak;
	};

	function changePeak(new_peak) {
		const old_rises = {};
		// if the previous peak was scanned since they were compared then the comparisons from before are used
		if (rivals[new_peak] && rivals[new_peak].time < scan_times[peak]) {
			Object.keys(rivals).forEach(freq => old_rises[freq] = rivals[freq].rise - rivals[new_peak].rise);
			old_rises[peak] = -rivals[new_peak].rise;
		}
		peak = new_peak;
		second = null;
		rivals = {};
		closeFreqs().forEach(freq => rivals[freq] = {scans: 0, fast_scans: 0, time: performance.now(),
			rise: freq in old_rises ? old_rises[freq] : riseOverPeak(freq)});
	}

	// returns the index of the middle one of the equal values starting at the given index, or of the channel nearest
	//  to it if any of them is a channel
	function plateauCenter(first) {
		let last = first;
		while (last + 1 < freqs.length && steadyLevel(freqs[last + 1]) == steadyLevel(freqs[first])) {
			last++;
		}
		const middle = Math.floor((first + last) / 2);
		let result = middle;
		for (let i = first; i <= last; i++) {
			if (names[freqs[i]] && (!names[freqs[result]] || Math.abs(i - middle) < Math.abs(result - middle))) {
				result = i;
			}
		}
		return result;
	}

	// returns the frequencies to label: the local peaks, highest first, that are far enough apart
	const peakFreqs = min_gap_mhz => {
		const min_rssi = minPeakRssi();
		const found = [];
		for (let i = 0; i < freqs.length; i++) {
			const val = steadyLevel(freqs[i]);
			const prev = i > 0 ? steadyLevel(freqs[i - 1]) : undefined;
			if (val == undefined || val < min_rssi || (prev != undefined && prev >= val)) {
				continue;
			}
			let next = i + 1;
			while (next < freqs.length && steadyLevel(freqs[next]) == val) {
				next++;
			}
			if (next >= freqs.length || steadyLevel(freqs[next]) == undefined || steadyLevel(freqs[next]) < val) {
				found.push(freqs[plateauCenter(i)]);
			}
		}
		found.sort((a, b) => steadyLevel(b) - steadyLevel(a));
		const result = [];
		found.map(freq => this.isClose(freq, peak) ? peak : strongestClose(freq, min_rssi)).forEach(function (freq) {
			if (result.every(other => Math.abs(other - freq) >= min_gap_mhz)) {
				result.push(freq);
			}
		});
		return result;
	};

	function layout() {
		const width = canvas.clientWidth;
		const height = canvas.clientHeight;
		const min_mhz = freqs.length ? freqs[0] - MARGIN_MHZ : 5300;
		const max_mhz = freqs.length ? freqs[freqs.length - 1] + MARGIN_MHZ : 6000;
		const scale = (width - PAD.left - PAD.right) / (max_mhz - min_mhz);
		return {
			width: width, height: height, min_mhz: min_mhz, max_mhz: max_mhz, scale: scale,
			x: mhz => PAD.left + (mhz - min_mhz) * scale
		};
	}

	this.draw = () => {
		// (skipped while the page is hidden, and done when it is shown again)
		if (document.hidden) {
			clearTimeout(history_timer);
			return;
		}
		const ratio = window.devicePixelRatio || 1;
		canvas.width = Math.round(canvas.clientWidth * ratio);
		canvas.height = Math.round(canvas.clientHeight * ratio);
		const ctx = canvas.getContext('2d');
		ctx.scale(ratio, ratio);
		// (the stand-alone page sets 'data-theme', as its mode can be selected)
		const theme = document.documentElement.dataset.theme;
		const colors = (theme ? theme == 'dark' : dark_mode.matches) ? DARK_COLORS : LIGHT_COLORS;
		const geo = layout();
		const base_y = geo.height - PAD.bottom;
		const y = rssi => base_y - rssi / top_rssi * (base_y - PAD.top);

		ctx.fillStyle = colors.background;
		ctx.fillRect(0, 0, geo.width, geo.height);
		ctx.font = '12px sans-serif';
		ctx.textBaseline = 'middle';
		ctx.lineWidth = 1;

		// RSSI grid lines and labels
		for (let rssi = 0; rssi <= top_rssi; rssi += 20) {
			const line_y = Math.round(y(rssi)) + 0.5;
			ctx.strokeStyle = rssi ? colors.grid : colors.axis;
			ctx.beginPath();
			ctx.moveTo(PAD.left, line_y);
			ctx.lineTo(geo.width - PAD.right, line_y);
			ctx.stroke();
			ctx.fillStyle = colors.label;
			ctx.textAlign = 'right';
			ctx.fillText(rssi, PAD.left - 5, line_y);
		}

		// frequency labels
		const label_mhz = geo.scale * 50 >= 45 ? 50 : (geo.scale * 100 >= 45 ? 100 : 200);
		ctx.textAlign = 'center';
		ctx.strokeStyle = colors.axis;
		for (let mhz = Math.ceil(geo.min_mhz / label_mhz) * label_mhz; mhz <= geo.max_mhz; mhz += label_mhz) {
			const tick_x = Math.round(geo.x(mhz)) + 0.5;
			ctx.beginPath();
			ctx.moveTo(tick_x, base_y);
			ctx.lineTo(tick_x, base_y + 4);
			ctx.stroke();
			ctx.fillText(mhz, Math.min(tick_x, geo.width - 16), base_y + 13);
		}

		// bars, with those of past peaks behind and the highlighted one on top
		function drawBar(freq, color, level = values[freq]) {
			if (level != undefined) {
				const left = Math.round(geo.x(freq - bar_mhz / 2));
				const right = Math.round(geo.x(freq + bar_mhz / 2));
				ctx.fillStyle = color;
				ctx.fillRect(left, y(level), Math.max(right - left, 1), base_y - y(level));
			}
		}
		const now = performance.now();
		const past_freqs = freqs.filter(freq => pastPeakLevel(freq, now) > 0);
		past_freqs.forEach(freq => drawBar(freq, colors.past, pastPeakLevel(freq, now)));
		freqs.forEach(freq => drawBar(freq, colors.bar));
		if (freqs.includes(highlight)) {
			drawBar(highlight, colors.highlight);
		}

		// scan position
		if (position != null && freqs.includes(position)) {
			const pos_x = geo.x(position);
			ctx.fillStyle = colors.position;
			ctx.beginPath();
			ctx.moveTo(pos_x, base_y + 1);
			ctx.lineTo(pos_x - 6, base_y + 10);
			ctx.lineTo(pos_x + 6, base_y + 10);
			ctx.fill();
		}

		// peak labels
		ctx.fillStyle = colors.peak_label;
		peakFreqs(36 / geo.scale).forEach(freq => ctx.fillText(freq, geo.x(freq), Math.max(y(values[freq]) - 8, 7)));

		// keeps drawing while there are gray bars
		clearTimeout(history_timer);
		if (past_freqs.length) {
			history_timer = setTimeout(this.draw, HISTORY_DRAW_MS);
		}
	};
	document.addEventListener('visibilitychange', () => this.draw());
	dark_mode.addEventListener('change', () => this.draw());
	document.addEventListener('themechange', () => this.draw());

	canvas.addEventListener('click', function (event) {
		const geo = layout();
		const mhz = geo.min_mhz + (event.clientX - canvas.getBoundingClientRect().left - PAD.left) / geo.scale;
		let nearest = null;
		freqs.forEach(function (freq) {
			if (nearest == null || Math.abs(freq - mhz) < Math.abs(nearest - mhz)) {
				nearest = freq;
			}
		});
		if (nearest != null && values[nearest] != undefined) {
			on_select(nearest);
		}
	});
}

/* Returns the selector for light or dark mode (for the stand-alone page) */
function themeSelector() {
	const select = $('<select id="scan_theme" autocomplete="off">').append(
		[['light', __('Light')], ['dark', __('Dark')], ['', __('Automatic')]].map(item => $('<option>').val(item[0]).text(item[1])));
	select.val(rotorhazard.band_scan_theme).on('change', function () {
		rotorhazard.setTheme(select.val());
		$.magnificPopup.close();
	});
	return $('<p>').append($('<label for="scan_theme">').text(__('Light/dark mode') + ': '), select);
}

/* Shows a popup with information about the band scanner; 'server_flag' is true if the page is from a RotorHazard server */
function showScannerInfo(server_flag) {
	const DOC_NAME = 'Band%20Scanner.md';
	function link(url, text) {
		return $('<a target="_blank" rel="noopener">').attr('href', url).text(text);
	}
	const content_el = $('<div class="popup-content">').append(
		$('<p>').text(__('Shows the live signal levels (RSSI) across the 5.8 GHz band, to find which VTX channels are in use.')),
		$('<p id="scan_build">').text(__('Build') + ': ' + BAND_SCAN_BUILD),
		rotorhazard.setTheme ? themeSelector() : null,
		$('<p>').append(link(server_flag ? '/docs?d=' + DOC_NAME :
			'https://github.com/RotorHazard/RotorHazard/blob/main/doc/' + DOC_NAME, __('Documentation'))),
		$('<p>').append(link('https://github.com/RotorHazard/RotorHazard', __('RotorHazard on GitHub'))));
	$.magnificPopup.open({items: {src: $('<div class="popup scan-info-popup">').append($('<h2>').text(__('Band Scanner')), content_el), type: 'inline'}});
}

// text shown on the page, unless replaced by translated text given to 'setupBandScanner()'
const BAND_SCAN_TEXT = {
	node: 'Node',
	no_freq: 'no frequency',
	using: 'Using',
	mock_nodes: 'mock nodes',
	channel: 'Channel',
	mhz: 'MHz',
	rssi: 'RSSI',
	peak: 'Peak',
	selected: 'Selected',
	pause: 'Pause',
	resume: 'Resume',
	no_nodes: 'No nodes available for scanning',
	race: 'Scanning with this hardware is not available during a race',
	error: 'Scan error',
	local_port: 'local port',
	no_port: 'The local port needs to be reconnected',
	connecting: 'Connecting...',
	no_local: 'Use "Select Port" to choose an ESP32-C5 module or USB node plugged into this computer',
	no_serial: 'This browser does not support access to local serial ports (Web Serial)',
	no_secure: 'The browser does not allow access to local serial ports at this address; it needs to be "localhost" or "https:"'
};

/* Sets up the page; 'text' has the translated text and 'local_freqs' the frequencies for scanning with a local port;
   'socket' is null for the stand-alone page, which only scans with a local port; returns an object with
   'stopLocalScan()' */
function setupBandScanner(socket, text, local_freqs) {
	text = Object.assign({}, BAND_SCAN_TEXT, text);
	const PEAK_STEADY_MS = 500;
	var status = null;
	var server_status = null;
	var local_scan = null;  // set while using a node on a local port
	var local_type = 'node';
	var source_key = null;
	var paused = false;
	var selected_freq = null;  // bar clicked while paused
	var peak_freq = null;
	var peak_steady = false;
	var peak_timer = null;
	var value_rows = [];  // rows of the 'Values' tables
	var values_layout_key = null;
	var wake_lock = null;  // screen wake lock while scanning
	var wake_lock_pending = false;
	var bands = ['R', 'L', 'LR'].includes(rotorhazard.band_scan_bands) ? rotorhazard.band_scan_bands : 'R';
	const graph = new BandScanGraph(document.getElementById('scan_graph'), function (freq) {
		if (paused) {
			selected_freq = freq;
			refresh();
		}
	});

	function freqText(freq, name = status.freqs.find(item => item[0] == freq)[1]) {
		return (name ? name + ' \u00a0' : '') + freq + ' MHz \u00a0' + text.rssi + '=' + graph.getValue(freq);
	}

	// returns the text for the frequency shown below the graph, followed by the second channel (in parentheses) if
	//  there is one: another with the same frequency, or else one close to the peak
	function shownText(freq) {
		const same_name = status.freqs.find(item => item[0] == freq)[3];
		const second = freq == peak_freq && !same_name ? graph.getSecond() : null;
		const second_text = same_name ? freqText(freq, same_name) : (second == null ? '' : freqText(second));
		return (freq == peak_freq ? text.peak : text.selected) + ': ' + freqText(freq) + (second_text ? ' \u00a0(' + second_text + ')' : '');
	}

	// keeps track of the peak, which is only displayed after it is at the same frequency (or one close to it) for
	//  PEAK_STEADY_MS
	function updatePeak() {
		const peak = graph.getPeak();
		if (graph.isClose(peak, peak_freq)) {
			peak_freq = peak;
		} else if (peak != peak_freq) {
			peak_freq = peak;
			peak_steady = false;
			clearTimeout(peak_timer);
			peak_timer = setTimeout(function () {
				peak_steady = true;
				refresh();
			}, PEAK_STEADY_MS);
		}
		return peak_steady ? peak_freq : null;
	}

	// shows the given list of [frequency, RSSI] received from a scan
	function takeValues(values) {
		// (an ESP32-C5 measures several frequencies at once, and mock nodes are not scanned)
		if (status.type == 'node' && !status.mock_only) {
			values.forEach(function (item) {
				graph.setValues([item]);
				graph.sweepTo(item[0]);
			});
		} else {
			graph.setValues(values);
		}
		refresh();
	}

	// updates the display
	function refresh() {
		const peak = updatePeak();
		const shown = (paused && selected_freq != null) ? selected_freq : peak;
		graph.setHighlight(shown);
		graph.draw();
		$('#scan_peak').text(shown == null ? '' : shownText(shown));
		if ($('#scan_values').is(':visible')) {
			showValues(shown);
		}
	}

	// shows the levels of the channels, in as many tables beside each other as there is room for; the tables are only
	//  rebuilt if their layout changes (as doing so on each update would interfere with scrolling the page)
	function showValues(shown) {
		const VALUES_TABLE_EMS = 12.5;  // width of a table, including the space after it (as in the page's styles)
		const VALUES_MIN_ROWS = 5;
		const container = $('#scan_values');
		const items = shownItems().filter(item => item[1]);
		const table_width = VALUES_TABLE_EMS * parseFloat(container.css('font-size'));
		const count = Math.max(1, Math.min(Math.floor(container.width() / table_width), Math.ceil(items.length / VALUES_MIN_ROWS)));
		const layout_key = count + ':' + items.map(item => item[0]).join();
		if (layout_key != values_layout_key) {
			values_layout_key = layout_key;
			value_rows = [];
			const rows = Math.ceil(items.length / count);
			const tables = [];
			for (let pos = 0; pos < items.length; pos += rows) {
				const table = $('<table>');
				$('<tr>').append([text.channel, text.mhz, text.rssi].map(title => $('<th>').text(title))).appendTo(table);
				items.slice(pos, pos + rows).forEach(function (item) {
					const value_cell = $('<td>');
					const row = $('<tr>').append($('<td>').text(item[1]), $('<td>').text(item[0]), value_cell).appendTo(table);
					value_rows.push({freq: item[0], row: row, value_cell: value_cell});
				});
				tables.push(table);
			}
			container.empty().append(tables);
		}
		value_rows.forEach(function (entry) {
			const value = graph.getValue(entry.freq);
			entry.value_cell.text(value == undefined ? '-' : value);
			entry.row.toggleClass('scan-peak', entry.freq == shown);
		});
	}

	// returns the items of 'status.freqs' that are in the selected band(s)
	function shownItems(items = status.freqs) {
		return items.filter(item => [...bands].some(band => item[2].includes(band)));
	}

	function updateFreqs() {
		const names = {};
		status.freqs.forEach(item => names[item[0]] = item[1]);
		selected_freq = null;
		graph.setFreqs(shownItems().map(item => item[0]), names, status.type == 'esp32' ? 10 : 12, status.type == 'esp32');
	}

	function showStatus(new_status) {
		if (!new_status) {
			return;
		}
		status = new_status;
		if (status.state != 'scanning' || status.type != 'node' || paused) {
			graph.clearPosition();
		}
		const new_key = status.type + '|' + status.source;
		if (new_key != source_key) {
			source_key = new_key;
			graph.clear();
			updateFreqs();
		}

		const select = $('#scan_node').empty();
		status.nodes.forEach(function (item) {
			$('<option>').val(item[0]).text(text.node + ' ' + (item[0] + 1) + ' (' + (item[1] || text.no_freq) + ')').appendTo(select);
		});
		select.val(status.selected);
		$('#scan_node_select').toggle(status.type == 'node' && !status.mock_only && !status.local && status.nodes.length > 1);
		let using = '';
		if (status.local || status.type == 'esp32') {
			using = status.source;
		} else if (status.mock_only) {
			using = text.mock_nodes;
		} else if (status.nodes.length == 1) {
			using = select.find('option').text();
		}
		$('#scan_using').toggle(!!using).text(text.using + ' ' + using);

		const messages = {connecting: text.connecting, no_port: text.no_port, no_nodes: text.no_nodes, race: text.race, error: text.error + ': ' + status.error,
			no_local: text.no_local, no_serial: window.isSecureContext ? text.no_serial : text.no_secure};
		$('#scan_message').text(messages[status.state] || '').toggle(!!messages[status.state]);
		$('#scan_reconnect').toggle(status.state == 'no_port');
		$('#scan_pause, #scan_show_values').prop('disabled', ['no_nodes', 'no_local', 'no_serial'].includes(status.state));
		updateWakeLock();
		refresh();
	}

	// keeps the screen on while scanning (and not paused) with the page shown, where the browser supports it
	async function updateWakeLock() {
		const wanted = !!status && status.state == 'scanning' && !paused && !document.hidden;
		if (wanted && !wake_lock && !wake_lock_pending && navigator.wakeLock) {
			wake_lock_pending = true;
			try {
				const lock = await navigator.wakeLock.request('screen');
				// (the browser releases it when the page is hidden)
				lock.addEventListener('release', () => {
					if (wake_lock == lock) {
						wake_lock = null;
					}
				});
				wake_lock = lock;
				wake_lock_pending = false;
				updateWakeLock();  // (in case scanning stopped meanwhile)
			} catch (err) {
				wake_lock_pending = false;  // (not allowed, as when the battery is low; tried again on the next change)
			}
		} else if (!wanted && wake_lock) {
			const lock = wake_lock;
			wake_lock = null;
			lock.release().catch(() => {});
		}
	}

	function open() {
		if (socket) {
			socket.emit('band_scan_open', {paused: paused || !!local_scan, bands: bands}, showServerStatus);
		}
	}

	// shows that no local port is selected (on the stand-alone page)
	function showNoLocalPort() {
		showStatus({state: localSerial() ? 'no_local' : 'no_serial', type: local_type, freqs: local_freqs[local_type], nodes: [],
			local: true, source: ''});
	}

	function showServerStatus(new_status) {
		server_status = new_status || server_status;
		if (!local_scan) {
			showStatus(server_status);
		}
	}

	function setPaused(new_paused) {
		paused = new_paused;
		selected_freq = null;
		graph.clearPosition();
		$('#scan_pause').text(paused ? text.resume : text.pause);
		if (socket) {
			socket.emit('band_scan_pause', {paused: paused || !!local_scan});
		}
		updateWakeLock();
		refresh();
	}

	// scans with a node on the given local port, or with the server's nodes if 'key' is empty
	async function selectPort(port, key) {
		rotorhazard.band_scan_port = key;
		rotorhazard.saveData();
		const previous = local_scan;
		local_scan = key ? {stop: () => {}, abandon: () => {}} : null;  // (until the previous one has ended)
		const current = local_scan;
		setPaused(false);
		if (previous) {
			await previous.stop();
		}
		if (local_scan != current) {  // another one was selected meanwhile
			return;
		}
		if (!key) {
			if (socket) {
				showStatus(server_status);
			} else {
				showNoLocalPort();
			}
			return;
		}
		local_scan = new LocalBandScan({
			findPort: async function () {
				const ports = await localSerial().getPorts();
				// (an unplugged WebUSB port is not used again, as the device is new when plugged in again)
				return ports.find(item => item == port) || ports.find(item => localPortKey(item, ports) == key) ||
					(port && !port.detached ? port : null);
			},
			getFreqs: (type, channels_only) => shownItems(local_freqs[type]).filter(item => item[1] || !channels_only).map(item => item[0]),
			isPaused: () => paused,
			onStatus: function (state, type, name, error) {
				local_type = type || local_type;
				showStatus({state: state, type: local_type, freqs: local_freqs[local_type], nodes: [], local: true, error: error,
					source: name ? name + ' (' + text.local_port + ')' : text.local_port});
			},
			onValues: function (values) {
				takeValues(values);
			}
		});
	}

	if (socket) {
		socket.on('band_scan_status', showServerStatus);
		socket.on('band_scan_data', function (msg) {
			if (status && !paused && !local_scan) {
				takeValues(msg.values);
			}
		});
	}
	if (rotorhazard.band_scan_port && localSerial()) {
		selectPort(null, rotorhazard.band_scan_port);
	} else if (!socket) {
		showNoLocalPort();
	}
	if (socket) {
		socket.on('connect', open);
		if (socket.connected) {
			open();
		}
	}

	$('#scan_pause').on('click', () => setPaused(!paused));
	$('#scan_show_values').on('click', function () {
		$('#scan_values').toggle();
		refresh();
	});
	$('#scan_select_port').on('click', function () {
		showLocalPortPopup(local_scan ? rotorhazard.band_scan_port : '', selectPort, !!socket);
	});
	// (the browser may only give access to the port again after a click, as Firefox does when the page is reloaded)
	$('#scan_reconnect').on('click', () => requestLocalPort(selectPort, rotorhazard.band_scan_port));
	$(window).on('pagehide', function () {
		if (local_scan) {
			local_scan.abandon();
		}
	});
	$('#scan_info').on('click', () => showScannerInfo(!!socket));
	$('#scan_node').on('change', function () {
		setPaused(false);
		socket?.emit('band_scan_node', {node: parseInt($(this).val())});
	});
	$('#scan_bands').val(bands).on('change', function () {
		bands = $(this).val();
		rotorhazard.band_scan_bands = bands;
		rotorhazard.saveData();
		socket?.emit('band_scan_bands', {bands: bands});
		if (status) {
			if (!paused) {
				graph.clear();
			}
			updateFreqs();
			refresh();
		}
	});
	$(window).on('resize', () => status ? refresh() : graph.draw());
	document.addEventListener('visibilitychange', updateWakeLock);
	graph.draw();

	return {
		// ends scanning with a local port; returns a promise that is done when the port is closed
		stopLocalScan: async () => local_scan && local_scan.stop()
	};
}

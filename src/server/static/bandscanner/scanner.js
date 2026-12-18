/* Band Scanner page */

/* Graph of RSSI by frequency (with bars and/or a line), drawn on the given canvas; calls 'on_select(freq)' when a frequency
   is clicked */
function BandScanGraph(canvas, on_select) {
	const MARGIN_MHZ = 20;  // space at each side of the bars
	const SINGLE_BAR_SCALE = 0.8;  // makes the bar of a single frequency as wide as the widest ones of a band
	const PEAK_MIN_RISE = 15;  // peaks are shown if at least this far above the noise floor (the median level)
	const SEPARATE_PEAK_RATIO = 0.4;  // a peak near a higher one is labeled if this much of its height is above the dip between them
	const SIDE_PEAK_MHZ = 32;  // a peak this near to one more than twice as high is not labeled, as the receiver can
	//  show smaller ones at the sides of a strong signal (race channels are farther apart)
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
	const SECOND_MIN_MS = 2000;  //  but for at least this time, unless the peak moves
	const DEFAULT_TOP_RSSI = 200;  // upper limit of the graph
	const PAD = {left: 36, right: 10, top: 8, bottom: 22};
	const HISTORY_MS = 10000;  // time for the gray bar of a past peak to lower
	const HISTORY_DRAW_MS = 200;
	const LIGHT_COLORS = {background: '#fff', bar: '#000', past: '#f0f0f0', grid: '#ccc', axis: '#666', label: '#333',
		peak_label: '#000', highlight: '#0d0', position: 'rgb(40, 110, 220)', line: '#e06000', past_line: '#bbb'};
	const DARK_COLORS = {background: '#1e1e1e', bar: '#9a9a9a', past: '#383838', grid: '#444', axis: '#999', label: '#ccc',
		peak_label: '#eee', highlight: '#0d0', position: 'rgb(90, 160, 255)', line: '#ff9a40', past_line: '#666'};
	const dark_mode = window.matchMedia('(prefers-color-scheme: dark)');
	var freqs = [];
	var range = [5320, 5980];  // lowest and highest frequency of the band(s) on the graph
	var values = {};
	var prev_values = {};  // from the scan pass before
	var fast_scans = false;  // true if a peak needs to be there on two scan passes, and more to move to a close frequency
	var past_peaks = {};  // for each frequency with a gray bar: its starting level, the level it lowers to, and start time
	var history_timer = null;
	var paused_at = null;  // when paused: the time that was
	var paused_ms = 0;  // total time spent paused
	var names = {};
	var bar_mhz = 10;
	var graph_type = 'line';
	var highlight = null;
	var position = null;
	var peak = null;  // from the last 'getPeak()'
	var rivals = {};  // for frequencies close to the peak: how they compare to it
	var second = null;  // channel shown along with the peak
	var second_time = 0;  // when it started being shown
	var recent_values = {};  // for each frequency: those from the last scans (only with fast scans)
	var scan_times = {};
	var top_rssi = DEFAULT_TOP_RSSI;  // raised (until the page is closed) if a higher RSSI is received

	// sets the frequencies to show (in order), with 'new_names' having the names of those that are channels; if
	//  'fast_scans_flag' then peaks are only shown if there on two scan passes in a row (so not for brief noise);
	//  'new_range' has the lowest and highest frequency of the band(s) on the graph
	this.setFreqs = function (new_freqs, new_names, new_bar_mhz, fast_scans_flag, new_range) {
		range = new_range;
		fast_scans = fast_scans_flag;
		position = null;
		freqs = new_freqs;
		names = new_names;
		bar_mhz = new_bar_mhz;
		highlight = null;
		peak = null;
	};
	// holds the levels of past peaks while paused
	this.setPaused = function (paused_flag) {
		if (paused_flag && paused_at == null) {
			paused_at = performance.now();
		} else if (!paused_flag && paused_at != null) {
			paused_ms += performance.now() - paused_at;
			paused_at = null;
		}
	};
	// returns the time (in ms) for the levels of past peaks, which stops while paused
	const historyTime = () => (paused_at ?? performance.now()) - paused_ms;

	// returns true if only one frequency is shown, which is then not a peak, as there are no others to compare it to
	const isSingle = () => freqs.length == 1;

	// sets what is shown: 'line', 'bar' or 'both'
	this.setType = function (new_type) {
		graph_type = new_type;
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
		const floor = isSingle() ? 0 : min_rssi - PEAK_MIN_RISE;
		const now = performance.now();
		const history_time = historyTime();
		items.forEach(item => {
			const [freq, rssi] = item;
			const prev = values[freq];
			// a peak, or any signal above twice the noise floor, that has gone down leaves a gray bar, unless there
			//  is a higher one; so does a single frequency at any level
			const strong_flag = isSingle() || (floor > 0 && prev > floor * 2);
			if (prev > rssi && (strong_flag || steadyLevel(freq) >= min_rssi) && prev > pastPeakLevel(freq, history_time)) {
				past_peaks[freq] = {level: prev, floor: floor, time: history_time};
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

	// returns the RSSI without a signal (the median of the levels), or null if there are no levels
	function noiseRssi() {
		const sorted = freqs.map(freq => values[freq]).filter(val => val != undefined).sort((a, b) => a - b);
		return sorted.length ? sorted[Math.floor(sorted.length / 2)] : null;
	}
	this.getNoiseRssi = () => isSingle() ? null : noiseRssi();

	// returns the lowest RSSI to show as a peak
	function minPeakRssi(noise_rssi = noiseRssi()) {
		return noise_rssi != null ? noise_rssi + PEAK_MIN_RISE : Infinity;
	}
	this.isPeakLevel = (level, noise_rssi) => level >= minPeakRssi(noise_rssi);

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
		const now = scan_times[peak];  // (so that it does not change while paused)
		if (rivals[second] && now - second_time < SECOND_MIN_MS) {
			return second;
		}
		const found = freqs.filter(freq => rivals[freq] && names[freq] &&
			rivals[freq].rise >= -(freq == second ? SECOND_HIDE_RSSI : SECOND_SHOW_RSSI));
		const rank = (freq1, freq2) => rivals[freq2].rise - rivals[freq1].rise || bandRank(freq1) - bandRank(freq2);
		const best = found.length ? found.sort(rank)[0] : null;
		if (!found.includes(second) || rivals[best].rise >= rivals[second].rise + SECOND_MOVE_RISE) {
			second = best;
			second_time = now;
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

	// returns the highest level on the graph (including any brief one), or null if none
	this.getHighestLevel = function () {
		const level = Math.max(...freqs.map(freq => values[freq] ?? -1));
		return level < 0 ? null : level;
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

	// returns true if a peak is separate from any higher ones, with the level going down enough between them (if not then
	//  it is part of the side of a stronger signal)
	function isSeparatePeak(freq, min_rssi) {
		const level = steadyLevel(freq);
		let dip_level = min_rssi - PEAK_MIN_RISE;  // noise floor
		const height = level - dip_level;
		for (const step of [-1, 1]) {
			let lowest = level;
			for (let idx = freqs.indexOf(freq) + step; idx >= 0 && idx < freqs.length; idx += step) {
				if (steadyLevel(freqs[idx]) > level) {
					dip_level = Math.max(dip_level, lowest);
					break;
				}
				lowest = Math.min(lowest, steadyLevel(freqs[idx]) ?? lowest);
			}
		}
		return level - dip_level >= height * SEPARATE_PEAK_RATIO;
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
			const floor = min_rssi - PEAK_MIN_RISE;
			const side_flag = result.some(other => Math.abs(other - freq) <= SIDE_PEAK_MHZ &&
				steadyLevel(other) - floor > (steadyLevel(freq) - floor) * 2);
			if ((freq == peak || (!side_flag && isSeparatePeak(freq, min_rssi))) && result.every(other => Math.abs(other - freq) >= min_gap_mhz)) {
				result.push(freq);
			}
		});
		return result;
	};

	function layout() {
		const width = canvas.clientWidth;
		const height = canvas.clientHeight;
		const min_mhz = range[0] - MARGIN_MHZ;
		const max_mhz = range[1] + MARGIN_MHZ;
		const scale = (width - PAD.left - PAD.right) / (max_mhz - min_mhz);
		return {
			width: width, height: height, min_mhz: min_mhz, max_mhz: max_mhz, scale: scale,
			x: mhz => PAD.left + (mhz - min_mhz) * scale,
			y: rssi => height - PAD.bottom - rssi / top_rssi * (height - PAD.bottom - PAD.top),
			bar_space: scale >= 2 ? 2 : 1  // space between bars
		};
	}

	// returns the left and right edges of a bar, which goes halfway to the frequencies next to it, less the space between bars
	function barEdges(geo, freq) {
		const max_mhz = bar_mhz * (isSingle() ? SINGLE_BAR_SCALE : 1);
		const idx = freqs.indexOf(freq);
		const below_mhz = (freq - freqs[idx - 1]) / 2 || bar_mhz;  // (the frequencies at each end have only one next to them)
		const above_mhz = (freqs[idx + 1] - freq) / 2 || below_mhz;
		return [Math.round(geo.x(freq - Math.min(idx ? below_mhz : above_mhz, max_mhz / 2))) + Math.floor(geo.bar_space / 2),
			Math.round(geo.x(freq + Math.min(above_mhz, max_mhz / 2))) - Math.ceil(geo.bar_space / 2)];
	}

	// returns the frequency of the data point or bar shown at the given position on the canvas, or null if none
	this.freqAt = function (pos_x, pos_y) {
		const DOT_PX = 9;  // maximum distance from a data point
		const BAR_TOP_PX = 4;  // extra height, so that low bars can be pointed at
		const geo = layout();
		const point_freqs = freqs.filter(freq => values[freq] != undefined);
		if (graph_type != 'bar') {
			const distance = freq => Math.hypot(geo.x(freq) - pos_x, geo.y(values[freq]) - pos_y);
			const nearest = point_freqs.reduce((best, freq) => best == null || distance(freq) < distance(best) ? freq : best, null);
			if (nearest != null && distance(nearest) <= DOT_PX) {
				return nearest;
			}
		}
		if (graph_type != 'line' && pos_y <= geo.y(0) + 1) {
			return point_freqs.find(function (freq) {
				const [left, right] = barEdges(geo, freq);
				return pos_x >= left - geo.bar_space / 2 && pos_x < right + geo.bar_space / 2 && pos_y >= geo.y(values[freq]) - BAR_TOP_PX;
			}) ?? null;
		}
		return null;
	};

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
		const y = geo.y;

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

		// bars, with those of past peaks behind; the highlighted one (or only one) fills the space next to it if it is thin
		const THIN_BAR_PX = 8;
		function drawBar(freq, color, level = values[freq]) {
			if (level != undefined) {
				let [left, right] = barEdges(geo, freq);
				if ((color == colors.highlight || isSingle()) && right - left < THIN_BAR_PX) {
					left -= geo.bar_space;
					right += geo.bar_space;
				}
				ctx.fillStyle = color;
				ctx.fillRect(left, y(level), Math.max(right - left, 1), base_y - y(level));
			}
		}
		const now = historyTime();
		const past_freqs = freqs.filter(freq => pastPeakLevel(freq, now) > 0);
		if (graph_type != 'line') {
			past_freqs.forEach(freq => drawBar(freq, colors.past, pastPeakLevel(freq, now)));
			freqs.forEach(freq => drawBar(freq, colors.bar));
			if (freqs.includes(highlight)) {
				drawBar(highlight, colors.highlight);
			}
		}

		// line through the data points, with a dot at each; a gray line shows past peaks if there are no bars
		if (graph_type != 'bar') {
			const point_freqs = freqs.filter(freq => values[freq] != undefined);
			const dot_radius = isSingle() ? 5 : Math.min(3.5, Math.max(2, geo.scale * 1.8));
			ctx.lineJoin = 'round';
			if (graph_type == 'line' && past_freqs.length) {
				ctx.strokeStyle = colors.past_line;
				ctx.beginPath();
				point_freqs.forEach(function (freq, idx) {
					const prev_freq = point_freqs[idx - 1];
					if (idx && (past_freqs.includes(freq) || past_freqs.includes(prev_freq))) {
						ctx.moveTo(geo.x(prev_freq), y(Math.max(values[prev_freq], pastPeakLevel(prev_freq, now))));
						ctx.lineTo(geo.x(freq), y(Math.max(values[freq], pastPeakLevel(freq, now))));
					}
				});
				ctx.stroke();
			}
			ctx.strokeStyle = colors.line;
			ctx.lineWidth = 1.5;
			ctx.beginPath();
			point_freqs.forEach(freq => ctx.lineTo(geo.x(freq), y(values[freq])));
			ctx.stroke();
			const drawDot = function (freq, color, radius, level = values[freq]) {
				ctx.fillStyle = color;
				ctx.beginPath();
				ctx.arc(geo.x(freq), y(level), radius, 0, 2 * Math.PI);
				ctx.fill();
			};
			if (graph_type == 'line' && isSingle()) {
				past_freqs.forEach(freq => drawDot(freq, colors.past_line, dot_radius, Math.max(values[freq], pastPeakLevel(freq, now))));
			}
			point_freqs.forEach(freq => drawDot(freq, colors.line, dot_radius));
			if (graph_type == 'line' && point_freqs.includes(highlight)) {
				drawDot(highlight, colors.highlight, 5);
			}
		}

		// scan position
		if (position != null && freqs.includes(position) && !isSingle()) {
			const pos_x = geo.x(position);
			ctx.fillStyle = colors.position;
			ctx.beginPath();
			ctx.moveTo(pos_x, base_y + 1);
			ctx.lineTo(pos_x - 6, base_y + 10);
			ctx.lineTo(pos_x + 6, base_y + 10);
			ctx.fill();
		}

		// peak labels, centered over the bars (which may be more to one side of the frequency) or the dots
		ctx.fillStyle = colors.peak_label;
		(isSingle() ? freqs.filter(freq => values[freq] != undefined) : peakFreqs(36 / geo.scale)).forEach(function (freq) {
			const [left, right] = barEdges(geo, freq);
			const label_x = graph_type == 'line' ? geo.x(freq) : (left + right) / 2;
			ctx.fillText(freq, label_x, Math.max(y(values[freq]) - (graph_type == 'bar' ? 8 : 12), 7));
		});

		// keeps drawing while past peaks are shown (and not paused)
		clearTimeout(history_timer);
		if (past_freqs.length && paused_at == null) {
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

/* Plays a tone with a pitch that goes with an RSSI level (like the one of the ArduVidRx app, but starting lower) */
function BandScanTone() {
	const BASE_HZ = 100;  // for an RSSI of zero
	const HZ_PER_RSSI = 10;
	const VOLUME = 0.25;
	const FADE_SECS = 0.02;  // time constant for starting and ending, so that there are no clicks
	var context = null;
	var playing = null;  // {oscillator, gain} while the tone is on

	// needs to be called before the tone can be played
	this.enable = function (enabled) {
		if (enabled && !context && window.AudioContext) {
			context = new AudioContext();
			// (the browser may not allow audio until the page has been clicked on)
			['click', 'keydown'].forEach(name => document.addEventListener(name, resume, true));
		}
		resume();
	};

	function resume() {
		if (context && context.state != 'running') {
			context.resume().catch(() => {});
		}
	}

	// sets the level to play the tone for (null for no tone), and the level that the pitch then moves toward with the given
	//  time constant (if not zero)
	this.update = function (level, target = level, smooth_secs = 0) {
		if (level == null || !context || context.state != 'running') {
			stop();
			return;
		}
		const pitchHz = rssi => BASE_HZ + rssi * HZ_PER_RSSI;
		if (!playing) {
			playing = {oscillator: new OscillatorNode(context, {type: 'sine', frequency: pitchHz(level)}), gain: new GainNode(context, {gain: 0})};
			playing.oscillator.connect(playing.gain).connect(context.destination);
			playing.gain.gain.setTargetAtTime(VOLUME, context.currentTime, FADE_SECS);
			playing.oscillator.start();
		}
		const frequency = playing.oscillator.frequency;
		frequency.setValueAtTime(pitchHz(level), context.currentTime);
		if (smooth_secs && target != level) {
			frequency.setTargetAtTime(pitchHz(target), context.currentTime, smooth_secs);
		}
	};

	function stop() {
		if (playing) {
			playing.gain.gain.setTargetAtTime(0, context.currentTime, FADE_SECS);
			playing.oscillator.stop(context.currentTime + FADE_SECS * 6);
			playing = null;
		}
	}
}

/* Shows a tooltip when the mouse has stopped over something on the given element, which then follows the mouse;
   'text_fn(x, y)' returns the text for a position on the element, or null if none; returns an object with 'hide()' */
function setupGraphTooltip(element, text_fn) {
	const STOPPED_MS = 250;
	const SHOW_AGAIN_MS = 500;  // shown again right away if it was hidden (as between data points) for less than this
	const OFFSET_PX = 14;  // distance from the mouse
	const tip = $('<div id="scan_tooltip" role="tooltip">').hide().appendTo('body');
	let timer = null;
	let hidden_time = null;

	function hide() {
		clearTimeout(timer);
		tip.hide();
		hidden_time = null;
	}
	function show(event) {
		const rect = element.getBoundingClientRect();
		const tip_text = text_fn(event.clientX - rect.left, event.clientY - rect.top);
		if (tip_text == null) {
			if (tip.is(':visible')) {
				hide();
				hidden_time = performance.now();
			}
			return;
		}
		tip.text(tip_text).show();
		// (on the other side of the mouse if there is no room)
		const left = event.clientX + OFFSET_PX + tip.outerWidth() > document.documentElement.clientWidth ?
			event.clientX - OFFSET_PX - tip.outerWidth() : event.clientX + OFFSET_PX;
		const top = event.clientY + OFFSET_PX + tip.outerHeight() > window.innerHeight ?
			event.clientY - OFFSET_PX - tip.outerHeight() : event.clientY + OFFSET_PX;
		tip.css({left: Math.max(left, 0), top: Math.max(top, 0)});
	}
	element.addEventListener('pointermove', function (event) {
		if (event.pointerType == 'mouse') {
			clearTimeout(timer);
			if (tip.is(':visible') || (hidden_time != null && performance.now() - hidden_time < SHOW_AGAIN_MS)) {
				show(event);
			}
			if (!tip.is(':visible')) {
				timer = setTimeout(() => show(event), STOPPED_MS);
			}
		}
	});
	element.addEventListener('pointerleave', hide);
	window.addEventListener('scroll', hide, true);
	return {hide: hide};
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
	channel: 'Chan',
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
	no_range: 'This frequency can not be used with the module',
	enter: 'Enter',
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
	const PEAK_LINGER_MS = 2000;  // time the peak text stays after there is no peak, unless a new one is shown
	var status = null;
	var server_status = null;
	var local_scan = null;  // set while using a node on a local port
	var local_type = 'node';
	var local_type_known = false;  // true once a node on a local port was found
	var source_key = null;
	var paused = false;
	var selected_freq = null;  // bar clicked while paused
	var peak_freq = null;
	var peak_steady = false;
	var peak_timer = null;
	var peak_text_flag = false;  // true if the text shown is for a peak, and may stay for a while
	var linger_timer = null;
	var value_rows = [];  // rows of the 'Values' tables
	var values_layout_key = null;
	var wake_lock = null;  // screen wake lock while scanning
	var wake_lock_pending = false;
	var sample_mode = rotorhazard.band_scan_sample_mode == 'race' ? 'race' : 'scanner';  // for a local port
	const TONE_STALE_MS = 3000;  // the tone ends if no values are received for this time
	const SINGLE_FREQ_VIEW = 'freq';  // value of 'bands' for showing a single frequency
	var bands = ['R', 'L', 'LR', SINGLE_FREQ_VIEW].includes(rotorhazard.band_scan_bands) ? rotorhazard.band_scan_bands : 'R';
	var single_freq = parseSingleFreq(rotorhazard.band_scan_freq) || {name: 'R1', freq: 5658};
	var audio_mode = ['peak', 'all'].includes(rotorhazard.band_scan_audio) ? rotorhazard.band_scan_audio : 'none';
	var values_time = -TONE_STALE_MS;  // when values were last received
	var stale_timer = null;
	const TONE_SMOOTH_MS = 200;  // time constant for smoothing the level
	var tone_level = null;  // smoothed level for the tone (null if none)
	var tone_target = null;  // level that it is moving toward
	var tone_on = false;
	const TONE_HOLD_RSSI = 5;  // the tone for a single frequency stays on until its level is this much below that of a peak
	var tone_time = 0;  // when it was updated
	const MAX_NOISE_RSSI = 50;  // highest level taken as being without a signal, if no band was scanned
	var noise_rssi = null;  // level without a signal, from when a band was scanned with the hardware in use
	var lowest_rssi = MAX_NOISE_RSSI;  // lowest level received for the single frequency
	const tone = new BandScanTone();
	const graph = new BandScanGraph(document.getElementById('scan_graph'), function (freq) {
		if (paused) {
			selected_freq = freq;
			refresh();
		}
	});

	const tooltip = setupGraphTooltip(document.getElementById('scan_graph'), function (x, y) {
		const freq = paused && status ? graph.freqAt(x, y) : null;
		if (freq == null) {
			return null;
		}
		const item = freqItem(freq);
		return freqText(freq, [item[1], item[3]].filter(name => name).join(', '));
	});

	// returns the item (as in 'status.freqs') for a frequency on the graph
	const freqItem = freq => shownItems().find(item => item[0] == freq);

	function freqText(freq, name = freqItem(freq)[1]) {
		return (name ? name + ' \u00a0' : '') + freq + ' MHz \u00a0' + text.rssi + '=' + (graph.getValue(freq) ?? '-');
	}

	// returns the text for the frequency shown below the graph, followed by the second channel (in parentheses) if
	//  there is one: another with the same frequency, or else one close to the peak
	function shownText(freq) {
		const same_name = freqItem(freq)[3];
		const second = freq == peak_freq && !same_name ? graph.getSecond() : null;
		const second_text = same_name ? freqText(freq, same_name) : (second == null ? '' : freqText(second));
		return (freq == peak_freq ? text.peak : text.selected) + ': ' + freqText(freq) + (second_text ? ' \u00a0(' + second_text + ')' : '');
	}

	// keeps track of the peak, which is only displayed after it is at the same frequency (or one close to it) for
	//  PEAK_STEADY_MS
	function updatePeak() {
		if (paused) {
			return peak_steady && shownItems().some(item => item[0] == peak_freq) ? peak_freq : null;
		}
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
		values_time = performance.now();
		clearTimeout(stale_timer);
		stale_timer = setTimeout(() => updateTone(null), TONE_STALE_MS);
		refresh();
	}

	// returns true if the status is for a scan (that may be paused), rather than having a message to show
	function showsScan() {
		return !!status && ['scanning', 'paused'].includes(status.state);
	}

	// shows the text for the given frequency; if null then the text for the last peak stays for PEAK_LINGER_MS (not
	//  including any time paused), unless there is a message to show
	function showPeakText(shown) {
		if (shown == null && peak_text_flag && showsScan() && !paused) {
			linger_timer = linger_timer || setTimeout(function () {
				linger_timer = null;
				peak_text_flag = false;
				refresh();
			}, PEAK_LINGER_MS);
			return;
		}
		clearTimeout(linger_timer);
		linger_timer = null;
		if (shown != null || !peak_text_flag || !showsScan()) {
			const text_flag = shown != null && showsScan();
			peak_text_flag = text_flag && shown == peak_freq;
			$('#scan_peak').text(text_flag ? shownText(shown) : '');
		}
	}

	// plays the tone for the given level (null if none), if scanning; with 'Peak' the changes in level are smoothed a little;
	//  there is no tone if 'check_fn(smoothed level, tone_on)' returns false
	function updateTone(level, check_fn = () => true) {
		const now = performance.now();
		const scanning = !!status && status.state == 'scanning' && !paused && now - values_time < TONE_STALE_MS;
		const smooth_ms = audio_mode == 'peak' ? TONE_SMOOTH_MS : 0;
		if (!scanning || audio_mode == 'none' || level == null) {
			tone_level = null;
		} else if (smooth_ms && tone_level != null) {
			// (where the pitch is now, as it has been moving toward the level before)
			tone_level += (tone_target - tone_level) * (1 - Math.exp((tone_time - now) / smooth_ms));
		} else {
			tone_level = level;
		}
		tone_target = level;
		tone_time = now;
		tone_on = tone_level != null && check_fn(tone_level, tone_on);
		tone.update(tone_on ? tone_level : null, tone_target, smooth_ms / 1000);
	}

	// updates the display
	function refresh() {
		if (bands == SINGLE_FREQ_VIEW) {
			refreshSingle();
			return;
		}
		const peak = updatePeak();
		const shown = (paused && selected_freq != null) ? selected_freq : peak;
		graph.setHighlight(shown);
		graph.draw();
		showPeakText(shown);
		updateTone(audio_mode == 'all' || peak_text_flag ? graph.getHighestLevel() : null);
		if ($('#scan_values').is(':visible')) {
			showValues(shown);
		}
	}

	// updates the display for a single frequency, which always has its text shown
	function refreshSingle() {
		graph.setHighlight(null);
		graph.draw();
		clearTimeout(linger_timer);
		linger_timer = null;
		if (!status) {  // (as when starting to use a saved port)
			return;
		}
		const item = shownItems()[0];
		const level = graph.getValue(item[0]);
		if (level != undefined) {
			lowest_rssi = Math.min(level, lowest_rssi);
		}
		updateTone(level, (smoothed, on_flag) => audio_mode == 'all' ||
			graph.isPeakLevel(smoothed + (on_flag ? TONE_HOLD_RSSI : 0), noise_rssi ?? lowest_rssi));
		$('#scan_peak').text(showsScan() && singleInRange() ? freqText(item[0]) + (item[3] ? ' \u00a0(' + item[3] + ')' : '') : '');
		if ($('#scan_values').is(':visible')) {
			showValues(null);
		}
	}

	// shows the levels of the channels, in as many tables beside each other as there is room for; the tables are only
	//  rebuilt if their layout changes (as doing so on each update would interfere with scrolling the page)
	function showValues(shown) {
		const VALUES_TABLE_EMS = 12.5;  // width of a table, including the space after it (as in the page's styles)
		const VALUES_MIN_ROWS = 5;
		const container = $('#scan_values');
		const items = shownItems().filter(item => item[1] || bands == SINGLE_FREQ_VIEW);
		const table_width = VALUES_TABLE_EMS * parseFloat(container.css('font-size'));
		const count = Math.max(1, Math.min(Math.floor(container.width() / table_width), Math.ceil(items.length / VALUES_MIN_ROWS)));
		const layout_key = count + ':' + items.map(item => item[0] + (item[1] || '')).join();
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
					const row = $('<tr>').append($('<td>').text(item[1] || '-'), $('<td>').text(item[0]), value_cell).appendTo(table);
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

	// returns the {name, freq} for the saved value of a single frequency ('R1:5658', or ':5700' if entered as a number), or null
	function parseSingleFreq(value) {
		const [name, freq] = String(value).split(':');
		const channel_flag = SCAN_CHANNELS.some(item => item[0] == name && item[1] == freq);
		const [min_freq, max_freq] = SCAN_SETTINGS.single_freq_ranges.node;
		return channel_flag || (!name && freq >= min_freq && freq <= max_freq) ? {name: name, freq: Number(freq)} : null;
	}

	// returns the [lowest, highest] single frequency that can be used with the hardware in use
	const singleRange = () => SCAN_SETTINGS.single_freq_ranges[status?.type] || SCAN_SETTINGS.single_freq_ranges.node;
	function singleInRange([min_freq, max_freq] = singleRange()) {
		return single_freq.freq >= min_freq && single_freq.freq <= max_freq;
	}

	// returns the items of 'status.freqs' that are in the selected band(s), or one for the single frequency
	function shownItems(items = status.freqs) {
		if (bands == SINGLE_FREQ_VIEW) {
			const name = singleName();
			// (has the second name if it is for the selected channel, as for R7 and F8)
			const same_item = items.find(item => item[0] == single_freq.freq && item[1] == name);
			return [[single_freq.freq, name, '', same_item ? same_item[3] : null]];
		}
		return bandItems(bands, items);
	}

	// returns the items of 'status.freqs' that are in any of the given bands
	function bandItems(use_bands, items = status.freqs) {
		return items.filter(item => [...use_bands].some(band => item[2].includes(band)));
	}

	// returns the channel name of the single frequency (the first one if entered as a number), or null if none
	function singleName() {
		return single_freq.name || (SCAN_CHANNELS.find(item => item[1] == single_freq.freq) || [null])[0];
	}

	// returns the [lowest, highest] frequency for the graph; for a single frequency these are of the band that it is in (R if
	//  in both, unless it is a channel of L) or closest to, extended if needed to include it
	function graphRange() {
		const ends = items => [items[0][0], items[items.length - 1][0]];
		if (bands != SINGLE_FREQ_VIEW) {
			return ends(shownItems());
		}
		const freq = single_freq.freq;
		const use_band = freq < ends(bandItems('R'))[0] || /^L\d/.test(singleName()) ? 'L' : 'R';
		const [min_freq, max_freq] = ends(bandItems(use_band));
		return [Math.min(min_freq, freq), Math.max(max_freq, freq)];
	}

	function updateFreqs() {
		const names = {};
		shownItems().forEach(item => names[item[0]] = item[1]);
		selected_freq = null;
		peak_text_flag = false;
		lowest_rssi = MAX_NOISE_RSSI;
		tooltip.hide();
		graph.setFreqs(shownItems().map(item => item[0]), names, status.type == 'esp32' ? 10 : 12,
			status.type == 'esp32' && status.sample_mode != 'race', graphRange());
	}

	// updates the selector for the single frequency, with only those that can be used enabled; the number is shown if 'Enter'
	//  is selected
	function showSingleFreq() {
		const [min_freq, max_freq] = singleRange();
		$('#scan_freq_select').toggle(bands == SINGLE_FREQ_VIEW);
		$('#scan_channel option').each(function () {
			const freq = Number($(this).val().split(':')[1]);
			$(this).prop('disabled', freq < min_freq || freq > max_freq);
		});
		$('#scan_channel').val(single_freq.name ? single_freq.name + ':' + single_freq.freq : 'enter');
		$('#scan_freq').toggle(!single_freq.name).attr({min: min_freq, max: max_freq}).not(':focus').val(single_freq.freq);  // (not while typing in it)
	}

	function showStatus(new_status) {
		if (!new_status) {
			return;
		}
		status = new_status;
		if (status.state != 'scanning' || status.type != 'node' || paused) {
			graph.clearPosition();
		}
		$('#scan_sample_mode').val(status.sample_mode);
		// (there is only one way to scan with an RX5808 node)
		$('#scan_sample_mode_select').toggle(status.type == 'esp32' || (!!status.local && !local_type_known));
		const new_key = [status.type, status.source, status.sample_mode].join('|');
		if (new_key != source_key && !status.keep_graph) {
			source_key = new_key;
			noise_rssi = null;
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

		const messages = {connecting: text.connecting, no_port: text.no_port + (status.error ? ': ' + status.error : ''), no_nodes: text.no_nodes, race: text.race, error: text.error + ': ' + status.error,
			no_local: text.no_local, no_serial: window.isSecureContext ? text.no_serial : text.no_secure};
		const message = messages[status.state] || (bands == SINGLE_FREQ_VIEW && !singleInRange() ? text.no_range : '');
		$('#scan_message').text(message).toggle(!!message);
		showSingleFreq();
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
			socket.emit('band_scan_open', {paused: paused || !!local_scan, bands: bands, freq: single_freq.freq}, showServerStatus);
		}
	}

	// shows that no local port is selected (on the stand-alone page)
	function showNoLocalPort() {
		showStatus({state: localSerial() ? 'no_local' : 'no_serial', type: local_type, freqs: local_freqs[local_type], nodes: [],
			local: true, source: '', sample_mode: sample_mode});
	}

	function showServerStatus(new_status) {
		server_status = new_status || server_status;
		// (while a scan is paused its display does not change, such as if the node is unplugged)
		if (!local_scan && !(paused && showsScan())) {
			showStatus(server_status);
		}
	}

	function setPaused(new_paused) {
		const resumed = paused && !new_paused;
		paused = new_paused;
		graph.setPaused(paused);
		if (paused && !peak_steady) {  // (a peak not shown yet is not shown until scanning again)
			clearTimeout(peak_timer);
			peak_freq = null;
		}
		selected_freq = null;
		tooltip.hide();
		graph.clearPosition();
		$('#scan_pause').text(paused ? text.resume : text.pause);
		if (socket) {
			socket.emit('band_scan_pause', {paused: paused || !!local_scan});
		}
		updateWakeLock();
		refresh();
		if (resumed && !local_scan) {
			showStatus(server_status);
		}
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
			findPort: async function (skip_ports = []) {
				const all_ports = await localSerial().getPorts();
				const ports = all_ports.filter(item => !skip_ports.includes(item));
				if (skip_ports.length) {
					return ports.find(item => localPortKey(item, ports) == key) || null;
				}
				// (an unplugged WebUSB port is not used again, as the device is new when plugged in again)
				return ports.find(item => item == port) || ports.find(item => localPortKey(item, ports) == key) ||
					(port && !port.detached ? port : null);
			},
			getFreqs: function (type, channels_only) {
				if (bands == SINGLE_FREQ_VIEW) {
					return singleInRange(SCAN_SETTINGS.single_freq_ranges[type]) ? [single_freq.freq] : [];
				}
				return shownItems(local_freqs[type]).filter(item => item[1] || !channels_only).map(item => item[0]);
			},
			isPaused: () => paused,
			getSampleMode: () => sample_mode,
			onStatus: function (state, type, name, error, resuming) {
				local_type = type || local_type;
				local_type_known = local_type_known || !!type;
				showStatus({state: state, type: local_type, freqs: local_freqs[local_type], nodes: [], local: true, error: error, keep_graph: resuming, sample_mode: sample_mode,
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
	$('#scan_sample_mode').on('change', function () {
		const new_mode = $(this).val();
		if (socket && !local_scan) {  // (the server's mode is for all pages)
			setPaused(false);
			socket.emit('band_scan_sample_mode', {mode: new_mode});
			return;
		}
		sample_mode = new_mode;
		rotorhazard.band_scan_sample_mode = sample_mode;
		rotorhazard.saveData();
		setPaused(false);
		if (status) {
			showStatus(Object.assign({}, status, {sample_mode: sample_mode}));
		}
	});
	// shows what was selected: a band (or both), or a single frequency
	function changeView() {
		rotorhazard.band_scan_bands = bands;
		rotorhazard.band_scan_freq = single_freq.name + ':' + single_freq.freq;
		rotorhazard.saveData();
		socket?.emit('band_scan_bands', {bands: bands, freq: single_freq.freq});
		showSingleFreq();
		if (status) {
			noise_rssi = graph.getNoiseRssi() ?? noise_rssi;
			if (!paused) {
				graph.clear();
			}
			updateFreqs();
			showStatus(status);
		}
	}
	$('#scan_bands').val(bands).on('change', function () {
		bands = $(this).val();
		changeView();
	});
	SCAN_CHANNELS.forEach(([name, freq]) => $('<option>').val(name + ':' + freq).text(name + ' ' + freq).appendTo('#scan_channel'));
	$('<option value="enter">').text(text.enter).appendTo('#scan_channel');
	showSingleFreq();
	$('#scan_channel').on('change', function () {
		// (if 'Enter' then it starts with the frequency selected before)
		single_freq = parseSingleFreq($(this).val()) || {name: '', freq: single_freq.freq};
		changeView();
	});
	$('#scan_freq').on('change', function () {
		const freq = Math.round(Number($(this).val()));
		const [min_freq, max_freq] = singleRange();
		if (freq >= min_freq && freq <= max_freq) {
			single_freq = {name: '', freq: freq};
			changeView();
		}
		$(this).val(single_freq.freq);  // (the one before if it is not a frequency that can be used)
	});
	const graph_type = ['line', 'bar', 'both'].includes(rotorhazard.band_scan_graph) ? rotorhazard.band_scan_graph : 'line';
	graph.setType(graph_type);
	$('#scan_graph_type').val(graph_type).on('change', function () {
		rotorhazard.band_scan_graph = $(this).val();
		rotorhazard.saveData();
		graph.setType(rotorhazard.band_scan_graph);
		graph.draw();
	});
	$('#scan_audio').val(audio_mode).on('change', function () {
		audio_mode = $(this).val();
		rotorhazard.band_scan_audio = audio_mode;
		rotorhazard.saveData();
		tone.enable(audio_mode != 'none');
		refresh();
	});
	tone.enable(audio_mode != 'none');
	$(window).on('resize', () => status ? refresh() : graph.draw());
	document.addEventListener('visibilitychange', updateWakeLock);
	graph.draw();

	return {
		// ends scanning with a local port; returns a promise that is done when the port is closed
		stopLocalScan: async () => local_scan && local_scan.stop()
	};
}

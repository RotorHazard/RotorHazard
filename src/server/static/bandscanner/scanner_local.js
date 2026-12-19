/* Band scanning with a node on a serial port of the computer running the browser (via Web Serial, or WebUSB on Android);
   uses the settings in scan_config.js */

const LOCAL_SCAN = {
	BOOT_MS: 2000,  // time for an Arduino to start after its port is opened
	BAUD_RATES: [115200, 921600],
	ESPRESSIF_VID: 0x303A,  // native USB port of ESP32 (ignores baud rate)
	REPLY_MS: 400,
	MAX_ATTEMPTS: 3,
	RETRY_MS: 5000,  // time before trying again after an error
};

function localScanSleep(ms) {
	return new Promise(resolve => setTimeout(resolve, ms));
}

/* Serial port of a USB CDC-ACM device (such as the native USB port of an ESP32-C5) used via WebUSB, with the parts of
   the Web Serial 'SerialPort' that are used here; for Android, where Web Serial only has Bluetooth ports */
class LocalUsbSerialPort {
	static IN_TRANSFERS = 4;  // transfers kept waiting for received data, so that none is missed between them

	constructor(device) {
		this.device = device;
		this.readable = null;
		this.writable = null;
		this.detached = false;  // set when unplugged (the device is new when plugged in again)
	}

	getInfo() {
		return {usbVendorId: this.device.vendorId, usbProductId: this.device.productId};
	}

	async open(options) {
		const device = this.device;
		if (this.readable) {
			throw new Error('Port already open');
		}
		await device.open();
		try {
			if (!device.configuration) {
				await device.selectConfiguration(1);
			}
			const interfaces = device.configuration.interfaces;
			const control = interfaces.find(item => item.alternate.interfaceClass == 2);  // CDC communication
			const data = interfaces.find(item => item.alternate.interfaceClass == 10);  // CDC data
			if (!data) {
				throw new Error('No USB serial interface');
			}
			this.in_endpoint = data.alternate.endpoints.find(item => item.direction == 'in' && item.type == 'bulk');
			this.out_endpoint = data.alternate.endpoints.find(item => item.direction == 'out' && item.type == 'bulk');
			this.control_number = control ? control.interfaceNumber : data.interfaceNumber;
			if (control) {
				await device.claimInterface(control.interfaceNumber);
			}
			await device.claimInterface(data.interfaceNumber);
			// SET_LINE_CODING: baud rate, 1 stop bit, no parity, 8 data bits
			const coding = new DataView(new ArrayBuffer(7));
			coding.setUint32(0, options.baudRate, true);
			coding.setUint8(6, 8);
			await this.controlOut(0x20, 0, coding.buffer);
			// SET_CONTROL_LINE_STATE: DTR and RTS on, as a serial port is when opened
			await this.controlOut(0x22, 0x03);
		} catch (err) {
			await device.close().catch(() => {});
			throw err;
		}
		this.readable = this.makeReadable();
		this.writable = new WritableStream({
			write: async chunk => {
				await this.device.transferOut(this.out_endpoint.endpointNumber, chunk);
			}
		});
	}

	controlOut(request, value, data) {
		const setup = {requestType: 'class', recipient: 'interface', request: request, value: value, index: this.control_number};
		return data ? this.device.controlTransferOut(setup, data) : this.device.controlTransferOut(setup);
	}

	makeReadable() {
		const pending = [];
		const queue = () => {
			const transfer = this.device.transferIn(this.in_endpoint.endpointNumber, this.in_endpoint.packetSize * 16);
			transfer.catch(() => {});  // (those still waiting when the port is closed fail)
			pending.push(transfer);
		};
		return new ReadableStream({
			start: () => {
				for (let i = 0; i < LocalUsbSerialPort.IN_TRANSFERS; i++) {
					queue();
				}
			},
			pull: async controller => {
				while (true) {
					let result;
					try {
						result = await pending.shift();
					} catch (err) {
						this.readable = null;  // (the device was unplugged or closed)
						controller.error(err);
						return;
					}
					if (result.status == 'stall') {
						await this.device.clearHalt('in', this.in_endpoint.endpointNumber).catch(() => {});
					}
					queue();
					if (result.data && result.data.byteLength) {
						controller.enqueue(new Uint8Array(result.data.buffer, result.data.byteOffset, result.data.byteLength));
						return;
					}
				}
			}
		});
	}

	async close() {
		if ((this.readable && this.readable.locked) || (this.writable && this.writable.locked)) {
			throw new Error('Port streams are in use');
		}
		this.readable = null;
		this.writable = null;
		await this.device.close();
	}
}

/* Ports of USB CDC-ACM devices via WebUSB, with the parts of the Web Serial 'navigator.serial' that are used here */
const localUsbSerial = {
	ports: new Map(),  // device -> port, so that the same port object is returned for a device
	listening: false,

	portFor(device) {
		if (!this.listening) {
			this.listening = true;
			// (closes an unplugged device right away, so that the browser lets go of it)
			navigator.usb.addEventListener('disconnect', event => {
				const port = this.ports.get(event.device);
				if (port) {
					port.detached = true;
					this.ports.delete(event.device);
					event.device.close().catch(() => {});
				}
			});
		}
		if (!this.ports.has(device)) {
			this.ports.set(device, new LocalUsbSerialPort(device));
		}
		return this.ports.get(device);
	},

	async getPorts() {
		const isSerial = device => device.configurations.some(config => config.interfaces.some(item =>
			item.alternates.some(alt => alt.interfaceClass == 10)));
		return (await navigator.usb.getDevices()).filter(isSerial).map(device => this.portFor(device));
	},

	async requestPort(options) {
		const filters = (options && options.filters || []).map(item => ({vendorId: item.usbVendorId, productId: item.usbProductId}));
		const device = await navigator.usb.requestDevice({filters: filters.length ? filters : [{classCode: 2}]});
		return this.portFor(device);
	}
};

/* Returns the serial ports interface to use ('navigator.serial', or WebUSB on Android), or null if there is none */
function localSerial() {
	if (navigator.usb && (!navigator.serial || /Android/i.test(navigator.userAgent))) {
		return localUsbSerial;
	}
	return navigator.serial || null;
}

/* Serial port of a node; keeps the received bytes in 'data' */
class LocalNodeLink {
	constructor(port) {
		this.port = port;
		this.data = [];
		this.lost = false;
		this.closing = false;
		this.wake = () => {};
	}

	async open(baud_rate) {
		await this.port.open({baudRate: baud_rate, bufferSize: 16384});
		this.lost = false;
		this.closing = false;
		this.received = false;
		this.ended_count = 0;  // number of times the received data ended while the port was open
		this.data = [];
		this.writer = this.port.writable.getWriter();
		this.read_done = this.readLoop();
	}

	async readLoop() {
		while (this.port.readable && !this.closing) {
			this.reader = this.port.readable.getReader();
			try {
				while (true) {
					const {value, done} = await this.reader.read();
					if (done) {
						break;
					}
					this.received = true;
					this.data.push(...value);
					this.wake();
				}
			} catch (err) {
				// (if the port is still usable then 'readable' is renewed)
			} finally {
				this.reader.releaseLock();
			}
			if (!this.closing) {
				this.ended_count++;
				await localScanSleep(50);
			}
		}
		this.lost = true;
		this.wake();
	}

	async close() {
		if (this.read_done) {
			this.closing = true;
			await this.reader.cancel().catch(() => {});
			await this.read_done;
			this.read_done = null;
			this.writer.releaseLock();
			await this.port.close().catch(() => {});
		}
	}

	async write(bytes) {
		await this.writer.write(new Uint8Array(bytes));
	}

	// waits until 'check_fn()' returns something, and returns that (undefined if timeout); fails if the port is lost
	async waitFor(check_fn, timeout_ms) {
		const deadline = performance.now() + timeout_ms;
		while (true) {
			const result = check_fn();
			if (result !== undefined) {
				return result;
			}
			if (this.lost) {
				throw new Error(__('Connection to the local port was lost'));
			}
			const remaining = deadline - performance.now();
			if (remaining <= 0) {
				return undefined;
			}
			await new Promise(resolve => {
				const timer = setTimeout(resolve, remaining);
				this.wake = () => {
					clearTimeout(timer);
					resolve();
				};
			});
		}
	}

	// sends a read command of the node protocol and returns the data bytes, or null if no valid reply
	async readBlock(cmd, size, attempts = LOCAL_SCAN.MAX_ATTEMPTS) {
		for (let i = 0; i < attempts; i++) {
			this.data = [];
			await this.write([cmd]);
			const reply = await this.waitFor(() => this.data.length > size ? this.data.splice(0, size + 1) : undefined,
				LOCAL_SCAN.REPLY_MS);
			if (reply) {
				const checksum = reply.pop();
				if ((reply.reduce((sum, val) => sum + val, 0) & 0xFF) == checksum) {
					return reply;
				}
			}
		}
		return null;
	}

	async writeBlock(cmd, bytes) {
		await this.write([cmd, ...bytes, bytes.reduce((sum, val) => sum + val, 0) & 0xFF]);
	}
}

/* Scans with nodes via the node protocol (Arduino, or the first node of an S32_BPill, or all nodes of an ESP32-C5) */
class LocalNodeScanner {
	constructor(link, info) {
		this.link = link;
		this.info = info;
		this.count = info.esp32 ? Math.max(info.count, 1) : 1;
		this.loop_us = 1000;
	}

	async select(idx) {
		if (this.info.multi) {
			await this.link.writeBlock(0x7A, [idx]);  // WRITE_CURNODE_INDEX
		}
	}

	async tune(idx, freq) {
		await this.select(idx);
		await this.link.writeBlock(0x51, [freq >> 8, freq & 0xFF]);  // WRITE_FREQUENCY
	}

	async begin() {
		this.saved_freqs = [];
		for (let idx = 0; idx < this.count; idx++) {
			await this.select(idx);
			const reply = await this.link.readBlock(0x03, 2);  // READ_FREQUENCY
			this.saved_freqs.push(reply ? reply[0] * 256 + reply[1] : 0);
		}
	}

	async readRssi(idx) {
		await this.select(idx);
		const level = this.info.api_level;
		// READ_LAP_PASS_STATS or (older) READ_LAP_STATS
		const reply = level >= 32 ? await this.link.readBlock(0x0D, 8) : await this.link.readBlock(0x05, level >= 21 ? 16 : 19);
		if (!reply) {
			throw new Error(__('No reply from the node'));
		}
		this.loop_us = reply[6] * 256 + reply[7];
		return reply[3];
	}

	// 'values_fn' is called with [[freq, rssi], ...], and returns false if scanning is to end
	async sweep(freqs, values_fn) {
		for (let pos = 0; pos < freqs.length; pos += this.count) {
			const tuned = freqs.slice(pos, pos + this.count);
			for (let idx = 0; idx < tuned.length; idx++) {
				await this.tune(idx, tuned[idx]);
			}
			await localScanSleep(SCAN_SETTINGS.tune_ms + SCAN_SETTINGS.filter_samples *
				Math.min(Math.max(this.loop_us / 1000, SCAN_SETTINGS.min_loop_ms), SCAN_SETTINGS.max_loop_ms));
			const values = [];
			for (let idx = 0; idx < tuned.length; idx++) {
				const rssi = await this.readRssi(idx);
				if (rssi > 0) {
					values.push([tuned[idx], rssi]);
				}
			}
			if (!values_fn(values)) {
				return;
			}
		}
	}

	// restores the frequency of each node, checking that it was set
	async end() {
		for (let idx = 0; idx < this.saved_freqs.length; idx++) {
			const freq = this.saved_freqs[idx];
			for (let i = 0; freq && i < LOCAL_SCAN.MAX_ATTEMPTS; i++) {
				await this.tune(idx, freq);
				const reply = await this.link.readBlock(0x03, 2);  // READ_FREQUENCY
				if (reply && reply[0] * 256 + reply[1] == freq) {
					break;
				}
			}
		}
	}

	// restores the frequencies when the page is being closed, in one write as there is no time to wait for anything
	abandon() {
		const bytes = [];
		(this.saved_freqs || []).forEach(function (freq, idx) {
			const data = [freq >> 8, freq & 0xFF];
			if (freq) {
				bytes.push(...(this.info.multi ? [0x7A, idx, idx] : []), 0x51, ...data, (data[0] + data[1]) & 0xFF);
			}
		}, this);
		this.link.write(bytes).catch(() => {});
	}
}

/* Scans with an ESP32-C5 module running Widscan58 firmware, using its monitor mode (see 'Widscan58Source' in scanner.py) */
class LocalWidscanScanner {
	constructor(link) {
		// (see scan_frequencies.py)
		this.ROTATION_HZ = SCAN_SETTINGS.c5_rotation_hz;
		this.READINGS = SCAN_SETTINGS.c5_readings;
		this.MAX_OFFSET_MHZ = SCAN_SETTINGS.c5_max_offset_mhz;
		this.BLOCK_MHZ = SCAN_SETTINGS.c5_block_mhz;
		this.NAMES = SCAN_SETTINGS.c5_channel_names;
		this.FRAME_LEVELS = SCAN_SETTINGS.c5_frame_levels;
		this.link = link;
		this.end_cmds = ['PROTOCOL RH'];
	}

	static crc32(bytes) {
		let crc = 0xFFFFFFFF;
		for (const val of bytes) {
			crc ^= val;
			for (let i = 0; i < 8; i++) {
				crc = (crc >>> 1) ^ (crc & 1 ? 0xEDB88320 : 0);
			}
		}
		return (crc ^ 0xFFFFFFFF) >>> 0;
	}

	// returns the next line (string) or frame ({type, payload}) in the received data, or undefined if none
	nextItem() {
		const data = this.link.data;
		while (data.length) {
			if (data[0] == 0xA5) {
				if (data.length < 6) {
					return undefined;
				}
				const length = data[4] + data[5] * 256;
				if (data[1] == 0x52 && length <= 8192) {
					if (data.length < length + 10) {
						return undefined;
					}
					const view = new DataView(new Uint8Array(data.slice(0, length + 10)).buffer);
					if (view.getUint32(length + 6, true) == LocalWidscanScanner.crc32(data.slice(0, length + 6))) {
						data.splice(0, length + 10);
						return {type: view.getUint8(2), payload: new DataView(view.buffer, 6, length)};
					}
				}
				data.shift();  // not a valid frame
			} else {
				const line_end = data.indexOf(10);
				const sync_pos = data.indexOf(0xA5);
				if (line_end >= 0 && (sync_pos < 0 || line_end < sync_pos)) {
					return String.fromCharCode(...data.splice(0, line_end + 1)).trim();
				}
				if (sync_pos < 0) {
					return undefined;
				}
				data.splice(0, sync_pos);  // partial line before a frame
			}
		}
		return undefined;
	}

	// sends a command (again if there is no reply) and returns its reply line
	async command(cmd, reply_start = 'OK') {
		let error = 'no reply';
		for (let i = 0; i < LOCAL_SCAN.MAX_ATTEMPTS; i++) {
			await this.link.write(new TextEncoder().encode(cmd + '\n'));
			const reply = await this.link.waitFor(() => {
				let item;
				while ((item = this.nextItem()) !== undefined) {
					if (typeof item == 'string' && (item.startsWith(reply_start) || item.startsWith('ERR'))) {
						return item;
					}
				}
			}, LOCAL_SCAN.REPLY_MS);
			if (reply && !reply.startsWith('ERR')) {
				return reply;
			}
			error = reply || error;
		}
		throw new Error(cmd + ': ' + error);
	}

	async commands(cmds) {
		for (const cmd of cmds) {
			await this.command(cmd);
		}
	}

	static receiverCommands(config) {
		return [config.gain_mode == 'HARDWARE' ? 'GAIN HARDWARE' : 'GAIN MANUAL ' + config.gain, 'FFT ' + config.nfft];
	}

	async begin() {
		const readJson = async (cmd, start) => JSON.parse((await this.command(cmd, start)).substring(start.length));
		this.link.data = [];
		const node_config = await readJson('CONFIG?', 'CONFIG ');
		await this.command('PROTOCOL MONITOR');
		const monitor = await readJson('STATUS?', 'STATUS ');
		if (monitor.throttle_hz == this.ROTATION_HZ) {  // left by a scan that was cut off; uses the module's defaults
			Object.assign(monitor, {throttle_hz: 1050, spec_every: 4, spec_bins: 256, spec_span_hz: 40000000,
				spec_detector: 1, nfft: 1024});
		}
		// monitor-mode settings to put back afterward, for other programs using the module
		this.end_cmds = ['CHANNELS DEFAULT', ...LocalWidscanScanner.receiverCommands(monitor), 'MODE ' + monitor.mode,
			'SPEC ' + [monitor.spec_every, monitor.spec_bins, monitor.spec_span_hz, monitor.spec_detector ? 'MAX' : 'MEAN'].join(' '),
			'THROTTLE ' + monitor.throttle_hz, 'PROTOCOL RH'];
		// uses the gain the module has as a node, so that the RSSI values are the same
		await this.commands([...LocalWidscanScanner.receiverCommands(node_config), 'METRICS RSSI', 'SPEC 0 256 40000000 MAX',
			'MODE GROUP', 'THROTTLE ' + this.ROTATION_HZ, 'SCAN START']);
	}

	// returns the groups of frequencies measured together (see 'groups()' in scanner.py)
	groups(freqs) {
		const groups = [];
		for (let start = freqs[0]; start <= freqs[freqs.length - 1]; start += 4 * this.BLOCK_MHZ) {
			for (const first of [start, start + this.BLOCK_MHZ]) {
				const group = freqs.filter(freq => [0, 2].includes(Math.floor((freq - first) / this.BLOCK_MHZ)));
				const parts = Math.ceil(group.length / this.NAMES.length);
				for (let part = 0; part < parts; part++) {
					groups.push(group.filter((freq, idx) => idx % parts == part));
				}
			}
		}
		const half = Math.ceil(groups.length / 2);
		return groups.slice(0, half).flatMap((group, idx) => [group, groups[half + idx]]).filter(group => group);
	}

	// returns the RSSI values in a levels frame if it is for the given frequencies, else null
	parseLevels(payload, freqs) {
		if (payload.byteLength < 32 + freqs.length * 4 || payload.getUint8(31) != freqs.length) {
			return null;
		}
		const tuned_mhz = payload.getUint32(8, true) / 1000;
		if (freqs.some(freq => Math.abs(freq - tuned_mhz) > this.MAX_OFFSET_MHZ)) {
			return null;
		}
		const values = [];
		for (let idx = 0; idx < freqs.length; idx++) {
			values[payload.getUint8(32 + idx * 4)] = payload.getUint8(32 + idx * 4 + 2);
		}
		return values.length == freqs.length && !values.includes(undefined) ? values : null;
	}

	async measure(freqs) {
		for (let i = 0; i < LOCAL_SCAN.MAX_ATTEMPTS; i++) {
			await this.command('CHANNELS ' + freqs.map((freq, idx) => this.NAMES[idx] + '=' + freq).join(' '));
			const readings = [];
			const done = await this.link.waitFor(() => {
				let item;
				while ((item = this.nextItem()) !== undefined) {
					const values = item.type == this.FRAME_LEVELS ? this.parseLevels(item.payload, freqs) : null;
					if (values) {
						readings.push(values);
					}
				}
				return readings.length >= this.READINGS ? true : undefined;
			}, LOCAL_SCAN.REPLY_MS);
			if (done) {
				return freqs.map((freq, idx) =>
					[freq, Math.round(readings.reduce((sum, values) => sum + values[idx], 0) / readings.length)]);
			}
		}
		throw new Error(__('No data from the node'));
	}

	async sweep(freqs, values_fn) {
		for (const group of this.groups(freqs)) {
			if (!values_fn(await this.measure(group))) {
				return;
			}
		}
	}

	async end() {
		await this.commands(this.end_cmds);
	}

	abandon() {
		this.link.write(new TextEncoder().encode(this.end_cmds.join('\n') + '\n')).catch(() => {});
	}
}

/* Opens the port, finds which type of node is on it, and returns the scanner for it */
async function connectLocalNode(link) {
	const esp_flag = link.port.getInfo().usbVendorId == LOCAL_SCAN.ESPRESSIF_VID;
	let no_data_flag = false;
	for (const baud_rate of esp_flag ? LOCAL_SCAN.BAUD_RATES.slice(0, 1) : LOCAL_SCAN.BAUD_RATES) {
		try {
			await link.open(baud_rate);
		} catch (err) {
			throw new Error(__('Unable to open the local port; it may be in use by another program, or unplugged'));
		}
		await localScanSleep(LOCAL_SCAN.BOOT_MS);
		let revision = await link.readBlock(0x22, 2, 5);  // READ_REVISION_CODE
		if (!revision && esp_flag) {
			// (a module left in Widscan58 monitor mode, as when a page was closed while scanning, only answers text
			//  commands; the newline ends any partial command)
			await link.write(new TextEncoder().encode('\nPROTOCOL RH\n'));
			await localScanSleep(LOCAL_SCAN.REPLY_MS);
			revision = await link.readBlock(0x22, 2, 5);
		}
		if (revision && revision[0] == 0x25) {
			const info = {api_level: revision[1], multi: false, count: 1, name: ''};
			if (info.api_level < 18) {
				throw new Error(__('The firmware on the node is too old'));
			}
			if (info.api_level >= 34) {
				const reply = await link.readBlock(0x40, 16);  // READ_FW_PROCTYPE
				info.name = reply ? String.fromCharCode(...reply.filter(val => val)).trim() : '';
			}
			if (info.api_level >= 32) {
				const reply = await link.readBlock(0x39, 1);  // READ_MULTINODE_COUNT
				info.count = reply ? reply[0] : 1;
				info.multi = info.count > 1;
			}
			if (info.count == 0) {
				throw new Error(__('The node has no receiver modules'));
			}
			info.esp32 = info.name.startsWith('Widscan58') || ['c5zero', 'xiaoc5', 'c5mkaio'].includes(info.name);
			const scanner = info.name.startsWith('Widscan58') ? new LocalWidscanScanner(link) : new LocalNodeScanner(link, info);
			scanner.type = info.esp32 ? 'esp32' : 'node';
			scanner.name = info.name || __('Node');
			return scanner;
		}
		no_data_flag = no_data_flag || (link.ended_count > 0 && !link.received);
		await link.close();
	}
	// (as Firefox does with some versions of the Windows driver for the CH340)
	throw new Error(no_data_flag ?
		__('The browser is not receiving data from the local port; see "doc/Band Scanner.md"') :
		__('No node found on the local port'));
}

/* Scans with the node on a local port until 'stop()' is called; 'options' has functions:
   findPort() returns (a promise for) the port, or null if not available
   getFreqs(type, channels_only) returns the frequencies to scan with the given type ('node' or 'esp32')
   isPaused()
   onStatus(state, type, name, error) with state 'connecting', 'scanning', 'no_port' or 'error'
   onValues(values) with [[freq, rssi], ...] */
class LocalBandScan {
	constructor(options) {
		this.options = options;
		this.stopped = false;
		this.scanner = null;
		this.done = this.run();
	}

	async run() {
		const options = this.options;
		while (!this.stopped) {
			let link = null;
			try {
				const port = await options.findPort();
				if (!port) {
					if (!this.stopped) {
						options.onStatus('no_port');
					}
					await this.waitRetry();
					continue;
				}
				options.onStatus('connecting');
				link = new LocalNodeLink(port);
				const scanner = await connectLocalNode(link);
				this.scanner = scanner;
				await scanner.begin();
				if (!this.stopped) {
					options.onStatus('scanning', scanner.type, scanner.name);
				}
				let all_freqs = [];
				let pass_num = 0;
				while (!this.stopped) {
					if (options.isPaused()) {
						await link.waitFor(() => undefined, 100);
						link.data = [];
						continue;
					}
					if (options.getFreqs(scanner.type).join() != all_freqs.join()) {  // (changes with the selected band)
						all_freqs = options.getFreqs(scanner.type);
						pass_num = 0;
					}
					const freqs = options.getFreqs(scanner.type,
						scanner.type == 'node' && pass_num % SCAN_SETTINGS.fill_pass_interval != 0);
					pass_num++;
					await scanner.sweep(freqs, values => {
						if (this.stopped || options.isPaused()) {
							return false;
						}
						options.onValues(values);
						return options.getFreqs(scanner.type).join() == all_freqs.join();
					});
				}
			} catch (err) {
				if (!this.stopped) {
					options.onStatus('error', null, null, err.message);
				}
			}
			if (link) {
				if (this.scanner && !link.lost) {
					await this.scanner.end().catch(() => {});
				}
				this.scanner = null;
				await link.close().catch(() => {});
			}
			await this.waitRetry();
		}
	}

	async waitRetry() {
		const retry_time = performance.now() + LOCAL_SCAN.RETRY_MS;
		while (!this.stopped && performance.now() < retry_time) {
			await localScanSleep(100);
		}
	}

	// ends scanning; returns a promise that is done when the port is closed
	stop() {
		this.stopped = true;
		return this.done;
	}

	// to be called when the page is being closed
	abandon() {
		this.stopped = true;
		if (this.scanner) {
			this.scanner.abandon();
		}
	}
}

/* Returns the value saved for a local port, which (as no port name is available) has its USB IDs and its position
   among the ports with the same ones */
function localPortKey(port, ports) {
	const ids = item => [item.getInfo().usbVendorId || 0, item.getInfo().usbProductId || 0].join(':');
	return ids(port) + ':' + ports.filter(other => ids(other) == ids(port)).indexOf(port);
}

/* Shows the browser's list of serial ports (to be called from a click), with only those having the USB IDs in 'key' if
   given, and calls 'select_fn(port, key)' if one is chosen; returns a promise for whether it was */
async function requestLocalPort(select_fn, key) {
	const [vendor_id, product_id] = (key || '').split(':').map(Number);
	let port;
	try {
		port = await localSerial().requestPort(vendor_id ? {filters: [{usbVendorId: vendor_id, usbProductId: product_id}]} : {});
	} catch (err) {
		return false;  // none chosen
	}
	const ports = await localSerial().getPorts();
	select_fn(port, localPortKey(port, ports.includes(port) ? ports : [...ports, port]));
	return true;
}

/* Shows a popup listing the local ports, similar to the 'Select Nodes' one; 'current_key' is that of the port in use
   (empty if using the server's nodes), and 'select_fn(port, key)' is called on selection (with an empty key for the server's nodes,
   which are only listed if 'with_server' is true) */
function showLocalPortPopup(current_key, select_fn, with_server = true) {
	const USB_NAMES = {0x303A: 'ESP32', 0x2341: 'Arduino', 0x2A03: 'Arduino', 0x1A86: 'CH340', 0x0403: 'FTDI', 0x10C4: 'CP210x',
		0x0483: 'STM32'};
	const popup_el = $('<div class="popup serial-port-list-popup">');
	popup_el.append($('<h2>').text(__('Select Port')));
	const content_el = $('<div class="popup-content">').appendTo(popup_el);
	const list_el = $('<div>').appendTo(content_el);
	const buttons_el = $('<p>').appendTo(content_el);

	function select(port, key) {
		$.magnificPopup.close();
		select_fn(port, key);
	}
	function addRow(table, name, desc, selected, click_fn) {
		const row = $('<tr>').appendTo(table);
		row.append($('<td>').append($('<code>').text(name)), $('<td>').text(desc));
		const action_cell = $('<td>').appendTo(row);
		if (selected) {
			action_cell.text(__('Selected'));
		} else {
			$('<button type="button">').text(__('Select')).attr('aria-label', __('Select') + ' ' + name)
				.on('click', click_fn).appendTo(action_cell);
		}
	}
	async function loadList() {
		const ports = localSerial() ? await localSerial().getPorts() : [];
		list_el.empty();
		const table = $('<table class="serial-port-list-table">');
		$('<tr>').append($('<th>').text(__('Port')), $('<th>').text(__('Description')),
			$('<th>').append($('<span class="screen-reader-text">').text(__('Actions')))).appendTo(table);
		if (with_server) {
			addRow(table, __('Server'), __('Nodes used by the server'), !current_key, () => select(null, ''));
		}
		ports.forEach(function (port, idx) {
			const info = port.getInfo();
			const key = localPortKey(port, ports);
			const hex = val => val.toString(16).toUpperCase().padStart(4, '0');
			const desc = info.usbVendorId == undefined ? '' :
				[USB_NAMES[info.usbVendorId], 'VID:PID ' + hex(info.usbVendorId) + ':' + hex(info.usbProductId)].filter(val => val).join(', ');
			addRow(table, __('Local') + ' ' + (idx + 1), desc, key == current_key, () => select(port, key));
		});
		$('<div class="table-wrap">').append(table).appendTo(list_el);
		if (!localSerial()) {
			list_el.append($('<p>').text(window.isSecureContext ?
				__('This browser does not support access to local serial ports (Web Serial).') :
				__('The browser does not allow access to local serial ports at this address; see "doc/Band Scanner.md".')));
		} else if (!ports.length) {
			list_el.append($('<p>').text(__('Use "Add Port" to choose a serial port on this computer.')));
		}
	}

	if (localSerial()) {
		// (the browser only gives access to ports after they are chosen in its own list)
		$('<button type="button">').text(__('Add Port')).on('click', async function () {
			if (!await requestLocalPort(select)) {
				loadList();
			}
		}).appendTo(buttons_el);
		buttons_el.append(' ');
		$('<button type="button">').text(__('Refresh')).on('click', loadList).appendTo(buttons_el);
		buttons_el.append(' ');
	}
	$('<button type="button" class="cancel">').text(__('Cancel')).on('click', () => $.magnificPopup.close()).appendTo(buttons_el);
	$.magnificPopup.open({items: {src: popup_el, type: 'inline'}});
	loadList();
}

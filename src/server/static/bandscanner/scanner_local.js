/* Band scanning with a node on a serial port of the computer running the browser (via Web Serial, or WebUSB on Android);
   uses the settings in scan_config.js */

const LOCAL_SCAN = {
	BOOT_MS: 2000,  // time for an Arduino to start after its port is opened
	BAUD_RATES: [115200, 921600],
	ESPRESSIF_VID: 0x303A,  // native USB port of ESP32 (ignores baud rate)
	REPLY_MS: 400,
	MAX_ATTEMPTS: 3,
	SINGLE_MS: 100,  // minimum time for a pass with only one frequency (or none that can be used)
	RETRY_MS: 5000,  // time before trying again after an error
};

function localScanSleep(ms) {
	return new Promise(resolve => setTimeout(resolve, ms));
}

/* Serial port of a USB CDC-ACM device (such as the native USB port of an ESP32-C5) used via WebUSB, with the parts of
   the Web Serial 'SerialPort' that are used here; for Android, where Web Serial only has Bluetooth ports */
class LocalUsbSerialPort {
	static OPEN_TRIES = 3;
	static REFUSED_MS = 700;  // if refused sooner than this then Android did not ask for permission
	static OPEN_RETRY_MS = 1500;
	static IN_TRANSFERS = 4;  // transfers kept waiting for received data, so that none is missed between them
	static TRANSFER_ERRORS = 20;  // failed transfers in a row (such as a USB protocol error) before giving up
	static OUT_TRIES = 3;
	static RETRY_MS = 100;  // time before trying again after a transfer error

	constructor(device) {
		this.device = device;
		this.readable = null;
		this.writable = null;
		this.detached = false;  // set when unplugged (the device is new when plugged in again)
		this.signals = {};
		this.transfer_errors = [];  // [[description, count], ...] of transfers that failed since opened
	}

	getInfo() {
		return {usbVendorId: this.device.vendorId, usbProductId: this.device.productId};
	}

	async open(options) {
		const device = this.device;
		if (this.readable) {
			throw new Error('Port already open');
		}
		await this.openDevice();
		this.transfer_errors = [];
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
			// DTR and RTS on, as a serial port is when opened (but not RTS for an ESP32, as with DTR off that resets it)
			this.signals = {dataTerminalReady: true, requestToSend: device.vendorId != LOCAL_SCAN.ESPRESSIF_VID};
			await this.setSignals({});
		} catch (err) {
			await device.close().catch(() => {});
			throw err;
		}
		this.readable = this.makeReadable();
		this.writable = new WritableStream({
			write: async chunk => {
				for (let i = 1; ; i++) {
					try {
						const result = await this.device.transferOut(this.out_endpoint.endpointNumber, chunk);
						if (result.status != 'ok') {
							this.noteError('out: ' + result.status);
						}
						return;
					} catch (err) {
						// (tries again after a transfer error, unless the device was unplugged or closed)
						this.noteError('out: ' + err.name);
						if (err.name != 'NetworkError' || !this.device.opened || this.detached ||
								i >= LocalUsbSerialPort.OUT_TRIES) {
							throw err;
						}
						await this.device.clearHalt('out', this.out_endpoint.endpointNumber).catch(() => {});
					}
				}
			}
		});
	}

	// opens the device; tries again if access to it was refused right away (without Android having asked for permission)
	async openDevice() {
		for (let i = 1; ; i++) {
			const start_time = performance.now();
			try {
				await this.device.open();
				return;
			} catch (err) {
				const time_ms = Math.round(performance.now() - start_time);
				if (i >= LocalUsbSerialPort.OPEN_TRIES || this.detached || time_ms > LocalUsbSerialPort.REFUSED_MS) {
					err.details = i + '/' + time_ms + 'ms';
					throw err;
				}
				await localScanSleep(LocalUsbSerialPort.OPEN_RETRY_MS);
			}
		}
	}

	// records a failed transfer, counting repeats of the same failure
	noteError(description) {
		const last = this.transfer_errors[this.transfer_errors.length - 1];
		if (last && last[0] == description) {
			last[1]++;
		} else if (this.transfer_errors.length < 10) {
			this.transfer_errors.push([description, 1]);
		}
	}

	// returns a description of the transfers that failed since opened, or '' if none
	errorInfo() {
		return this.transfer_errors.map(([description, count]) => description + (count > 1 ? ' x' + count : '')).join(', then ');
	}

	// SET_CONTROL_LINE_STATE: sets the DTR and RTS lines
	async setSignals(signals) {
		Object.assign(this.signals, signals);
		await this.controlOut(0x22, (this.signals.dataTerminalReady ? 1 : 0) | (this.signals.requestToSend ? 2 : 0));
	}

	controlOut(request, value, data) {
		const setup = {requestType: 'class', recipient: 'interface', request: request, value: value, index: this.control_number};
		return data ? this.device.controlTransferOut(setup, data) : this.device.controlTransferOut(setup);
	}

	makeReadable() {
		const pending = [];
		let errors = 0;
		const queue = () => {
			const transfer = this.device.transferIn(this.in_endpoint.endpointNumber, this.in_endpoint.packetSize * 16);
			transfer.catch(() => {});  // (those still waiting when the port is closed fail)
			pending.push(transfer);
		};
		// returns when data was received; fails if unable to receive more
		const pullData = async controller => {
			while (true) {
				let result;
				try {
					result = await pending.shift();
					errors = 0;
				} catch (err) {
					// (tries again after a transfer error, unless the device was unplugged or closed)
					this.noteError('in: ' + err.name);
					errors++;
					if (err.name != 'NetworkError' || !this.device.opened || this.detached ||
							errors > LocalUsbSerialPort.TRANSFER_ERRORS) {
						throw err;
					}
					await localScanSleep(LocalUsbSerialPort.RETRY_MS);
					await this.device.clearHalt('in', this.in_endpoint.endpointNumber).catch(() => {});
					queue();
					continue;
				}
				if (result.status != 'ok') {
					this.noteError('in: ' + result.status);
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
		};
		return new ReadableStream({
			start: () => {
				for (let i = 0; i < LocalUsbSerialPort.IN_TRANSFERS; i++) {
					queue();
				}
			},
			pull: async controller => {
				try {
					await pullData(controller);
				} catch (err) {
					this.noteError('ended: ' + err.name + ' ' + err.message);
					this.readable = null;  // (the device was unplugged or closed)
					controller.error(err);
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

	listen() {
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
	},

	portFor(device) {
		this.listen();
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
		await this.clearSignals();
		this.lost = false;
		this.closing = false;
		this.received = false;
		this.ended_count = 0;  // number of times the received data ended while the port was open
		this.data = [];
		this.writer = this.port.writable.getWriter();
		this.read_done = this.readLoop();
	}

	// turns off the DTR and RTS lines of an ESP32 (which the browser may turn on when it opens the port): as they go off when
	//  the page is closed or reloaded they could reset it, after which its USB port may not work until it is plugged in again;
	//  having DTR off with RTS on is what resets it, so RTS needs to be first
	async clearSignals() {
		if (this.port.setSignals && this.port.getInfo().usbVendorId == LOCAL_SCAN.ESPRESSIF_VID) {
			try {
				await this.port.setSignals({requestToSend: false});
				await this.port.setSignals({dataTerminalReady: false});
			} catch (err) {
				console.log('Unable to set serial port signals: ' + err);
			}
		}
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
		try {
			await this.writer.write(new Uint8Array(bytes));
		} catch (err) {
			const info = this.port.errorInfo ? this.port.errorInfo() : '';
			throw info ? new Error(err.message + ' [' + info + ']') : err;
		}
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
				const info = this.port.errorInfo ? this.port.errorInfo() : '';
				throw new Error(__('Connection to the local port was lost') + (info ? ' [' + info + ']' : ''));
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
	static REVISION_REQUEST = 0x22;
	static NODE_MODE_ATTEMPTS = 20;

	constructor(link, info) {
		this.scanning = false;  // true while an ESP32-C5 is in its scanner mode
		this.link = link;
		this.info = info;
		this.count = info.esp32 ? Math.max(info.count, 1) : 1;
		this.loop_us = 1000;
		this.checked_freqs = {};  // for an ESP32-C5: frequency -> true if supported by the seats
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

	// tunes a node for scanning; returns false if the frequency is not supported (the seat then stays on the one before)
	async tuneScan(idx, freq) {
		await this.tune(idx, freq);
		for (let i = 0; this.info.esp32 && i < 2 && !this.checked_freqs[freq]; i++) {
			const reply = await this.link.readBlock(0x03, 2);  // READ_FREQUENCY
			this.checked_freqs[freq] = !!reply && reply[0] * 256 + reply[1] == freq;
			if (!this.checked_freqs[freq] && i == 0) {
				await this.tune(idx, freq);  // (in case the command was lost)
			}
		}
		return !this.info.esp32 || this.checked_freqs[freq];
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
		freqs = freqs.filter(freq => this.checked_freqs[freq] !== false);
		for (let pos = 0; pos < freqs.length; pos += this.count) {
			const tuned = freqs.slice(pos, pos + this.count);
			for (let idx = 0; idx < tuned.length; idx++) {
				if (!await this.tuneScan(idx, tuned[idx])) {
					tuned[idx] = null;
				}
			}
			const deadline = performance.now() + SCAN_SETTINGS.c5_seat_max_wait_ms;
			await localScanSleep(this.info.esp32 ? SCAN_SETTINGS.c5_seat_wait_ms : SCAN_SETTINGS.tune_ms + SCAN_SETTINGS.filter_samples *
				Math.min(Math.max(this.loop_us / 1000, SCAN_SETTINGS.min_loop_ms), SCAN_SETTINGS.max_loop_ms));
			const values = [];
			for (let idx = 0; idx < tuned.length; idx++) {
				if (tuned[idx] == null) {
					continue;
				}
				let rssi = await this.readRssi(idx);
				// (an ESP32-C5 has no reading for a while after being tuned)
				while (this.info.esp32 && rssi <= SCAN_SETTINGS.c5_seat_no_rssi && performance.now() < deadline) {
					await localScanSleep(2);
					rssi = await this.readRssi(idx);
				}
				if (rssi > (this.info.esp32 ? SCAN_SETTINGS.c5_seat_no_rssi : 0)) {
					values.push([tuned[idx], rssi]);
				}
			}
			if (!values_fn(values)) {
				return;
			}
		}
	}

	// waits until the module answers as a node
	async waitNodeMode() {
		for (let i = 0; i < LocalNodeScanner.NODE_MODE_ATTEMPTS; i++) {
			const reply = await this.link.readBlock(LocalNodeScanner.REVISION_REQUEST, 2, 1);
			await localScanSleep(50);  // (for any other data to be received)
			if (reply && reply[0] == 0x25) {
				return;
			}
		}
		throw new Error(__('No reply from the node'));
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

/* Scans with an ESP32-C5 module running FPVGate firmware, using its scanner mode (see 'FPVGateSource' in scanner.py), or
   with its seats if that mode can't be used */
class LocalGateScanner extends LocalNodeScanner {
	static crc_table = null;

	constructor(link, info) {
		super(link, info);
		this.status = null;
	}

	static crc16(data, start, end) {
		if (!this.crc_table) {
			this.crc_table = Array.from({length: 256}, (item, idx) => {
				let val = idx;
				for (let i = 0; i < 8; i++) {
					val = (val >> 1) ^ (val & 1 ? 0x8408 : 0);
				}
				return val;
			});
		}
		let crc = 0xFFFF;
		for (let i = start; i < end; i++) {
			crc = (crc >> 8) ^ this.crc_table[(crc ^ data[i]) & 0xFF];
		}
		return crc ^ 0xFFFF;
	}

	// returns the frames in the received data, as {type, payload}
	nextFrames() {
		const data = this.link.data;
		const frames = [];
		let pos = 0;
		while (pos + 7 <= data.length) {
			if (data[pos] == 0xA5 && data[pos + 1] == 0x5A) {
				const length = data[pos + 3] + data[pos + 4] * 256;
				const end = pos + 5 + length;
				if (length <= 2048) {
					if (data.length < end + 2) {
						break;
					}
					if (LocalGateScanner.crc16(data, pos + 2, end) == data[end] + data[end + 1] * 256) {
						frames.push({type: String.fromCharCode(data[pos + 2]), payload: data.slice(pos + 5, end)});
						pos = end + 2;
						continue;
					}
				}
			}
			pos++;
		}
		data.splice(0, pos);
		return frames;
	}

	// returns the [[freq, level in dB], ...] in a record, or null if not complete
	static parseRecord(payload) {
		const HEADER_LEN = 12;
		const LEVEL_LEN = 14;
		const count = payload[2];
		if (!count || payload.length != HEADER_LEN + count * LEVEL_LEN) {
			return null;
		}
		const view = new DataView(new Uint8Array(payload).buffer);
		const levels = [];
		for (let pos = HEADER_LEN; pos < payload.length; pos += LEVEL_LEN) {
			if (view.getUint8(pos + 12) & 1) {  // failed measurement
				return null;
			}
			levels.push([view.getUint16(pos + 8, true), view.getInt16(pos + 4, true) / 100]);
		}
		return levels;
	}

	async writeText(line) {
		await this.link.write(new TextEncoder().encode(line + '\n'));
	}

	// sends a command until 'check_fn(frame)' returns a result for a received frame, and returns that
	async command(cmd, check_fn) {
		for (let i = 0; i < LOCAL_SCAN.MAX_ATTEMPTS; i++) {
			await this.writeText(cmd);
			const result = await this.link.waitFor(() => {
				for (const frame of this.nextFrames()) {
					const found = check_fn(frame);
					if (found) {
						return found;
					}
				}
			}, LOCAL_SCAN.REPLY_MS);
			if (result) {
				return result;
			}
		}
		throw new Error(__('No data from the node'));
	}

	// returns the values needed from the text sent for the 'status' command (in more than one part), or null if not complete
	static parseStatus(text) {
		const pilots = /^pilots ([\d,]+)$/m.exec(text);
		const gain = /^gain (\d+) /m.exec(text);
		const node = /^node .* gain (\d+) +map (-?[\d.]+)\.\.(-?[\d.]+) dB/m.exec(text);
		return pilots && gain && node ? {pilots: pilots[1], gain: Number(gain[1]), fast: /^scanmode fast/m.test(text),
			node_gain: Number(node[1]), min_db: Number(node[2]), max_db: Number(node[3])} : null;
	}

	async begin() {
		await super.begin();
		this.saved_levels = [];  // (the modes have separate settings, and those of the seats are reset)
		for (let idx = 0; idx < this.count; idx++) {
			await this.select(idx);
			const enter_at = await this.link.readBlock(0x31, 1);  // READ_ENTER_AT_LEVEL
			const exit_at = await this.link.readBlock(0x32, 1);  // READ_EXIT_AT_LEVEL
			this.saved_levels.push([enter_at ? enter_at[0] : 0, exit_at ? exit_at[0] : 0]);
		}
		try {
			this.scanning = true;
			await this.command('scan on', frame => frame.type == 'R');
			let status_text = '';
			const status = await this.command('status', frame => {
				if (frame.type == 'T') {
					status_text += String.fromCharCode(...frame.payload);
				}
				return LocalGateScanner.parseStatus(status_text);
			});
			if (!status.fast || status.max_db <= status.min_db) {
				throw new Error('No fast scanner mode');
			}
			this.status = status;
			if (status.node_gain != status.gain) {  // so that the RSSI values are the same
				await this.command('gain ' + status.node_gain, frame => frame.type == 'T');
			}
		} catch (err) {
			if (this.link.lost) {
				throw err;
			}
			await this.endScanner();
		}
	}

	// returns the module to node mode, and restores the levels of its seats
	async endScanner() {
		if (this.status) {
			if (this.status.node_gain != this.status.gain) {
				await this.writeText('gain ' + this.status.gain);
			}
			await this.writeText('pilots ' + this.status.pilots);
			await localScanSleep(50);
		}
		await this.waitNodeMode();
		this.scanning = false;
		for (let idx = 0; idx < this.count; idx++) {
			const [enter_at, exit_at] = this.saved_levels[idx];
			for (let i = 0; enter_at && exit_at && i < LOCAL_SCAN.MAX_ATTEMPTS; i++) {
				await this.select(idx);
				await this.link.writeBlock(0x71, [enter_at]);  // WRITE_ENTER_AT_LEVEL
				await this.link.writeBlock(0x72, [exit_at]);  // WRITE_EXIT_AT_LEVEL
				const enter_reply = await this.link.readBlock(0x31, 1);
				const exit_reply = await this.link.readBlock(0x32, 1);
				if (enter_reply && enter_reply[0] == enter_at && exit_reply && exit_reply[0] == exit_at) {
					break;
				}
			}
		}
	}

	async measure(freqs) {
		const readings = [];
		await this.command('pilots ' + freqs.join(), frame => {
			const record = frame.type == 'R' ? LocalGateScanner.parseRecord(frame.payload) : null;
			if (record && record.map(item => item[0]).join() == freqs.join()) {
				readings.push(record.map(item => item[1]));
			}
			return readings.length >= SCAN_SETTINGS.gate_readings;
		});
		const {min_db, max_db} = this.status;
		return freqs.map((freq, idx) => {
			const sorted = readings.map(levels => levels[idx]).sort((a, b) => a - b);
			const level = (sorted[(sorted.length - 1) >> 1] + sorted[sorted.length >> 1]) / 2;
			const rssi = Math.floor(Math.floor((level - min_db) * 1023 / (max_db - min_db) + 0.5) / 4);
			return [freq, Math.max(1, Math.min(254, rssi))];
		});
	}

	async sweep(freqs, values_fn) {
		if (!this.scanning) {
			await super.sweep(freqs, values_fn);
			return;
		}
		// (a pass is fast, so its values are shown at the same time, to not redraw the graph more than needed)
		const values = [];
		for (let pos = 0; pos < freqs.length; pos += SCAN_SETTINGS.gate_group_size) {
			values.push(...await this.measure(freqs.slice(pos, pos + SCAN_SETTINGS.gate_group_size)));
		}
		values_fn(values);
	}

	async end() {
		if (this.scanning) {
			await this.endScanner();
		}
		await super.end();
	}

	// (the settings of the seats can't be sent until the module is in node mode, so they are left at their defaults)
	abandon() {
		if (this.scanning) {
			this.link.write([LocalGateScanner.REVISION_REQUEST]).catch(() => {});
		} else {
			super.abandon();
		}
	}
}

/* Scans with an ESP32-C5 module running Widscan58 firmware, using its monitor mode (see 'Widscan58Source' in scanner.py), or
   with its seats if that mode can't be used */
class LocalWidscanScanner extends LocalNodeScanner {
	constructor(link, info) {
		super(link, info);
		// (see scan_frequencies.py)
		this.ROTATION_HZ = SCAN_SETTINGS.c5_rotation_hz;
		this.READINGS = SCAN_SETTINGS.c5_readings;
		this.MAX_OFFSET_MHZ = SCAN_SETTINGS.c5_max_offset_mhz;
		this.BLOCK_MHZ = SCAN_SETTINGS.c5_block_mhz;
		this.NAMES = SCAN_SETTINGS.c5_channel_names;
		this.FRAME_LEVELS = SCAN_SETTINGS.c5_frame_levels;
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
		await super.begin();
		try {
			this.scanning = true;
			await this.startMonitor();
		} catch (err) {
			if (this.link.lost) {
				throw err;
			}
			if (this.end_cmds.length > 1) {
				await this.commands(this.end_cmds);
			} else {  // monitor mode not started, or not known if it was
				await this.link.write(new TextEncoder().encode(this.end_cmds[0] + '\n'));
				await localScanSleep(50);
			}
			await this.waitNodeMode();
			this.scanning = false;
		}
	}

	async startMonitor() {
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
		if (!this.scanning) {
			await super.sweep(freqs, values_fn);
			return;
		}
		for (const group of this.groups(freqs)) {
			if (!values_fn(await this.measure(group))) {
				return;
			}
		}
	}

	async end() {
		if (this.scanning) {
			await this.commands(this.end_cmds);
		} else {
			await super.end();
		}
	}

	abandon() {
		if (this.scanning) {
			this.link.write(new TextEncoder().encode(this.end_cmds.join('\n') + '\n')).catch(() => {});
		} else {
			super.abandon();
		}
	}
}

/* Returns the scanner classes to try for a node, given what 'connectLocalNode()' returned; in 'race' sample mode an ESP32-C5
   is scanned with its seats, giving the (filtered) RSSI values used for race timing */
function localScannerClasses(info, sample_mode) {
	if (!info.esp32 || sample_mode == 'race') {
		return [LocalNodeScanner];
	}
	if (!info.generic) {
		return info.scanner_classes;
	}
	const found = info.scanner_classes.filter(item => info.checked_modes.get(item));
	const unchecked = info.scanner_classes.filter(item => !info.checked_modes.has(item));
	return found.length ? found : (unchecked.length ? unchecked : [LocalNodeScanner]);
}

/* Returns true if the sample mode can be selected for a node (see '_has_scanner_mode()' in scanner.py) */
function localHasScannerMode(info, sample_mode) {
	const modes = info.checked_modes;
	if (info.generic) {
		return [...modes.values()].includes(true) || (sample_mode == 'race' && !modes.size);
	}
	return info.esp32 && modes.get(info.scanner_classes[0]) !== false;
}

/* Opens the port, finds which type of node is on it, and returns the information about it */
async function connectLocalNode(link) {
	const esp_flag = link.port.getInfo().usbVendorId == LOCAL_SCAN.ESPRESSIF_VID;
	let no_data_flag = false;
	for (const baud_rate of esp_flag ? LOCAL_SCAN.BAUD_RATES.slice(0, 1) : LOCAL_SCAN.BAUD_RATES) {
		try {
			await link.open(baud_rate);
		} catch (err) {
			throw new Error(__('Unable to open the local port; it may be in use by another program, or unplugged') +
				(link.port instanceof LocalUsbSerialPort ?
					' (' + err.message + ' [' + [err.details, (await localUsbSerial.getPorts()).length].join('/') + '])' : ''));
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
			let stm32_flag = info.name.startsWith('STM32');
			if (info.multi && !stm32_flag) {
				const reply = await link.readBlock(0x11, 2);  // READ_RHFEAT_FLAGS
				stm32_flag = !reply || (reply[1] & 0x04) != 0;  // RHFEAT_STM32_MODE
			}
			if (info.count == 0) {
				throw new Error(__('The node has no receiver modules'));
			}
			const gate_flag = ['c5zero', 'xiaoc5', 'c5mkaio'].includes(info.name);  // FPVGate firmware
			const widscan_flag = info.name.startsWith('Widscan58');
			// (an ESP32-C5 with firmware that is not recognized; see 'is_generic_c5_node()' in node_modules.py)
			info.generic = info.multi && !stm32_flag && !gate_flag && !widscan_flag;
			info.esp32 = widscan_flag || gate_flag || info.generic;
			info.scanner_classes = info.generic ? [LocalGateScanner, LocalWidscanScanner] :
				[gate_flag ? LocalGateScanner : LocalWidscanScanner];
			info.checked_modes = new Map();  // scanner class -> true if the module has its scanner mode
			return info;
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
   findPort(skip_ports) returns (a promise for) the port, or null if not available; not one of those given (that failed)
   getFreqs(type, channels_only) returns the frequencies to scan with the given type ('node' or 'esp32')
   isPaused()
   getSampleMode() returns 'scanner' or 'race'
   onStatus(state, type, name, error, resuming, scanner_mode) with state 'connecting', 'scanning', 'no_port' or 'error';
     'resuming' is true until scanning again after the connection was lost while paused (which is not reported until
     scanning is resumed); 'scanner_mode' (if 'type' is given) is true if the sample mode can be selected
   onValues(values) with [[freq, rssi], ...] */
class LocalBandScan {
	constructor(options) {
		this.options = options;
		this.stopped = false;
		this.scanner = null;
		this.done = this.run();
	}

	// starts scanning with the node, using the scanner mode of an ESP32-C5 if selected and available; returns the scanner
	async startScanner(link, info) {
		const options = this.options;
		const sample_mode = options.getSampleMode();
		const classes = localScannerClasses(info, sample_mode);
		for (const [idx, scanner_class] of classes.entries()) {
			const scanner = new scanner_class(link, info);
			scanner.type = info.esp32 ? 'esp32' : 'node';
			scanner.name = info.name || (info.esp32 ? 'ESP32-C5' : __('Node'));
			scanner.sample_mode = sample_mode;
			this.scanner = scanner;
			await scanner.begin();
			if (scanner_class != LocalNodeScanner) {
				info.checked_modes.set(scanner_class, scanner.scanning || !!info.checked_modes.get(scanner_class));
			}
			if (scanner.scanning || idx == classes.length - 1) {
				break;
			}
			await scanner.end();
		}
		if (!this.stopped) {
			options.onStatus('scanning', this.scanner.type, this.scanner.name, undefined, undefined, localHasScannerMode(info, sample_mode));
		}
		return this.scanner;
	}

	async run() {
		const options = this.options;
		const usb_flag = localSerial() == localUsbSerial;
		let resuming = false;
		let failed_ports = [];  // with WebUSB: those that could not be used (until the next retry)
		while (!this.stopped) {
			let port = null;
			let link = null;
			let scanning = false;
			let lost_while_paused = false;
			try {
				if (usb_flag) {
					localUsbSerial.listen();
					await this.waitVisible();
				}
				if (this.stopped) {
					break;
				}
				port = await options.findPort(failed_ports);
				if (!port) {
					if (!this.stopped) {
						options.onStatus('no_port', null, null, null, resuming);
					}
					await this.waitRetry();
					continue;
				}
				options.onStatus('connecting', null, null, null, resuming);
				link = new LocalNodeLink(port);
				const info = await connectLocalNode(link);
				let scanner = await this.startScanner(link, info);
				scanning = true;
				resuming = false;
				let all_freqs = [];
				let pass_num = 0;
				while (!this.stopped) {
					if (options.isPaused()) {
						await link.waitFor(() => undefined, 100);
						link.data = [];
						continue;
					}
					if (options.getSampleMode() != scanner.sample_mode) {
						await scanner.end();
						scanner = await this.startScanner(link, info);
						pass_num = 0;
					}
					if (options.getFreqs(scanner.type).join() != all_freqs.join()) {  // (changes with the selected band)
						all_freqs = options.getFreqs(scanner.type);
						pass_num = 0;
					}
					const freqs = options.getFreqs(scanner.type, !scanner.scanning && pass_num % SCAN_SETTINGS.fill_pass_interval != 0);
					pass_num++;
					const start_time = performance.now();
					await scanner.sweep(freqs, values => {
						if (this.stopped || options.isPaused() || options.getSampleMode() != scanner.sample_mode) {
							return false;
						}
						options.onValues(values);
						return options.getFreqs(scanner.type).join() == all_freqs.join();
					});
					if (freqs.length <= 1) {
						await link.waitFor(() => undefined, LOCAL_SCAN.SINGLE_MS - (performance.now() - start_time));
						link.data = [];
					}
				}
			} catch (err) {
				lost_while_paused = scanning && options.isPaused();
				if (usb_flag) {
					await localScanSleep(200);  // (for the event if it was unplugged)
				}
				if (usb_flag && !scanning && port && !failed_ports.includes(port)) {
					failed_ports.push(port);
					if (!this.stopped && !port.detached && await options.findPort(failed_ports)) {
						await link?.close().catch(() => {});
						continue;  // (another one, as the browser may still list one that was unplugged)
					}
				}
				if (!this.stopped && !lost_while_paused) {
					options.onStatus('error', null, null, err.message, resuming);
				}
			}
			if (link) {
				if (this.scanner && !link.lost) {
					await this.scanner.end().catch(() => {});
				}
				this.scanner = null;
				await link.close().catch(() => {});
			}
			if (lost_while_paused) {
				resuming = true;
				while (!this.stopped && options.isPaused()) {
					await localScanSleep(100);
				}
			} else {
				await this.waitRetry();
				failed_ports = [];
			}
		}
	}

	async waitRetry() {
		const retry_time = performance.now() + LOCAL_SCAN.RETRY_MS;
		while (!this.stopped && performance.now() < retry_time) {
			await localScanSleep(100);
		}
	}

	// waits while the page is hidden, so that another one that is being used can have the module
	async waitVisible() {
		while (!this.stopped && document.hidden) {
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
	// (not for WebUSB, as Android may not list the device then)
	const [vendor_id, product_id] = localSerial() == localUsbSerial ? [] : (key || '').split(':').map(Number);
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

/* Returns true if the server is on a different computer than the browser: the page was not opened via 'localhost', or was
   with a port other than the server's (as when using an SSH tunnel) */
function isRemoteServer(server_port) {
	return !/^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname) ||
		Number(location.port || (location.protocol == 'https:' ? 443 : 80)) != server_port;
}

/* Shows a popup listing the local ports, similar to the 'Select Nodes' one; 'current_key' is that of the port in use
   (empty if not a local one), and 'select_fn(port, key)' is called on selection; if 'server' is given then what can be used by
   the server is also listed: its nodes and the port in 'server.port' (if any), and 'server.select_fn(port)' is called on
   selection of a port on the server computer (null for the server's nodes); these can be added if 'server.remote' is true */
function showLocalPortPopup(current_key, select_fn, server = null) {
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
	function selectServer(port) {
		$.magnificPopup.close();
		server.select_fn(port);
	}
	// shows the list of ports on the server computer, which is the same as on the Update Nodes page
	function addServerPort() {
		$.magnificPopup.close();
		show_serial_port_list_popup(__('Select Port'), __('Select'), port => port.configured ? __('Configured') :
			(isServerPort(port) && !current_key ? __('Selected') : null),
			server.select_fn);
	}
	function isServerPort(port) {
		return !!server.port && [port.device, port.recommended, ...(port.aliases || [])].includes(server.port);
	}
	// returns the [name, description] to show for the port in 'server.port', as in the list of ports on the server computer
	async function getServerPortText() {
		const msg = await Promise.race([new Promise(resolve => socket.emit('list_serial_ports', {}, resolve)),
			new Promise(resolve => setTimeout(resolve, 3000))]);
		const port = msg?.ports?.find(isServerPort);
		return [port ? port.device : server.port, (port && get_serial_port_desc(port)) || __('Port on the server computer')];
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
		if (server?.port) {
			list_el.empty().append($('<p>').text(__('Loading...')));
		}
		const server_port_text = server?.port ? await getServerPortText() : null;
		list_el.empty();
		const table = $('<table class="serial-port-list-table scan-port-table">');
		$('<tr>').append($('<th>').text(__('Port')), $('<th>').text(__('Description')),
			$('<th>').append($('<span class="screen-reader-text">').text(__('Actions')))).appendTo(table);
		if (server) {
			addRow(table, __('Server'), __('Nodes used by the server'), !current_key && !server.port, () => selectServer(null));
			if (server.port) {
				addRow(table, ...server_port_text, !current_key, () => selectServer(server.port));
			}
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
	if (server && server.remote) {
		$('<button type="button">').text(__('Add Server Port')).on('click', addServerPort).appendTo(buttons_el);
		buttons_el.append(' ');
	}
	$('<button type="button" class="cancel">').text(__('Cancel')).on('click', () => $.magnificPopup.close()).appendTo(buttons_el);
	$.magnificPopup.open({items: {src: popup_el, type: 'inline'}});
	loadList();
}

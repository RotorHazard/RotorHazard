// Service worker for the stand-alone Band Scanner page: the page is loaded from saved copies of its files (listed in
//  files.json), which are only replaced when the page asks for it (with its 'Update' button)

const CACHE_NAME = 'rh-band-scanner';
const LIST_FILE = 'files.json';

const fileUrl = name => new URL(name, self.registration.scope).href;

// gets the current version of a file from the web server (the browser's own cache is only used if still up to date)
async function fetchFile(name) {
	const response = await fetch(fileUrl(name), {cache: 'no-cache', mode: 'same-origin'});
	if (!response.ok) {
		throw new Error(name + ': ' + response.status);
	}
	return {name: name, type: response.headers.get('Content-Type') || '', data: await response.arrayBuffer()};
}

async function fetchFiles() {
	const list = await fetchFile(LIST_FILE);
	const names = JSON.parse(new TextDecoder().decode(list.data));
	return [list, ...await Promise.all(names.map(fetchFile))];
}

// replaces the saved files, after all of the new ones have been received
async function updateFiles() {
	const files = await fetchFiles();
	const cache = await caches.open(CACHE_NAME);
	await Promise.all(files.map(file => cache.put(fileUrl(file.name), new Response(file.data, {headers: {'Content-Type': file.type}}))));
	const urls = files.map(file => fileUrl(file.name));
	await Promise.all((await cache.keys()).filter(request => !urls.includes(request.url)).map(request => cache.delete(request)));
	return true;
}

// returns true if any file on the web server is different from the saved one
async function checkFiles() {
	const cache = await caches.open(CACHE_NAME);
	const changed = await Promise.all((await fetchFiles()).map(async function (file) {
		const saved = await cache.match(fileUrl(file.name));
		if (!saved) {
			return true;
		}
		const saved_data = new Uint8Array(await saved.arrayBuffer());
		const data = new Uint8Array(file.data);
		return data.length != saved_data.length || data.some((value, idx) => value != saved_data[idx]);
	}));
	return changed.includes(true);
}

self.addEventListener('install', function (event) {
	self.skipWaiting();
	event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.match(fileUrl(LIST_FILE))).then(saved => saved || updateFiles()));
});

self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

// handles 'check' and 'update' requests from the page; replies with the result, or null if failed (as when offline)
self.addEventListener('message', function (event) {
	const action = {check: checkFiles, update: updateFiles}[event.data];
	if (action) {
		event.waitUntil(action().catch(() => null).then(result => event.ports[0].postMessage(result)));
	}
});

self.addEventListener('fetch', function (event) {
	const request = event.request;
	if (request.method != 'GET' || new URL(request.url).origin != location.origin) {
		return;
	}
	const url = request.url.split(/[?#]/)[0];
	event.respondWith(caches.open(CACHE_NAME)
		.then(cache => cache.match(url == self.registration.scope ? fileUrl('index.html') : url))
		.then(saved => saved || fetch(request)));
});

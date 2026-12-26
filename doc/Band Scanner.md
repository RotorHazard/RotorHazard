# RotorHazard Band Scanner

The RotorHazard Band Scanner page shows the live signal levels (RSSI) across the 5.8 GHz band as a graph (to find which VTX channels are in use). It can be accessed using the "Band Scanner" item in the "..." menu, and it can also be run as a stand-alone app by browsing to [https://rotorhazard.com/scan](https://rotorhazard.com/scan)

<a href="img/RotorHazardBandScannerScreen1.jpg"><img src="img/RotorHazardBandScannerScreen1.jpg" alt="Band Scanner showing a VTX on F4 (5800 MHz)" width="500"></a>

## Operation

The recommended way to scan is with an [ESP32-C5 module](ESP32-C5%20Nodes.md), which scans the whole band in a fraction of a second. This can be the module used by the timer, or an additional module plugged into the computer running the browser (see [Using a Node on the Local Computer](#using-a-node-on-the-local-computer)). When an (old-style) RX5808 node is used, it scans much more slowly.

Scanning is only done while the page is open in a browser. If the hardware is being used by a race, scanning stops while the race is in progress.

* "Band" sets which band the graph covers (R, L or both), or "Freq" to show a single frequency
* "Graph type" sets whether the graph has a line through the data points, bars, or both; "History" shows the levels over time, with a line for each channel that has had a signal. The number next to it sets how many seconds are shown. The history graph can be panned and zoomed with the mouse, touch gestures or the scroll bar below it (up to the last 10 minutes)
* "Audio" plays a tone whose pitch goes up with the highest level on the graph: "Peak" plays it only while a peak is detected, and "All" plays it all the time. It can be useful as a "lost quad" finder
* "Sample mode" (only shown if the module has more than one) sets how an ESP32-C5 module is used: "Scanner" is the fastest, and "Race" shows the filtered values that the module provides to the timer during a race (and scans more slowly)
* "Scan using" (shown when more than one node can be used) selects the node to scan with
* "Pause" stops the scanning, and the graph then does not change until "Resume" is clicked on; click on/touch a bar or data point while paused to show its frequency and level, or hover the mouse over it to show them in a tooltip. For the history graph, "Pause" holds what is shown (while the scanning goes on), and "Resume" goes back to the live view
* "Values" lists the levels for the channels
* "Select Port" selects a node module plugged into the computer running the browser (or select "Server" to read from the nodes used by the server)
* The "i" button (on the top right) shows information about the band scanner, including its build number; on the stand-alone page it also has a selection for light or dark mode ("Automatic" uses the setting of the browser)

The highest peak is highlighted and shown below the graph, with its channel and frequency. A nearby channel with almost the same level, or another channel on the same frequency, is shown after it in parentheses. On the graph, peaks are labeled with their frequency. After a signal goes down, a gray bar (or line) shows where it was for a few seconds.

## Using a Node on the Local Computer

The "Select Port" button can select a node (ESP32-C5 module or Arduino-based USB node) that is plugged into the computer running the browser, separate from the nodes used by the server. The page reads from the node directly, so scanning is also possible during a race. "Add Port" shows the browser's list of serial ports; ports chosen there are then listed in the popup. The selection is saved in the browser. After the page is reloaded (or left and opened again) the port is reconnected automatically if the browser allows it; Firefox requires clicking the "Reconnect" button that is shown, and choosing the port again. To read from the nodes used by the server, select "Server".

This needs a desktop browser that supports Web Serial, such as Chrome, Edge, or Firefox (version 151 or later).

## Stand-alone Scanner (Computer / Android Phone)

The Band Scanner can also be used directly by browsing to [https://rotorhazard.com/scan](https://rotorhazard.com/scan), with an ESP32-C5 module attached to the computer or Android phone via a USB cable. On a computer with the RotorHazard files, it can also be opened (without an internet connection) with the `tools/BandScanner.html` file.

The browser keeps a copy of the page once it has been opened, so it can be opened again when the computer or phone is offline. When a newer version is available, an "Update" button is shown at the top of the page; click on it to switch to the new version. The page can also be installed as a PWA (Progressive Web App), with the "Install" button at the top of the page (shown when the browser allows it) or the browser's own "Install" option. On Android the installed app is added to the list of apps, and is only added to the home screen if that is set in the home-screen settings (such as "Add app icons to Home screen"); otherwise it can be dragged there from the list of apps.

## Technical Details

If an ESP32-C5 module is connected then it is used for scanning. Otherwise one of the nodes is used; by default it is the highest-numbered node with no frequency assigned, or the highest-numbered node if all have one. The node's frequency is restored when scanning stops. A regular node takes about 0.2 seconds for each frequency (time for the receiver to tune and for its filtered level to settle), so every third pass scans the whole band and the others only the channels, for a faster update. An ESP32-C5 module is scanned the same way in "Race" sample mode (or if its firmware does not have a scanner mode that can be used), as its filter takes time to fill after each frequency change (about 0.1 seconds with FPVGate firmware and 0.25 seconds or more with Widscan58, for eight frequencies at a time).

In "Race" sample mode there are no values for frequencies that the module does not support for race timing (such as E7 and E8 with FPVGate firmware). For the nodes of the server, the mode applies to everyone viewing the page, and is "Scanner" again after the server is restarted.

A module with firmware that is not recognized is used as an ESP32-C5 module if it has more than one seat (and is not an S32_BPill). After a seat's frequency is changed, the firmware needs to report an RSSI of 0 or 1 until it has a reading for the new frequency; otherwise the scan can show signals at the wrong frequencies.

If the server is running on a different computer (such as a Raspberry Pi), a USB node plugged into that computer can be used for scanning without adding it to the nodes of the timer: click on "Select Port" and then "Add Server Port", and select its port in the list. The node is used by everyone viewing the page until "Server" is selected, the port is added to the timer's nodes, or the server is restarted. It can scan during a race, but this adds traffic on the network connection to the RotorHazard server, so it should be used with caution during races.

A node with no frequency assigned can scan during a race, as can an ESP32-C5 module if none of its nodes have one. The nodes on an S32_BPill board cannot scan during a race, because changing the frequency of one briefly interrupts the others. A node on the local computer is not used by the server, so it can scan at any time.

The upper limit of the graph is raised if a level above 200 is received. After a peak (or any signal more than twice the background noise) goes down, the gray bar lowers over 10 seconds.

The highest peak (if it is above the background noise) is shown once it has been at the same frequency for half a second. After it is gone, its text below the graph stays for two seconds, or until a new peak is shown. Frequencies within 10 MHz of each other (such as R4 and A6) are treated as one peak: the display moves between them without waiting, to whichever has the higher level, and if the levels are the same then bands R, F and L are preferred, in that order. If another channel has the same frequency (such as F8 for R7) then it is shown after it in parentheses. Otherwise, if another channel within 10 MHz has a level no more than 5 below the peak, the strongest of these is shown after it in parentheses (for at least two seconds, and until it is more than 8 below or another one is at least 3 higher). With an ESP32-C5 module in "Scanner" mode, a peak also needs to be there on two scans in a row, so that brief noise is not shown as one; a peak that is on a channel only moves to a frequency within 10 MHz if the median level there over the last 9 scans is at least 3 higher, or if the level is at least 10 higher for 3 scans in a row; and the channel in parentheses is chosen using the median level over the last 5 scans.

The other peaks that are above the background noise are labeled on the graph too, if there is room. One within 32 MHz of a signal more than twice as high (above the background noise) is not labeled, because a strong signal can show smaller false peaks at its sides. The same is done for one where the level does not go down much between it and a higher one.

Browsers only allow access to local serial ports for pages from "localhost" or an "https:" address. To use the band scanner with a server on another computer (such as a Raspberry Pi), do one of the following:

* Use an SSH tunnel: on the local computer run `ssh -L 5001:localhost:5000 user@server-address` (with the server's user name and address), leave it running, and browse to `http://localhost:5001`
* In Chrome or Edge, go to `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, enter the server's address (such as `http://192.168.1.10:5000`), set it to "Enabled", and restart the browser
* In Firefox, go to `about:config` and set `dom.securecontext.allowlist` to the server's address without the port number (such as `192.168.1.10`)

The browser settings make the browser trust the given address as if it were secure, so only use them for a server on your own network.

On an Android phone or tablet, Chrome uses WebUSB instead (as its Web Serial only has Bluetooth ports). This works with an ESP32-C5 module plugged in via its own USB port, but not with nodes that use a USB-serial chip (such as the CH340 on many Arduino boards). Android asks for permission to access the module when it is chosen, and again when the page reconnects to it after it is unplugged and plugged back in; if the module is not found then the page shows the "Reconnect" button, which shows the list for choosing it again. Only one page or app can use the module at a time, so close any others that have the Band Scanner open. Firefox on Android, and browsers on iPhone and iPad, do not support access to USB devices.

If the page shows that the browser is not receiving data from the local port: Firefox on Windows is known to have this problem with nodes that use a CH340 USB chip (as many Arduino boards do) and version 3.9.2024.9 of its driver ([Firefox bug 2053974](https://bugzilla.mozilla.org/show_bug.cgi?id=2053974)). Use Chrome or Edge instead, or try updating the CH340 driver; version 4.0.2026.02 is reported to work. (The driver version is shown in the Windows Device Manager, in the properties of the port.)

<br/>

-----------------------------

See Also:  
[doc/User Guide.md](User%20Guide.md#band-scanner)  
[doc/ESP32-C5 Nodes.md](ESP32-C5%20Nodes.md)  
[doc/USB Nodes.md](USB%20Nodes.md)  
[doc/Frequency Reference.md](Frequency%20Reference.md)

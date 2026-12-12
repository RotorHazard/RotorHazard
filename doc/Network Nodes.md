# Network Nodes

A node may be connected to the RotorHazard server over the network, through a bridge that passes the node's serial data to and from a TCP port. The node runs the standard node code, and the server talks to it exactly as it does to a [USB node](USB%20Nodes.md). Network nodes may be used along with the timer's own nodes and USB nodes.

#### Adding a Network Node

On the _Advanced Settings_ page in the _Hardware_ panel, add the bridge's address in the _Serial Ports_ section, in the form `socket://host:port`; for instance `socket://192.168.1.51:2217` or `socket://gate1.local:2217`. If no node answers at the address, the port is not added.

#### Bridges

Any bridge that forwards raw serial data over a TCP port may be used, for example:

* A computer with the node plugged in via USB, running pyserial's [tcp_serial_redirect.py](https://github.com/pyserial/pyserial/blob/master/examples/tcp_serial_redirect.py) example script (Python with the `pyserial` library installed). It takes the serial port, the node's baud rate and the TCP port to listen on; for instance `python tcp_serial_redirect.py COM7 115200 -P 2217` on Windows, or `python3 tcp_serial_redirect.py /dev/ttyUSB0 115200 -P 2217` on Linux. (The baud rate defaults to 9600, so it needs to be given.) The computer's firewall needs to allow incoming connections on the TCP port.
* A Linux computer running [ser2net](https://github.com/cminyard/ser2net), configured for a raw TCP connection to the node's serial port.
* An ESP32-based or other Ethernet-to-serial bridge.

#### Notes

* The server connects with Nagle's algorithm off (TCP_NODELAY). The bridge should also forward each byte as soon as it arrives, and set TCP_NODELAY on its side: the node protocol sends many small requests, and buffering them adds tens of milliseconds to each one.
* Use a wired network. Each node is polled with many short request/reply exchanges, so Wi-Fi delays slow down every update. Lap times are corrected for half of each request's round-trip time, which assumes the delay is the same in both directions; uneven Wi-Fi delays reduce lap-time accuracy.
* A network node that stops answering for about 2 seconds (node or bridge powered off, cable pulled) is treated like an unplugged USB node: the server retries the connection, every 2 seconds at first and up to every 10 seconds, and restores the node's settings when it answers again. A configured network node that does not answer when the server starts is opened once it does (between races), even if its bridge was reachable all along.
* Only `socket://` URLs are supported (not `rfc2217://`).
* The `List Ports` button, below the port entries in the _Serial Ports_ section (on the _Advanced Settings_ page in the _Hardware_ panel), shows configured network nodes, and whether they respond.

<br/>

-----------------------------

See Also:  
[doc/USB Nodes.md](USB%20Nodes.md)  
[doc/ESP32-C5 Nodes.md](ESP32-C5%20Nodes.md)  
[doc/Hardware Setup.md](Hardware%20Setup.md)  
[doc/Software Setup.md](Software%20Setup.md)

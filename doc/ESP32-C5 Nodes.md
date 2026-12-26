# ESP32-C5 Nodes

An ESP32-C5 module running [Widscan58](https://github.com/CapnBry/widscan58) firmware acts as an 8-node receiver for RotorHazard: the ESP32-C5's dual-band Wi-Fi radio scans the 5.8 GHz video channels, so no RX5808 modules are needed. The module appears to the server as a serial multi-node with eight seats, and its frequencies and EnterAt/ExitAt levels are set in RotorHazard as for other nodes.

When a module is connected to the server (via USB or a network), the [Band Scanner](Band%20Scanner.md) page uses it to scan the 5.8 GHz band, when it is not in use by a race. The page can also use a module plugged into the computer running the browser; see [Using a Node on the Local Computer](Band%20Scanner.md#using-a-node-on-the-local-computer).

A C5 running Widscan58 and connected to the user's local system can also be used with the Widscan58 band scanner. You can access this tool through the "..." menu in RotorHazard under "Widscan58 tools". (It cannot be used this way over a network, or simultaneously for scanning and race timing.) This tool is installable for offline use as a PWA (Progressive Web App).

<a href="img/ESP32-C5-Zero_20261212_1.jpg"><img src="img/ESP32-C5-Zero_20261212_1.jpg" alt="ESP32-C5-Zero connected to a Liva Q1D MiniPC" width="500"></a>

_ESP32-C5-Zero connected to a Liva Q1D MiniPC_

## Tested Hardware

* [Seeed Studio XIAO ESP32-C5](https://www.seeedstudio.com/Seeed-Studio-XIAO-ESP32C5-p-6609.html) (with external antenna attached)
* [Waveshare ESP32-C5-Zero](https://docs.waveshare.com/ESP32-C5-Zero)
* [Waveshare ESP32-C5-MINI-KIT](https://docs.waveshare.com/ESP32-C5-MINI-KIT)

## Connection Options

### USB to a Computer Running the Server

The module may be plugged via USB into any computer that can run the RotorHazard server; see [doc/Software Setup.md](Software%20Setup.md#otheros) for running the server on operating systems other than the Raspberry Pi OS. This includes small mini PCs, some of which run off 12VDC and can be powered from the same battery as other equipment at the field.

Add the module's serial port using the `Select Nodes` function, or using the _Serial Ports_ section on the _Advanced Settings_ page in the _Hardware_ panel, where the `List Ports` button shows the available ports (see [doc/USB Nodes.md](USB%20Nodes.md)). On Windows the module appears with a name like "COM5", and on Linux with a name like "/dev/ttyACM0" (a `/dev/serial/by-id/...` name is preferable, as it stays the same when the module is plugged into a different USB port).

See [Updating the Firmware](#updating-the-firmware) below for flashing the module.

### Networked Serial Port

The module may be plugged via USB into a computer (or other device) that passes its serial data to and from a TCP port, and the server connects to it over the network with a `socket://host:port` address; see [doc/Network Nodes.md](Network%20Nodes.md). A wired network is recommended.

### Wired UART Connection to a Raspberry Pi

The module may be wired to the serial port (UART) on the GPIO header of the Raspberry Pi running the server, much like the STM32 processor on an S32_BPill board. Four wires are needed: 5V, ground, and the transmit and receive lines (crossed over, so that each side's TX goes to the other side's RX). Widscan58 runs the UART at 921600 baud. Connected modules may be flash-updated from the _Update Nodes_ page (see [below](#updating-the-firmware)).

![ESP32-C5 to Raspberry Pi wiring](img/ESP32-C5_RPi_wiring.png)

The physical pin locations on the Raspberry Pi header and the **Seeed Studio XIAO ESP32-C5** are shown below.

![ESP32-C5 to Raspberry Pi wiring, physical layout](img/ESP32-C5_RPi_wiring_physical.png)

Wiring connections to the XIAO's EN (reset) and BOOT pads (on the bottom of the module) is optional. These lines allow the server to put the module into its firmware-download mode when the module does not have Widscan58 firmware running (such as a new module, or after a failed update); without them, this is done by holding the module's BOOT button while pressing its reset button.

On the **Waveshare ESP32-C5-Zero**, use its 5V, GND, TX and RX pins.

![ESP32-C5-Zero to Raspberry Pi wiring, physical layout](img/ESP32-C5-Zero_RPi_wiring_physical.png)

Note that variants of ESP32-C5 modules can have different layouts, so be sure to check the pinout carefully. The module must be a "C5" type (with 5G support).

The Raspberry Pi's serial port needs to be configured as described in steps 2 and 3 of [doc/Software Setup.md](Software%20Setup.md#2-configure-interface-options) (as for the S32_BPill): the serial console disabled, the serial port hardware enabled, and the "dtoverlay=miniuart-bt" line added to the 'boot' _config.txt_ file. (The "mini UART" that is otherwise on the GPIO header is not reliable at 921600 baud.) Then add `/dev/serial0` using the `Select Nodes` function, or using the _Serial Ports_ section on the _Advanced Settings_ page in the _Hardware_ panel.

## Updating the Firmware

A module connected to the server may be flash-updated from the _Update Nodes_ page (via the `Update Nodes` button in the _System_ panel on the _Settings_ page). The module may also be flashed using the [Widscan58 web UI](https://capnbry.github.io/widscan58/).

## Node Modules Hardware Settings

When an ESP32-C5 module is connected, the _Advanced Settings_ page has a _Node Modules_ panel that shows information about the module (port, seats, firmware version, chip, etc). A module with firmware that is not recognized is listed as "Generic ESP32-C5". **These settings are for developer use and are not intended for end-user tuning.** For a module running Widscan58 firmware, these receiver settings may also be changed there:

* _RX Gain Mode_: Manual, or Hardware (AGC)
* _RX Gain_: the gain used in Manual mode; higher values reach further, but a nearby VTX overloads the receiver sooner
* _Level Reported_: RSSI (channel power) or SNR (power over the noise floor)
* _FFT Size_: larger sizes give finer frequency resolution but slower updates (default 64)
* _LO Mode_: Group (channels within 40 MHz share a receiver tuning) or Single (one tuning per channel)

Changes are sent to the module at once; use the `Save to Module` button to keep them after the module restarts. A change to _RX Gain_ or _Level Reported_ moves the seat levels, so the EnterAt and ExitAt values may need adjusting afterward. The settings cannot be changed while a race is running (or not yet saved).

## Firmware Development

For what firmware needs to support to work with RotorHazard, see [doc/ESP32-C5 Firmware Details.md](ESP32-C5%20Firmware%20Details.md).

<br/>

-----------------------------

See Also:  
[doc/USB Nodes.md](USB%20Nodes.md)  
[doc/Network Nodes.md](Network%20Nodes.md)  
[doc/Hardware Setup.md](Hardware%20Setup.md)  
[doc/Software Setup.md](Software%20Setup.md)

# ESP32-C5 Firmware Details

This page is for developers of firmware for [ESP32-C5 nodes](ESP32-C5%20Nodes.md). Firmware other than Widscan58 can be used if it implements the RotorHazard node serial protocol as described below. The reference implementation is in [src/node/commands.cpp](../src/node/commands.cpp) and [src/node/commands.h](../src/node/commands.h).

## Serial Protocol

* To read a value, the server sends a one-byte command, and the firmware replies with the data followed by a checksum byte. To write a value, the server sends the command byte, the data and a checksum byte, and there is no reply. The checksum is the sum of the data bytes (without the command byte), modulo 256.
* 16-bit values are sent high byte first. Text values are 16 bytes, padded with zeros.
* Replies need to arrive within 0.25 seconds, and should be sent without delay because pass times are calculated from when the reply is received.
* Unknown commands need to be ignored, with no reply. (The Band Scanner sends text commands to unrecognized firmware to check if it has a scanner mode.)
* On a UART connection the baud rate needs to be 921600 or 115200.

## Commands

| Read command | Data in reply |
|---|---|
| 0x22 Revision code | 0x25, then the node API level (currently 36) |
| 0x39 Seat count | 1 byte |
| 0x3A Current seat | 1 byte, starting at 0 |
| 0x3C Slot index | 1 byte; same as the current seat |
| 0x11 Feature flags | 2 bytes; needs to be 0 |
| 0x3D Firmware version | Text; may not be empty |
| 0x3E Build date | Text |
| 0x3F Build time | Text |
| 0x40 Processor type | Text; see [below](#module-detection) |
| 0x03 Frequency | 2 bytes, in MHz |
| 0x04 Frequency check | 1 byte; 1 if the seat is able to receive on its frequency, 0 if not |
| 0x31 EnterAt level | 1 byte |
| 0x32 ExitAt level | 1 byte |
| 0x23 Node peak RSSI | 1 byte |
| 0x24 Node nadir RSSI | 1 byte |
| 0x0D Pass data | 8 bytes; see [below](#pass-and-history-data) |
| 0x0E History data | 8 bytes; see [below](#pass-and-history-data) |

| Write command | Data |
|---|---|
| 0x7A Current seat | 1 byte |
| 0x51 Frequency | 2 bytes, in MHz |
| 0x71 EnterAt level | 1 byte |
| 0x72 ExitAt level | 1 byte |
| 0x78 End crossing | 1 byte (not used); ends the pass in progress on the seat |
| 0x75 Status message | 2 bytes; may be ignored |

The commands for frequency, levels, pass data and history data apply to the current seat. The server reads values back after writing them, so a read needs to return the value just written.

## Seat Behavior

* RSSI values are 1 to 254. Values of 0 and 255 are treated as invalid.
* Each seat needs to report a frequency that is not zero, including before the server has set one.
* A frequency of 1111 means the seat is not used. It needs to be accepted and read back like any other.
* After a frequency change, the seat needs to report an RSSI of 0 or 1 until it has a reading for the new frequency.
* A pass begins when the RSSI is at or above the EnterAt level, and ends when it goes below the ExitAt level.

## Pass and History Data

The server reads these for each seat about 10 times per second.

| Pass data (0x0D) | Size |
|---|---|
| Pass count; increased by one when a pass ends (255 is followed by 0) | 1 byte |
| Milliseconds since the peak of the last pass (the middle of the time the RSSI was at its peak value) | 2 bytes |
| Current RSSI | 1 byte |
| Node peak RSSI (highest since the frequency was set) | 1 byte |
| Peak RSSI of the last pass | 1 byte |
| Time between RSSI readings, in microseconds | 2 bytes |

| History data (0x0E) | Size |
|---|---|
| Flags: 0x01 if a pass is in progress, 0x02 if the history entry is a peak (otherwise it is a nadir) | 1 byte |
| Lowest RSSI between passes | 1 byte |
| Node nadir RSSI (lowest since the frequency was set) | 1 byte |
| History entry: RSSI | 1 byte |
| History entry: milliseconds since it began | 2 bytes |
| History entry: duration in milliseconds | 2 bytes |

The history entries are the peaks and nadirs of the RSSI, which are used for the graph on the _Marshal_ page. Each one is sent once, oldest first. If there is none to send then its values are all zero.

## Module Detection

* A module is treated as "Generic ESP32-C5" if it has more than one seat and its processor type is not recognized. The type may be any text that does not start with "Widscan58" or "STM32", and is not one used by FPVGate ("c5zero", "xiaoc5" or "c5mkaio").
* A module with an unrecognized type can be flash-updated from the _Update Nodes_ page only when it is connected via the ESP32-C5's own USB port.

## Scanner Mode

A scanner mode is optional. If the firmware has one that is supported, the [Band Scanner](Band%20Scanner.md) uses it to scan much faster. Otherwise it scans by changing the frequencies of the seats, and the "Sample mode" selector is not shown.

With firmware that is not recognized, the Band Scanner checks for these scanner modes, in this order, the first time it is used after the module is connected:

| Scanner mode | Commands used to start it |
|---|---|
| [FPVGate](https://github.com/LouisHitchcock/FPVGateC5MK) | `scan on`, then `status` |
| [Widscan58](https://github.com/CapnBry/widscan58) | `CONFIG?`, then `PROTOCOL MONITOR`, `STATUS?`, several settings commands, and `SCAN START` |

* The commands are lines of text, sent on the same connection as the node commands. Each one needs to be answered within 0.4 seconds, and is sent up to three times.
* To be used, the firmware needs to give the same replies and measurement data as the original. The commands and data formats that RotorHazard uses are in [src/server/scanner.py](../src/server/scanner.py) (see `FPVGateSource` and `Widscan58Source`). For new firmware, the Widscan58 commands are recommended.
* When scanning stops, the module needs to return to answering node commands: for Widscan58 after `PROTOCOL RH`, and for FPVGate when it receives a node command (0x22). The server then sets the frequencies and levels of the seats again.

<br/>

-----------------------------

See Also:  
[doc/ESP32-C5 Nodes.md](ESP32-C5%20Nodes.md)  
[doc/Band Scanner.md](Band%20Scanner.md)

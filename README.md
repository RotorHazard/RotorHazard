![RotorHazard Logo](/src/server/static/image/RotorHazard%20Logo.svg)

# RotorHazard
**FPV Race Timing and Event Management**

RotorHazard is an open-source timing and event management system for FPV drone racing. It tracks video signals broadcast by race drones and processes them with a central server. The server's web interface provides race management, pilot/spectator information, and race results. RotorHazard's capabilities can be extended by [plugins](doc/Plugins.md).

> [!TIP]
>Join a community to discuss RotorHazard: [Discord](https://discord.gg/ANKd2pzBKH) | [Facebook](https://www.facebook.com/groups/rotorhazard)
>
> Sponsor RotorHazard's development: [GitHub](https://github.com/sponsors/HazardCreative) | [Patreon](https://www.patreon.com/rotorhazard)


## Features
* Accurate race timing both indoors and outdoors, even in difficult multipathing environments
* **Never miss a lap**; Recover laps with full accuracy by re-processing recorded race history (marshaling)
* Self-contained on local hardware, no internet connection needed
* Install directly to the race manager's system or to a dedicated server
* Connect other systems and extend functionality via [plugins](doc/Plugins.md)
* Runs on devices supporting Python, with timing hardware connected via USB, network, or GPIO (on Raspberry Pi)

### Timing
* Accurately tracks analog and digital (HD) video transmitters
* Simple visual system calibration
* Learns calibration values for each pilot and automatically applies them to new races (adaptive calibration)
* Verified accuracy by independent 3rd party testing
* Server synchronization compensates for poor network connectivity

### Event Management
* Run events with hundreds of pilots and race heats
* Manage pilots, heats, classes, and race formats before or after races are run
* Supports common event/race formats and ranking structures; custom structures extensible by plugin
* Statistics broken out by event, class, heat, and round
* Generates overlay displays and results pages for use with live streaming software such as OBS
* LED and audio support indicate race staging, starts, lap times, and other events
* Send live updates of lap times and split times to external systems such as pilot OSD

<br />

> [!IMPORTANT]
> Live documentation may contain information that does not apply to the current release. For documentation relating to the *current stable version only*, follow the [Documentation](https://github.com/RotorHazard/RotorHazard/releases/latest#documentation) link on the [latest-release page](https://github.com/RotorHazard/RotorHazard/releases/latest).

## Getting Started

RotorHazard consists of three primary components: server, timing (signal measurement), and frontend interface. The server is required; using measurement and front-end are optional.

**To build a system, choose a style from the available [Build Resources](resources/README.md) that includes the components and features you need.** Available styles include minimal options to connect a receiver directly to a laptop, fully-featured standalone systems with many optional features, and information on legacy hardware.

### Server

The RotorHazard server aggregates timing signals, handles event structure, calculates results, provides the management interface, and communicates with external systems. It can be run on systems where Python is available.

- If you plan to connect your signal meansurement components through a GPIO, the recommended and best supported hardware is a **Raspberry Pi**.

> [!TIP]
> The [RotorHazard Install Manager](https://github.com/RotorHazard/RH_Install-Manager) can greatly simplify installation to the Raspberry Pi. Once you have installed the operating system to your SD card, download and run the Install Manager.

> [!IMPORTANT]
> The 'main' branch in the GitHub repository will usually contain the latest development code, which may not be stable. To install or upgrade to the latest stable release, please visit the [latest-release page](https://github.com/RotorHazard/RotorHazard/releases/latest).


### Timing / Signal Measurement

RotorHazard's signal measurement component tracks FPV drones by the RF output of their video broadcast. Receivers are tuned to active race channels and monitor signal strength. Multiple styles of receivers are supported.

- The current recommended sensor is the ESP32-C5 module, which supports 8 seats with a single, inexpensive device.
- The common RX5808 module is supported and provides a single seat.
- Other systems can be used with a plugin, such as a commercial measurement device or flight simulator.


### Frontend (Event Management) Interface

The frontend interface for event management and viewing results is accessed via web browser. The server can be accessed by any device (laptop, phone, tablet) with a modern browser (Firefox, Chrome, Safari) on any operating system (Windows, MacOS, Android, iOS).

- Once the server is running, connect to the server's address using standard IP-based networking.
- No dedicated software or app is necessary to access the interface.

<br />

## Additional Resources

RotorHazard's features and functionality can be greatly extended beyond the core system.

### Plugins

Plugins allow 3rd parties to develop code which runs on the RotorHazard server and include external system connectors, event formats, data management tools, effects, utilities, and much more.
- [Community Plugins](https://rotorhazard.github.io/community-plugins/) may be found within RotorHazard's interface. From here, plugins are easily downloaded, installed, and upgraded.
- See [Plugins](doc/Plugins.md) for information on manual installation.
- Individual plugins may have specific setup requirements. Read each plugin's documentation before use.

### Wiki

Many additional resources are available from the [Wiki](https://github.com/RotorHazard/RotorHazard/wiki), including extended tutorials, build tools, SD card images, and video content. Browsing these resources is strongly recommended for new users.

<br />

## Feedback

To report bugs or request features, please [post a GitHub issue](https://github.com/RotorHazard/RotorHazard/issues). When reporting issues, use the "Download Logs" button and include the generated '.zip' file.

Community contributions are welcome and encouraged; see [Development](doc/Development.md) for more information.
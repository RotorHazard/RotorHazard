# RotorHazard Hardware Build Resources

All supported build styles offer full timing accuracy. They differ in size, cost, and ease of use.

> [!NOTE]
> The current recommended build is an ESP32-C5 module connected to any easily obtainable PC. RX5808 modules are more expensive with lesser performance. All older build styles are still fully supported.

## Receiver modules

For signal measurement, RotorHazard supports two types of receiver modules.

### ESP32-C5

The [ESP32-C5](../doc/ESP32-C5%20Nodes.md) is the best-performing and most cost-effective 
receiver module. One C5 can monitor 8 channels and it does not require a separate node controller. It can be used in place of all prior required hardware components. This is recommended for all new builds.

### RX5808

RotorHazard typically used RX5808 modules. These modules are older, more expensive, and have lower performance. One RX5808 can monitor one channel, and a separate node controller is required for communication. It is recommended to use these only if you already have them available.

<br />

## USB or Network Node (ESP32-C5 or RX5808)

Receivers may be connected to a server via USB or over a wired network. Simply [install the server software](../doc/Software%20Setup.md), then connect the module.

- Very low cost
- No soldering required
- Bring your own server—for example, installed directly onto a laptop, mini PC, or Raspberry Pi
- Can be added to any server build using other modules

[ESP32-C5 Nodes](../doc/ESP32-C5%20Nodes.md)<br />
[RX5808 USB Nodes](../doc/USB%20Nodes.md)

<br />

## Full-featured S32_BPill (RX5808)

The STM32 "Blue Pill" build style was the gold standard for many years and still has the best support for optional features. Recommended for event managers with the available time and resources to acquire parts and complete the build.

- Supports up to 8 receivers (or more via USB)
- Supports all optional hardware features: current sensing, voltage sensing, RTC, buzzer, Status LED
- Ease-of-use features: power switch, shutdown button

### Full-size
[RotorHazard S32_BPill PCB](S32_BPill_PCB/)<br />
[RotorHazard S32_BPill Case](S32_BPill_case/)

### Compact (supports up to 6 receivers)
[RotorHazard 6 Node STM32](6_Node_BPill_PCB/)<br />
[RotorHazard 6 Node Case](6_node_BPill_case/)

<br />

## NuclearHazard Core (RX5808)

Designed for PCB manufacturers to be able to populate components instead of placing them manually. Available for purchase from the board designer.

- Supports up to 8 receivers (or more via USB)
- Supports buzzer
- Lowest cost self-contained build
- Smallest size
- Simplest assembly

[NuclearHazard Core (Prepopulated S32)](NuclearHazardCore/)

### NuclearHazard Atom (RX5808)

A compact, 2-node version of the NuclearHazard

[NuclearHazard Atom (2-node Prepopulated S32)](NuclearHazardAtom/)

<br />

## Arduino PCB (RX5808)

This style uses individual Arduinos as node controllers, with improved features and ease of use over the historic Delta 5.

- Supports up to 4 on-board receivers, or 8 receivers when paired with second PCB
- Highest cost for required components

[RotorHazard/Arduino PCB](PCB/)<br />
[3D Printed Enclosure for Arduino-based PCBs](enclosure/)

<br />

## Delta 5 (RX5808)

Existing Delta 5 builds may be used but are not recommended for new builds.

- Supports up to 4 on-board receivers, or 8 receivers when paired with second PCB
- Highest cost for required components
- Arduinos must be manually addressed with code modification
- Arduinos must be removed to update

Replace the Delta5 server software using the current RotorHazard server [setup instructions](doc/Software%20Setup.md), ensuring that you complete a [re-flash of the Arduinos](doc/Software%20Setup.md#rotorhazard-node-code).


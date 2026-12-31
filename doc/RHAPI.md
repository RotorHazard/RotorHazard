# RHAPI

- [Introduction](#introduction)
- [Standard Events](#standard-events)
- [User Interface Helpers](#user-interface-helpers)
- [Data Fields](#data-fields)
- [Database Access](#database-access)
- [Data input/output](#data-inputoutput)
- [Heat Generation](#heat-generation)
- [Class Ranking](#class-ranking)
- [Race Points](#race-points)
- [LED](#led)
- [Video Receivers](#video-receivers)
- [Active Race](#active-race)
- [Event Results](#event-results)
- [Language and Translation](#language-and-translation)
- [Hardware Interface](#hardware-interface)
- [Sensors Interface](#sensors-interface)


## Introduction

Most plugin interfaces provide access to `RHAPI`, an object providing a wide range of properties and methods across RotorHazard's internal systems. Using RHAPI, one can manipulate nearly every facet of a race event and RotorHazard's behavior.

### API Version

The API version can be read from the `API_VERSION_MAJOR` and `API_VERSION_MINOR` properties.

### Language translation shortcut

The language translation function can be accessed directly via `RHAPI.__()` in addition to its location within `RHAPI.language`.



## Standard Events

Significant timer actions trigger *events*. Plugin authors may bind *handler* functions to events which are run when the event occurs. Many timer subsystems trigger an initialize event so plugins can register behaviors within them. Plugin authors may also bind to and trigger custom events either for their own purposes or to share data between plugins.

A list of timer-provided events is contained within the `Evt` class in `/src/server/eventmanager.py`, which can be accessed with `from eventmanager import Evt`. 

For example, a plugin might register events to be run at startup like this:
```
from eventmanager import Evt

def initialize(rhapi):
    rhapi.events.on(Evt.STARTUP, my_startup_function)
```

### Standard Event Details and Usage

When an *event* is *triggered*, all registered *handlers* are run. *Events* may pass arguments containing useful data such as the node number, pilot callsign, or race object. All events return `args(dict)`, but the available keys will vary.

Register a *handler* using the `.on()` function, usually within your `initialize()` function.

Handlers are given a `name` during registration. One handler with each `name` can be registered per *event*; registering with the same `name` and `event` multiple times will cause handlers to be overridden. Providing a `name` is not needed in most circumstances, as one will be automatically generated if not provided. If multiple *handlers* need to be bound to the same `event` in one plugin, separate `name`s are required.

*Events* are registered with a *priority* that determines the order handlers are run, lower numbers first. Priorities < 100 are executed synchronously, blocking other code from executing until they finish. Priorities >= 100 are executed asynchronously, allowing the timer to continue running other code. Handlers should generally be run asynchronously, except initial registrations. **Python's `gevents` are not true threads, so code running asynchronously must call `gevent.idle` or `gevent.sleep` at frequent intervals to allow other parts of the server to execute.**

If run asynchronously (priority >= 100), a *handler* will cancel other *handlers* that have the same `name`. For example, only one LED effect can be visible at a time. Handler cancellation can also be prevented by setting a handler's `unique` property to `True`.


#### .on(event, handler_fn, default_args=None, priority=None, unique=False, name=None)
Registers a *handler* to an *event*. This causes the code in the *handler* to be run each time the *event* is *triggered* by any means (timer, plugin, or otherwise). No return.

- `event` (Evt|string): triggering *event* for this *handler*
- `handler_fn` (function): function to run when this event triggers
- `default_args` _optional_ (dict): provides default arguments for the handler; these arguments will be overridden if the `Event` provides arguments with the same keys.
- `priority` _optional_ (int): event priority, as detailed above; if not set, default priority is 75 (synchronous) for initial registrations and 200 (asynchronous) for all others
- `unique` _optional_ (boolean): if set to `True`, this *handler*'s thread will not be cancelled by other *handlers* with the same `name`
- `name` _optional_ (string): sets this handler's `name`; if left unset, the `name` is automatically generated from the module name of the plugin.

#### .off(event, name)

Removes a *handler* from an *event*. Removes only the specific `name` and `event` combination, so if *handlers* with the same `name` are registered to multiple `events`, others will not be removed. No return.

- `event` (string|Evt): the triggering *event* for this *handler*.
- `name` (string): the registered `name` of the handler to remove.

#### .trigger(event, evtArgs=None)

Triggers an *event*, causing all registered *handlers* to run

- `event` (string|Evt): the *event* to trigger
- `evtArgs` (dict): arguments to pass to the handler, overwriting matched keys in that handler's `default_args`


### Race Sequence Event Payloads

The events below are part of the race lifecycle and pass structured arguments to their handlers. All payloads are `dict`; only the keys documented here are guaranteed to be present.

#### Evt.RACE_STAGE

Fired when staging begins. The race has not started yet; the start time is in the future.

- `heat_id` (int): ID of the current heat
- `staging_tones` (int): Number of staging tones that will be fired before race start
- `pi_staging_at_s` (float): Monotonic timestamp when staging began
- `pi_starts_at_s` (float): Monotonic timestamp when the race will start
- `server_staging_epoch_ms` (int): Epoch milliseconds of staging start
- `server_start_epoch_ms` (int): Epoch milliseconds of race start
- `hide_stage_timer` (bool): Whether the countdown timer should be hidden (random delay active)
- `unlimited_time` (bool): Whether the race runs with no time limit
- `race_time_sec` (int): Race duration in seconds (0 if unlimited)
- `color` (str): RGB hex color associated with this event

#### Evt.RACE_STAGE_TONE

Emitted once for each staging tone in the countdown. Each event is sent before its tone by `GENERAL > SYNC_LEADTIME_SECS`; plugins can use `scheduled_at_monotonic` to produce server-side staging sounds or trigger hardware effects in sync with each staging beep.

- `tone_index` (int): Zero-based index of this tone (0 = first tone, fired at staging start)
- `tones_remaining` (int): Number of tones still to follow after this one (0 on the last tone)
- `scheduled_at_monotonic` (float): Monotonic timestamp of when this tone is due to play; use this to schedule time-sensitive audio output

#### Evt.RACE_START

Fired at the exact moment the race begins.

- `heat_id` (int): ID of the current heat
- `color` (str): RGB hex color associated with this event

#### Evt.RACE_CLOCK_CALLOUT

Emitted at race clock callout milestones in count-down race formats. Each event is sent before the milestone by `GENERAL > SYNC_LEADTIME_SECS`, while `scheduled_at_monotonic` identifies the exact time the milestone occurs. Plugins can use that timestamp to schedule race clock audio, hardware effects, or other time-sensitive integrations in sync with the race clock.

- `seconds_remaining` (int): Number of seconds remaining when this callout is due
- `scheduled_at_monotonic` (float): Monotonic timestamp of when this callout is due; use this to schedule time-sensitive audio output

#### Evt.RACE_FINISH

Fired when the race timer expires (count-down formats only). The race is still in progress until `Evt.RACE_STOP`.

- `heat_id` (int): ID of the current heat

#### Evt.RACE_STOP

Fired when the race is fully stopped and lap recording ends.

#### Evt.RACE_WIN

Fired when a win condition is met.

- `win_condition` (int): Win condition identifier
- `color` (str): RGB hex color associated with this event



## User Interface Helpers

Interact with RotorHazard's frontend user interface.
These methods are accessed via `RHAPI.ui` 

### UI Panels

Add custom UI panels to RotorHazard's frontend pages. Panels may contain Options and Quickbuttons.

Panels are represented with the `UIPanel` class, which has the following properties:

- `name` (string): Internal identifier for this panel
- `label` (string): Text used as visible panel header
- `page` (string): Page to add panel to
- `order` (int|None): Position on the page among its own panels; `None` for after them
- `open` (boolean): Whether panel is open or closed


#### ui.panels
_Read only_
The list of registered panels. Returns `List[UIPanel]`.

#### ui.register_panel(name, label, page, order=None, open=False)

Register a UI panel and assign it to a page. Returns all panels as `list[UIPanel]`.

- `name` (string): Internal identifier for this panel
- `label` (string): Text used as visible panel header
- `page` (string): Page to add panel to; one of "format", "marshal", "results", "run", "settings", "streams"
- `order` _optional_ (int): Position on the page among its own panels, which have the base orders listed below; the panel is shown before the first page panel with a higher `order`, so `150` puts it between the panels at `100` and `200`. A panel with the same `order` as a page panel goes after it, and plugin panels with the same `order` appear in the order they were registered. With `None`, the panel goes after all of the page's panels (default: `None`). `0` is the same as `None`, as it was the default before `order` was supported; to put a panel first, use a value from 1 to 99
- `open` _optional_ (boolean): Whether panel is open or closed (default: `False`)

Base orders of each page's own panels (a panel that is not shown, such as LED Control without LEDs, keeps its place in the order):

| Page | Panels |
|---|---|
| `format` | 100 Event, 200 Pilots, 300 Classes and Heats, 400 Generators, 500 Race Formats, 600 Data Management |
| `marshal` | 100 Marshal |
| `results` | 100 event name and description, 200 results |
| `run` | 100 timer, race controls, leaderboard and seat laps, 200 Race Management, 300 Send Message, 400 Audio Control, 500 Display Settings, 600 LED Control, 700 Callouts, 800 Status |
| `settings` | 100 Frequency Setup, 200 Sensor Tuning, 300 Audio Control, 400 Event Actions, 500 LED Events, 600 LED Control, 700 VRx Control, 800 Plugins, 900 System, 1000 Secondary Timers, 1100 Environment Sensors, 1200 Backup/Restore Settings |
| `streams` | 100 stream list |

### Quickbuttons

Provides a simple interface to add a UI button and bind it to a function. Quickbuttons appear on assigned UI panels.

Quickbuttons are represented with the `QuickButton` class, which has the following properties:
- `panel` (string): `name` of panel where button will appear
- `name` (string): Internal identifier for this quickbutton
- `label` (string): Text used for visible button label
- `function` (callable): Function to run when button is pressed
- `args` (any): Argument passed to `function` when called

Pass a dict to `args` and parse it in your `function` if multiple arguments are needed.

#### ui.register_quickbutton(panel, name, label, function, args=None, requires_auth=False, client_context=False)
Register a Quickbutton and assign it to a UI panel. Returns all buttons as `list[QuickButton]`.

- `panel` (string): `name` of panel previously registered with `ui.register_panel`
- `name` (string): Internal identifier for this quickbutton
- `label` (string): Text used for visible button label
- `function` (callable): Function to run when button is pressed
- `args` (any): Argument passed to `function` when called
- `requires_auth` _optional_ (boolean): if True, `function` runs only for clients that have passed the server's admin authentication (as for `ui.socket_listen`); others are shown "Action requires authentication." Without it, any client that can see the button can press it, including on pages that need no login, such as Results.
- `client_context` _optional_ (boolean): if True, `function` is also passed the pressing client's `ClientContext` as the `client` keyword argument: `function(args, client=...)`

### Client Context

Callbacks registered with `client_context=True` (quickbuttons, function bindings and `ui.socket_listen` handlers) are passed a `ClientContext` describing the client they were invoked for, as the `client` keyword argument. It has these properties:
- `sid` (string): the client's SocketIO session ID; reply to only this client with `ui.socket_send_to`
- `address` (string): the client's remote address, as the server sees it (that of a proxy, if one is in between)
- `local` (boolean): whether the client is connected from the server's own computer (a loopback address)
- `admin` (boolean): whether the client is logged in with the admin credentials (also `True` when the server has no admin credentials set)

`client` is `None` if the callback is invoked other than for a client's event.

### Markdown

Provides a simple interface to add a UI Markdown block to a panel.

Markdown blocks are represented with the `Markdown` class, which has the following properties:

- `panel` (string): `name` of panel where markdown will appear
- `name` (string): Internal identifier for this markdown block
- `desc` (string): Markdown-formatted text to display

#### ui.register_markdown(panel, name, desc)

Register a Markdown block and assign it to a UI panel.

- `panel` (string): `name` of panel previously registered with `ui.register_panel`
- `name` (string): Internal identifier for this markdown block
- `desc` (string): Markdown-formatted text to display

Markdown is for display only. Don't use it to put code on a page: a `<script>` element in it may run today, but that is not supported and may stop working. Use `ui.register_script` instead.

### Pages

Add custom pages to RotorHazard's frontend with [Flask Blueprints](https://flask.palletsprojects.com/blueprints/). 

#### ui.blueprint_add(blueprint)
Adds a Flask Blueprint which can be used to provide access to custom pages/URLs.

- `blueprint` (blueprint): Flask Blueprint object

#### ui.register_script(page, url)
Load a script on a page, such as a JavaScript file served by the plugin's blueprint. It is added at the end of the page's `<head>`, after the page's own scripts, so it can use jQuery and the page's code; wrap code that needs the page's elements or `socket` in `$(document).ready(...)`. Scripts load in the order registered; registering the same page and URL again has no effect. No return value.

- `page` (string): first part of the page's URL path, such as "run", "format", "settings", "marshal", "results" or "streams" ("home" for the home page); also matches a blueprint's own pages by their first path part; `'*'` for every page
- `url` (string): URL of the script

#### ui.register_stylesheet(page, url)
Load a stylesheet on a page. It is added at the end of the page's `<head>`, after the page's own styles, so its rules can override them. Otherwise as `ui.register_script`. No return value.

- `page` (string): page to add the stylesheet to, as for `ui.register_script`
- `url` (string): URL of the stylesheet

### UI Messages

Send messages to RotorHazard's frontend.

#### ui.message_speak(message)
Send a message which is parsed by the text-to-speech synthesizer.

- `message` (string): Text of message to be spoken

#### ui.message_notify(message)
Send a message which appears in the message center and notification bar.

- `message` (string): Text of message to display

#### ui.message_alert(message)
Send a message which appears as a pop-up alert.

- `message` (string): Text of message to display

### Config

#### ui.register_config_section(section, items=None)
Allows a config section to be fetched by a page with a `load_data` request of type `config`. Sections are not readable this way unless registered, so a plugin that keeps its own section in the server config should register it here if its pages need to read it. The server's `SECRETS` section can never be registered.
- `section` (string): Name of the config section
- `items` _optional_ (list): Keys within the section that may be fetched; if omitted, the whole section may be fetched

### Sockets

#### ui.socket_listen(message, handler, requires_auth=False)
Calls function when a socket event is received.
- `message` (string): Socket event name
- `handler` (callable): Function to call
- `requires_auth` (boolean): if True, `handler` is only invoked for clients that have passed the server's admin authentication (the same check used by the server's own destructive/config-mutating socket handlers)
- `client_context` _optional_ (boolean): if True, `handler` is also passed the sending client's `ClientContext` as the `client` keyword argument

`handler` is passed socket data as an argument.

#### ui.socket_send_to(sid, message, data)
Send a socket message to one client, such as the one a callback was invoked for (`client.sid`).
- `sid` (string): SocketIO session ID of the client
- `message` (string): Socket event name
- `data` (any): Data to send

### Data Broadcast

Update data displayed on frontend. Use after modifying data structures with other API methods.

#### ui.broadcast_ui(page, replace_panels=True):
Broadcast UI panel setup to all connected clients.

- `page` (string): Page to update
- `replace_panels` (boolean): if True, replaces all panels on page

#### ui.update_field(panel, name, value)
Change one field's value on a panel and send only that value to connected clients, instead of rebuilding the panel with `broadcast_ui`; suitable for values that change several times a second. For an option, the value is stored as a user's change would be (in the event, or in `persistent_section`), and `Evt.OPTION_SET` or `Evt.CONFIG_SET` is triggered. A `UIFieldType.STATUS` field's value is kept in memory only. For a function binding, the value is only shown; its getter still supplies the value when the panel is built. A field a user is typing in keeps what they typed. Returns `True`, or `False` if no field of that name is on the panel.
- `panel` (string): `name` of the panel the field is on
- `name` (string): `name` of the field
- `value` (any): new value

#### ui.update_field_options(panel, name, options)
Replace the options of a `UIFieldType.SELECT` field on a panel and send them to connected clients. A selection that is still among the options is kept; otherwise the first option is shown. The stored value is not changed; use `ui.update_field` for that. Returns `True`, or `False` if no select field of that name is on the panel.
- `panel` (string): `name` of the panel the field is on
- `name` (string): `name` of the field
- `options` (list\[UIFieldSelectOption\]): new options

#### ui.update_markdown(panel, name, desc)
Replace the text of a markdown block on a panel (or add it, as `ui.register_markdown` does) and send only that block to connected clients. Returns `True`.
- `panel` (string): `name` of the panel the block is on
- `name` (string): `name` of the markdown block
- `desc` (string): Markdown-formatted text to display

#### ui.broadcast_frequencies():
Broadcast seat frequencies to all connected clients.

#### ui.broadcast_pilots():
Broadcast pilot data to all connected clients.

#### ui.broadcast_heats():
Broadcast heat data to all connected clients.

#### ui.broadcast_raceclasses():
Broadcast race class data to all connected clients.

#### ui.broadcast_raceformats():
Broadcast race format data to all connected clients.

#### ui.broadcast_current_heat():
Broadcast current heat selection to all connected clients.

#### ui.broadcast_frequencyset():
Broadcast frequency set data to all connected clients.

#### ui.broadcast_race_status():
Broadcast race setup and status to all connected clients.



## Data Fields

Create and access new data structures.
These methods are accessed via `RHAPI.fields` 


### Options
Options are simple storage variables which persist to the database and can be presented to users through frontend UI. Each option takes a single value.

#### fields.options
_Read only_
Provide a list of options registered by plugins. Does not include built-in options or fields registered as persistent configuration.

#### fields.register_option(field, panel=None, order=0)
Register an option and optionally assign it to be displayed on a UI panel. By default, options registered this way are event-scoped. If `persistent_section` is true in the UIField, the option will be server-scoped. 

- `field` (UIField): See [UI Fields](Plugins.md#ui-fields)
- `panel` _optional_ (string): `name` of panel previously registered with `ui.register_panel`
- `order` _optional_ (int): Not yet implemented

#### fields.register_function_binding(field, getter_fn, setter_fn, args=None, panel=None, order=0)
Register a field bound to user-defined functions instead of directly to an option value and optionally assign it to be displayed on a UI panel.

- `field` (UIField): Defines the frontend representation; see [UI Fields](Plugins.md#ui-fields)
- `getter_fn` (callable): function called when the value is populated to the UI
- `setter_fn` (callable): function called when the UI passes a value to be set
- `args` _optional_ (dict): arguments to be passed to the setter function when called
- `panel` _optional_ (string): `name` of panel previously registered with `ui.register_panel`
- `order` _optional_ (int): Not yet implemented
- `client_context` _optional_ (boolean): if True, `setter_fn` is also passed the changing client's `ClientContext` as the `client` keyword argument: `setter_fn(value, args, client=...)`


### Pilot Attributes

Pilot Attributes are simple storage variables which persist to the database and can be presented to users through frontend UI. Pilot Attribute values are unique to/stored individually for each pilot.

Pilot Attributes are represented with the `PilotAttribute` class, which has the following properties:
- `id` (int): ID of pilot to which this attribute is assigned
- `name` (string): Name of attribute
- `value` (string): Value of attribute

Alter pilot attributes with `db.pilot_alter`.

#### fields.pilot_attributes
_Read only_
Provides a list of registered `PilotAttribute`s.

#### fields.register_pilot_attribute(field)
Register an attribute to be displayed in the UI or otherwise made accessible to plugins.

- `field` (UIField): See [UI Fields](Plugins.md#ui-fields)


### Heat Attributes

Heat Attributes are simple storage variables which persist to the database. Heat Attribute values are unique to/stored individually for each heat.

Heat Attributes are represented with the `HeatAttribute` class, which has the following properties:
- `id` (int): ID of heat to which this attribute is assigned
- `name` (string): Name of attribute
- `value` (string): Value of attribute

Alter heat attributes with `db.heat_alter`.

#### fields.heat_attributes
_Read only_
Provides a list of registered `HeatAttribute`s.

#### fields.register_heat_attribute(field)
Register an attribute to be made accessible to plugins.

- `field` (UIField): See [UI Fields](Plugins.md#ui-fields)


### Race Class Attributes

Race Class Attributes are simple storage variables which persist to the database. Race Class Attribute values are unique to/stored individually for each race class.

Heat Attributes are represented with the `RaceClassAttribute` class, which has the following properties:
- `id` (int): ID of race class to which this attribute is assigned
- `name` (string): Name of attribute
- `value` (string): Value of attribute

Alter race class attributes with `db.raceclass_alter`.

#### fields.raceclass_attributes
_Read only_
Provides a list of registered `RaceClassAttribute`s.

#### fields.register_raceclass_attribute(field)
Register an attribute to be made accessible to plugins.

- `field` (UIField): See [UI Fields](Plugins.md#ui-fields)


### Race Attributes

Race Attributes are simple storage variables which persist to the database. Race Attribute values are unique to/stored individually for each race.

Race Attributes are represented with the `SavedRaceMetaAttribute` class, which has the following properties:
- `id` (int): ID of race to which this attribute is assigned
- `name` (string): Name of attribute
- `value` (string): Value of attribute

Alter race attributes with `db.race_alter`.

#### fields.race_attributes
_Read only_
Provides a list of registered `SavedRaceMetaAttribute`s.

#### fields.register_race_attribute(field)
Register an attribute to be made accessible to plugins.

- `field` (UIField): See [UI Fields](Plugins.md#ui-fields)


### Race Format Attributes

Race Format Attributes are simple storage variables which persist to the database. Race Format Attribute values are unique to/stored individually for each race format.

Race Format Attributes are represented with the `RaceFormatAttribute` class, which has the following properties:
- `id` (int): ID of race format to which this attribute is assigned
- `name` (string): Name of attribute
- `value` (string): Value of attribute

Alter race attributes with `db.raceformat_alter`.

#### fields.raceformat_attributes
_Read only_
Provides a list of registered `SavedRaceMetaAttribute`s.

#### fields.register_raceformat_attribute(field)
Register an attribute to be made accessible to plugins.

- `field` (UIField): See [UI Fields](Plugins.md#ui-fields)


## Database Access

Read and modify database values.
These methods are accessed via `RHAPI.db` 

### Global
Properties and methods spanning the entire stored event.

#### db.event_results
_Read only_
Returns cumulative totals for all saved races as `dict`.

#### db.reset_all()
Resets database to default state.

### Pilots
A pilot is an individual participant. In order to participate in races, pilots can be assigned to multiple heats.

Pilots are represented with the `Pilot` class, which has the following properties:
- `id` (int): Internal identifier 
- `callsign` (string): Callsign
- `team` (string): Team designation
- `phonetic` (string): Phonetically-spelled callsign, used for text-to-speech
- `name` (string): Real name
- `color` (string): Hex-encoded color
- `used_frequencies` (string): Serialized list of frequencies this pilot has been assigned when starting a race, ordered by recency
- `active` (boolean): Not yet implemented

The sentinel value `RHUtils.PILOT_ID_NONE` should be used when no pilot is defined.


#### db.pilots
_Read only_
All pilot records. Returns `list[Pilot]`.

#### db.pilot_by_id(pilot_id)
A single pilot record. Does not include custom attributes. Returns `Pilot`.
- `pilot_id` (int): ID of pilot record to retrieve

#### db.pilot_attributes(pilot_or_id)
All custom attributes assigned to pilot. Returns `list[PilotAttribute]`.
- `pilot_or_id` (pilot|int): Either the pilot object or the ID of pilot

#### db.pilot_attribute_value(pilot_or_id, name, default_value=None)
The value of a single custom attribute assigned to pilot. Returns `string` regardless of registered field type, or default value.
- `pilot_or_id` (pilot|int): Either the pilot object or the ID of pilot
- `name` (string): attribute to retrieve
- `default_value` _(optional)_: value to return if attribute is not registered (uses registered default if available)

#### db.pilot_ids_by_attribute(name, value)
ID of pilots with attribute matching the specified attribute/value combination. Returns `list[int]`.
- `name` (string): attribute to match
- `value` (string): value to match

#### db.pilot_add(name=None, callsign=None, phonetic=None, team=None, color=None)
Add a new pilot to the database. Returns the new `Pilot`.
- `name` _(optional)_ (string): Name for new pilot
- `callsign` _(optional)_ (string): Callsign for new pilot
- `phonetic` _(optional)_ (string): Phonetic spelling for new pilot callsign
- `team` _(optional)_ (string): Team for new pilot
- `color` _(optional)_ (string): Color for new pilot

#### db.pilot_alter(pilot_id, name=None, callsign=None, phonetic=None, team=None, 
Alter pilot data. Returns the altered `Pilot`
- `pilot_id` (int): ID of pilot to alter
- `name` _(optional)_ (string): New name for pilot
- `callsign` _(optional)_ (string): New callsign for pilot
- `phonetic` _(optional)_ (string): New phonetic spelling of callsign for pilot
- `team` _(optional)_ (string): New team for pilot
- `color` _(optional)_ (string): New color for pilot
- `attributes` _(optional)_ (dict): Attributes to alter, attribute values assigned to respective keys

#### db.pilot_delete(pilot_or_id)
Delete pilot record. Fails if pilot is associated with saved race. Returns `boolean` success status.
- `pilot_or_id` (int): ID of pilot to delete 

#### db.pilots_reset()
Delete all pilot records. No return value.


### Heats
Heats are collections of pilots upon which races are run. A heat may first be represented by a heat plan which defines methods for assigning pilots. The plan must be seeded into pilot assignments in order for a race to be run.

Heats are represented with the `Heat` class, which has the following properties:
- `id` (int): Internal identifier
- `name` (string): User-facing name
- `class_id` (int): ID of associated race class
- `results` (dict|None): Internal use only; see below
- `_cache_status`: Internal use only
- `order` (int): Not yet implemented
- `status` (HeatStatus): Current status of heat as `PLANNED` or `CONFIRMED`
- `auto_frequency` (boolean): True to assign pilot seats automatically, False for direct assignment
- `active` (boolean): Not yet implemented

The sentinel value `RHUtils.HEAT_ID_NONE` should be used when no heat is defined.

NOTE: Results should be accessed with the `db.heat_results` method and not by reading the `results` property directly. The `results` property is unreliable because results calculation is delayed to improve system performance. `db.heat_results` ensures the calculation is current, will return quickly from cache if possible, or will build it if necessary.

#### db.heats
_Read only_
All heat records. Returns `list[Heat]`

#### db.heat_by_id(heat_id)
A single heat record. Returns `Heat`.
- `heat_id` (int): ID of heat record to retrieve

#### db.heats_by_class(raceclass_id)
All heat records associated with a specific class. Returns `list[Heat]`
- `raceclass_id` (int): ID of raceclass used to retrieve heats

#### db.heat_results(heat_or_id)
The calculated summary result set for all races associated with this heat. Returns `dict`.
- `heat_or_id` (int|Heat): Either the heat object or the ID of heat

#### db.heat_max_round(heat_id)
The highest-numbered race round recorded for selected heat. Returns `int`.
- `heat_id` (int): ID of heat

#### db.heat_attributes(heat_or_id)
All custom attributes assigned to heat. Returns `list[HeatAttribute]`.
- `heat_or_id` (heat|int): Either the heat object or the ID of heat

#### db.heat_attribute_value(heat_or_id, name, default_value=None)
The value of a single custom attribute assigned to heat. Returns `string` regardless of registered field type, or default value.
- `heat_or_id` (heat|int): Either the heat object or the ID of heat
- `name` (string): attribute to retrieve
- `default_value` _(optional)_: value to return if attribute is not registered (uses registered default if available)

#### db.heat_ids_by_attribute(name, value)
ID of heats with attribute matching the specified attribute/value combination. Returns `list[int]`.
- `name` (string): attribute to match
- `value` (string): value to match

#### db.heat_add(name=None, raceclass=None, auto_frequency=None)
Add a new heat to the database. Returns the new `Heat`.
- `name` _(optional)_ (string): Name for new heat
- `raceclass` _(optional)_ (int): Raceclass ID for new heat
- `auto_frequency` _(optional)_ (boolean): Whether to enable auto-frequency

#### db.heat_duplicate(source_heat_or_id, dest_class=None)
Duplicate a heat record. Returns the new `Heat`.
- `source_heat_or_id` (int|heat): Either the heat object or the ID of heat to copy from
- `dest_class` _(optional)_ (int): Raceclass ID to copy heat into

#### db.heat_alter(heat_id, name=None, raceclass=None, auto_frequency=None, status=None, attributes=None)
Alter heat data. Returns tuple of this `Heat` and affected races as `list[SavedRace]`.
- `heat_id` (int): ID of heat to alter
- `name` _(optional)_ (string): New name for heat
- `raceclass` _(optional)_ (int): New raceclass ID for heat
- `auto_frequency` _(optional)_ (boolean): New auto-frequency setting for heat
- `status` _(optional)_ (HeatStatus): New status for heat
- `attributes` _(optional)_ (dict): Attributes to alter, attribute values assigned to respective keys

#### db.heat_delete(heat_or_id)
Delete heat. Fails if heat has saved races associated or if there is only one heat left in the database. Returns `boolean` success status.
- `heat_or_id` (int|heat): ID of heat to delete

#### db.heats_reset()
Delete all heat records. No return value.


### Heat &rarr; Slots
Slots are data structures containing a pilot assignment or assignment method. Heats contain one or more Slots corresponding to pilots who may participate in the Heat. When a heat is calculated, the `method` is used to reserve a slot for a given pilot. Afterward, `pilot` contains the ID for which the space is reserved. A Slot assignment is only a reservation, it does not mean the pilot has raced regardless of heat `status`.

Slots are represented with the `HeatNode` class, which has the following properties:
- `id` (int): Internal identifier
- `heat_id` (int): ID of heat to which this slot is assigned
- `node_index` (int): slot number
- `pilot_id` (int|None): ID of pilot assigned to this slot
- `color` (string): hexadecimal color assigned to this slot
- `method` (ProgramMethod): Method used to implement heat plan
- `seed_rank` (int): Rank value used when implementing heat plan
- `seed_id` (int): ID of heat or class used when implementing heat plan

`Database.ProgramMethod` defines the method used when a heat plan is converted to assignments:
- `ProgramMethod.NONE`: No assignment made
- `ProgramMethod.ASSIGN`: Use pilot already defined in `pilot_id`
- `ProgramMethod.HEAT_RESULT`: Assign using `seed_id` as a heat designation
- `ProgramMethod.CLASS_RESULT`: Assign using `seed_id` as a race class designation

Import `ProgramMethod` with:
`from Database import ProgramMethod`

#### db.slots
_Read only_
All slot records. Returns `list[HeatNode]`.

#### db.slots_by_heat(heat_id)
Slot records associated with a specific heat. Returns `list[HeatNode]`.
- `heat_id` (int): ID of heat used to retrieve slots

#### db.slot_alter(slot_id, method=None, pilot=None, seed_heat_id=None, seed_raceclass_id=None, seed_rank=None)
Alter slot data. Returns tuple of associated `Heat` and affected races as `list[SavedRace]`.
- `slot_id` (int): ID of slot to alter
- `method` _(optional)_ (ProgramMethod): New seeding method for slot
- `pilot` _(optional)_ (int): New ID of pilot assigned to slot
- `seed_heat_id` _(optional)_ (): New heat ID to use for seeding
- `seed_raceclass_id` _(optional)_ (int): New raceclass ID to use for seeding
- `seed_rank` _(optional)_ (int): New rank value to use for seeding

With `method` set to `ProgramMethod.NONE`, most other fields are ignored. Only use `seed_heat_id` with `ProgramMethod.HEAT_RESULT`, and `seed_raceclass_id` with `ProgramMethod.CLASS_RESULT`, otherwise the assignment is ignored.

#### db.slots_alter_fast(slot_list)
Make many alterations to slots in a single database transaction as quickly as possible. Use with caution. May accept invalid input. Does not trigger events, clear associated results, or update cached data. These operations must be done manually if required. No return value.
- `slot_list`: a `list` of `dicts` in the following format:
	- `slot_id` (int): ID of slot to alter
	- `method` _(optional)_ (ProgramMethod): New seeding method for slot
	- `pilot` _(optional)_ (int): New ID of pilot assigned to slot
	- `seed_heat_id` _(optional)_ (): New heat ID to use for seeding
	- `seed_raceclass_id` _(optional)_ (int): New raceclass ID to use for seeding
	- `seed_rank` _(optional)_ (int): New rank value to use for seeding



### Race Classes
Race classes are groups of related heats. Classes may be used by the race organizer in many different ways, such as splitting sport and pro pilots, practice/qualifying/mains, primary/consolation bracket, etc.

Race classes are represented with the `RaceClass` class, which has the following properties:
- `id` (int): Internal identifier
- `name` (string): User-facing name
- `description` (string): User-facing long description, accepts markdown
- `format_id` (int): ID for class-wide required race format definition
- `win_condition` (string): ranking algorithm
- `results` (dict|None): Internal use only; see below
- `_cache_status`: Internal use only
- `ranking` (dict|None): Calculated race class ranking
- `rank_settings` (string): JSON-serialized arguments for ranking algorithm
- `_rank_status`: Internal use only
- `rounds` (int): Number of expected/planned rounds each heat will be run
- `heat_advance_type` (HeatAdvanceType): Method used for automatic heat advance
- `round_type` (RoundType): Method used for determining round groupings
- `order` (int): Not yet implemented
- `active` (boolean): Not yet implemented

The sentinel value `RHUtils.CLASS_ID_NONE` should be used when no race class is defined.

NOTE: Results should be accessed with the `db.raceclass_results` method and not by reading the `results` property directly. The `results` property is unreliable because results calculation is delayed to improve system performance. `db.raceclass_results` ensures the calculation is current, will return quickly from cache if possible, or will build it if necessary.

`Database.HeatAdvanceType` defines how the UI will automatically advance heats after a race is finished.
- `HeatAdvanceType.NONE`: Do nothing
- `HeatAdvanceType.NEXT_HEAT`: Advance heat; if all `rounds` run advance race class
- `HeatAdvanceType.NEXT_ROUND`: Advance heat if `rounds` has been reached; advance race class after last heat in class

#### db.raceclasses
_Read only_
All race class records. Returns `list[RaceClass]`.

#### db.raceclass_by_id(raceclass_id)
A single race class record. Returns `RaceClass`.
- `raceclass_id` (int): ID of race class record to retrieve

#### db.raceclass_attributes(raceclass_or_id)
All custom attributes assigned to race class. Returns `list[RaceClassAttribute]`.
- `raceclass_or_id` (raceclass|int): Either the race class object or the ID of race class

#### db.raceclass_attribute_value(raceclass_or_id, name, default_value=None)
The value of a single custom attribute assigned to race class. Returns `string` regardless of registered field type, or default value.
- `raceclass_or_id` (raceclass|int): Either the race class object or the ID of race class
- `name` (string): attribute to retrieve
- `default_value` _(optional)_: value to return if attribute is not registered (uses registered default if available)

#### db.raceclass_ids_by_attribute(name, value)
ID of race classes with attribute matching the specified attribute/value combination. Returns `list[int]`.
- `name` (string): attribute to match
- `value` (string): value to match

#### db.raceclass_add(name=None, description=None, raceformat=None, win_condition=None, rounds=None, heat_advance_type=None, round_type=None)
Add a new race class to the database. Returns the new `RaceClass`.
- `name` _(optional)_ (string): Name for new race class
- `description` _(optional)_ (string): Description for new race class
- `raceformat` _(optional)_ (int): ID of format to assign
- `win_condition` _(optional)_ (string): Class ranking identifier to assign
- `rounds` _(optional)_ (int): Number of rounds to assign to race class
- `heat_advance_type` _(optional)_ (HeatAdvanceType): Advancement method to assign to race class
- `round_type` _(optional)_ (RoundType): Method used for determining round groupings
- 
#### db.raceclass_duplicate(source_class_or_id)
Duplicate a race class. Returns the new `RaceClass`.
- `source_class_or_id` (int|RaceClass): Either a race class object or the ID of a race class

#### db.raceclass_alter(raceclass_id, name=None, description=None, raceformat=None, win_condition=None, rounds=None, heat_advance_type=None, round_type=None, rank_settings=None, attributes=None)
Alter race class data. Returns tuple of this `RaceClass` and affected races as `list[SavedRace]`.
- `raceclass_id` (int): ID of race class to alter
- `name` _(optional)_ (string): Name for new race class
- `description` _(optional)_ (string): Description for new race class
- `raceformat` _(optional)_ (int): ID of format to assign
- `win_condition` _(optional)_ (string): Class ranking identifier to assign
- `rounds` _(optional)_ (int): Number of rounds to assign to race class
- `heat_advance_type` _(optional)_ (HeatAdvanceType): Advancement method to assign to race class
- `round_type` _(optional)_ (RoundType): Method used for determining round groupings- 
- `rank_settings` _(optional)_ (dict): arguments to pass to class ranking
- `attributes` _(optional)_ (dict): Attributes to alter, attribute values assigned to respective keys

#### db.raceclass_results(raceclass_or_id)
The calculated summary result set for all races associated with this race class. Returns `dict`.
- `raceclass_or_id` (int|RaceClass): Either the race class object or the ID of race class

#### db.raceclass_ranking(raceclass_or_id)
The calculated ranking associated with this race class. Returns `dict`.
- `raceclass_or_id` (int|RaceClass): Either the race class object or the ID of race class

#### db.raceclass_delete(raceclass_or_id)
Delete race class. Fails if race class has saved races associated. Returns `boolean` success status.
- `raceclass_or_id` (int|RaceClass): Either the race class object or the ID of race class

#### db.raceclasses_reset()
Delete all race classes. No return value.


### Race Formats
Race formats are profiles of properties used to define parameters of individual races. Every race has an assigned format. A race format may be assigned to a race class, which forces RotorHazard to switch to that format when running races within the class.

Race formats are represented with the `RaceFormat` class, which has the following properties:
- `id` (int): Internal identifier
- `name` (string): User-facing name
- `unlimited_time` (int): True(1) if race clock counts up, False(0) if race clock counts down
- `race_time_sec` (int): Race clock duration in seconds, unused if `unlimited_time` is True(1)
- `lap_grace_sec` (int): Grace period duration in seconds, -1 for unlimited, unused if `unlimited_time` is True(1)
- `staging_fixed_tones` (int): Number of staging tones always played regardless of random delay
- `start_delay_min_ms` (int): Minimum period for random phase of staging delay in milliseconds
- `start_delay_max_ms` (int): Maximum duration of random phase of staging delay in milliseconds
- `staging_delay_tones` (int): Whether to play staging tones each second during random delay phase
- `number_laps_win` (int): Number of laps used to declare race winner, if > 0
- `win_condition` (int): Condition used to determine race winner and race ranking
- `team_racing_mode` (int): Racing mode, 0 for individual, 1 for team, 2 for co-op
- `start_behavior` (int): Handling of first crossing
- `points_method` (String): JSON-serialized arguments for points algorithm

The sentinel value `RHUtils.FORMAT_ID_NONE` should be used when no race format is defined.

The following values are valid for `staging_delay_tones`.
- 0: None
- 2: Each Second

The following values are valid for `win_condition`.
- 0: None
- 1: Most Laps in Fastest Time
- 2: First to X Laps
- 3: Fastest Lap
- 4: Fastest Consecutive Laps
- 5: Most Laps Only
- 6: Most Laps Only with Overtime

The following values are valid for `start_behavior`.
- 0: Hole Shot
- 1: First Lap
- 2: Staggered Start

**Notice:** The race format specification is expected to be modified in future versions. Please consider this while developing plugins.
- The type for `staging_delay_tones` may change to boolean.
- The type for `unlimited_time` may change to boolean.
- The type for `win_condition` may change to a member of a dedicated class or become string-based for extensibility.
- The type for `start_behavior` may change to a member of a dedicated class.

#### db.raceformats
_Read only_
All race formats. Returns `list[RaceFormat]`

#### db.raceformat_by_id(format_id)
A single race format record. Returns `RaceFormat`.
- `format_id` (int): ID of race format record to retrieve

#### db.raceformat_attributes(raceformat_or_id)
All custom attributes assigned to race format. Returns `list[RaceFormatAttribute]`.
- `raceformat_or_id` (raceformat|int): Either the race format object or the ID of race format

#### db.raceformat_attribute_value(raceformat_or_id, name, default_value=None)
The value of a single custom attribute assigned to race format. Returns `string` regardless of registered field type, or default value.
- `raceformat_or_id` (raceformat|int): Either the race format object or the ID of race format
- `name` (string): attribute to retrieve
- `default_value` _(optional)_: value to return if attribute is not registered (uses registered default if available)

#### db.raceformat_ids_by_attribute(name, value)
ID of race formats with attribute matching the specified attribute/value combination. Returns `list[int]`.
- `name` (string): attribute to match
- `value` (string): value to match

#### db.raceformat_add(name=None, unlimited_time=None, race_time_sec=None, lap_grace_sec=None, staging_fixed_tones=None, staging_delay_tones=None, start_delay_min_ms=None, start_delay_max_ms=None, start_behavior=None, win_condition=None, number_laps_win=None, team_racing_mode=None, points_method=None)
Add a new race format to the database. Returns the new `RaceFormat`.
- `name` _(optional)_ (string): Name for new race format
- `unlimited_time` _(optional)_ (int): Unlimited Time setting for new race format
- `race_time_sec` _(optional)_ (int): Race duration for new race format
- `lap_grace_sec` _(optional)_ (int): Grace period for new race format
- `staging_fixed_tones` _(optional)_ (int): Fixed tones for new race format
- `staging_delay_tones` _(optional)_ (int): Delay tones setting for new race format
- `start_delay_min_ms` _(optional)_ (int): Delay minimum for new race format
- `start_delay_max_ms` _(optional)_ (int): Maximum delay duration for new race format
- `start_behavior` _(optional)_ (int): First crossing behavior for new race format
- `win_condition` _(optional)_ (int): Win condition for new race format
- `number_laps_win` _(optional)_ (int): Lap count setting for new race format
- `team_racing_mode` _(optional)_ (int): Racing mode, 0 for individual, 1 for team, 2 for co-op
- `points_method` _(optional)_ (string): JSON-serialized arguments for new race format

#### db.raceformat_duplicate(source_format_or_id)
Duplicate a race format. Returns the new `RaceFormat`.
- `source_format_or_id` (int|RaceFormat): Either a race format object or the ID of a race format

#### db.raceformat_alter(raceformat_id, name=None, unlimited_time=None, race_time_sec=None, lap_grace_sec=None, staging_fixed_tones=None, staging_delay_tones=None, start_delay_min_ms=None, start_delay_max_ms=None, start_behavior=None, win_condition=None, number_laps_win=None, team_racing_mode=None, points_method=None, points_settings=None, attributes=None)
Alter race format data. Returns tuple of this `RaceFormat` and affected races as `list[SavedRace]`.
- `raceformat_id` (int): ID of race format to alter
- `name` _(optional)_ (string): Name for new race format
- `unlimited_time` _(optional)_ (int): Unlimited Time setting for new race format
- `race_time_sec` _(optional)_ (int): Race duration for new race format
- `lap_grace_sec` _(optional)_ (int): Grace period for new race format
- `staging_fixed_tones` _(optional)_ (int): Fixed tones for new race format
- `staging_delay_tones` _(optional)_ (int): Delay tones setting for new race format
- `start_delay_min_ms` _(optional)_ (int): Delay minimum for new race format
- `start_delay_max_ms` _(optional)_ (int): Maximum delay duration for new race format
- `start_behavior` _(optional)_ (int): First crossing behavior for new race format
- `win_condition` _(optional)_ (int): Win condition for new race format
- `number_laps_win` _(optional)_ (int): Lap count setting for new race format
- `team_racing_mode` _(optional)_ (int): Racing mode, 0 for individual, 1 for team, 2 for co-op
- `points_method` _(optional)_ (string): JSON-serialized arguments for new race format
- `points_settings`  _(optional)_ (dict): arguments to pass to class ranking
- `attributes` _(optional)_ (dict): Attributes to alter, attribute values assigned to respective keys

#### db.raceformat_delete(raceformat_id)
Delete race format. Fails if race class has saved races associated, is assigned to the active race, or is the last format in database. Returns `boolean` success status.
- `raceformat_id` (int): ID of race format to delete

#### db.raceformats_reset()
Resets race formats to default. No return value.


### Frequency Sets
Frequency sets contain a mapping of band/channel/frequency values to seats. They also store enter and exit values.

Frequency sets are represented with the `Profiles` class, which has the following properties:
- `id` (int): Internal identifier
- `name` (string): User-facing name
- `description` (string): User-facing long description
- `frequencies` (string): JSON-serialized frequency objects per seat
- `enter_ats` (string): JSON-serialized enter-at points per seat
- `exit_ats` (string): JSON-serialized exit-at points per seat 
- `f_ratio` (int): Unused legacy value

`frequencies` can be JSON-unserialized (json.loads) to a dict:
- `b`: list of band designations, ordered by seat number; values may be string or None
- `c`: list of band-channel designations, ordered by seat number; values may be int or None
- `f`: list of frequencies, ordered by seat number; values are int

`enter_ats` and `exit_ats` can be JSON-unserialized (json.loads) to a dict:
- `v`: list of enter/exit values, ordered by seat number; values are int

The length of lists stored in `frequencies`, `enter_ats`, and `exit_ats` may not match the number of seats. In these cases values are either not yet available (if too few) or no longer used (if too many) for higher-index seats.

The sentinel value `RHUtils.FREQUENCY_ID_NONE` should be used when no frequency is defined.

When a seat's frequency is a known channel but its band and channel are missing, `db.frequencyset_add` and `db.frequencyset_alter` fill them in (see `utils.band_channel_for_frequency`). Frequency sets already stored are filled in the same way when the server starts.

**Notice:** The frequency set specification is expected to be modified in future versions. Please consider this while developing plugins.
- Rename class
- Simplify serialization for `enter_ats`, `exit_ats`
- Remove of unused `f_ratio`

#### db.frequencysets
_Read only_
All frequency set records. Returns `list[Profiles]`.

#### db.frequencyset_by_id(set_id)
A single frequency set record. Returns `Profiles`.
- `set_id` (int): ID of frequency set record to retrieve

#### db.frequencyset_add(name=None, description=None, frequencies=None, enter_ats=None, exit_ats=None)
Add a new frequency set to the database. Returns the new `Profiles`.
- `name` (string): Name for new frequency set
- `description` (string): Description for new frequency set
- `frequencies` (string|dict): Frequency, band, and channel information for new frequency set, as described above in serialized JSON (string) or unserialized (dict) form
- `enter_ats` (string|dict): Enter-at points for new frequency set, as described above in serialized JSON (string) or unserialized (dict) form
- `exit_ats` (string|dict): Exit-at points for new frequency set, as described above in serialized JSON (string) or unserialized (dict) form

#### db.frequencyset_duplicate(source_set_or_id)
Duplicate a frequency set. Returns the new `Profiles`.
- `source_set_or_id` (int|Profiles): Either a frequency set object or the ID of a frequency set

#### db.frequencyset_alter(set_id, name=None, description=None, frequencies=None, enter_ats=None, exit_ats=None)
Alter frequency set data. Returns the altered `Profiles` object.
- `set_id` (int): ID of frequency set to alter
- `name` (string): Name for new frequency set
- `description` (string): Description for new frequency set
- `frequencies` (string|dict): Frequency, band, and channel information for new frequency set, as described above in serialized JSON (string) or unserialized (dict) form
- `enter_ats` (string|dict): Enter-at points for new frequency set, as described above in serialized JSON (string) or unserialized (dict) form
- `exit_ats` (string|dict): Exit-at points for new frequency set, as described above in serialized JSON (string) or unserialized (dict) form

#### db.frequencyset_delete(set_or_id)
Delete frequency set. Fails if frequency set is last remaining. Returns `boolean` success status.
- `set_or_id` (int|Profiles): Either a frequency set object or the ID of a frequency set

#### db.frequencysets_reset()
Resets frequency sets to default. No return value.

### Saved Races
Saved races are sets of stored information about race history. The Saved race object stores results and metadata. For a complete picture of a saved race, it is necessary to fetch associated _Pilot Runs_ and _Laps_.

Saved races are represented with the `SavedRaceMeta` class, which has the following properties:
- `id` (int): Internal identifier
- `round_id` (int): round number
- `heat_id` (int): ID of associated heat
- `class_id` (int): ID of associated race class, or `CLASS_ID_NONE`
- `format_id` (int): ID of associated race format
- `start_time` (int): Internal (monotonic) time value of race start
- `start_time_formatted` (string): Human-readable time of race start
- `results` (dict|None): Internal use only; see below
- `_cache_status`: Internal use only

NOTE: Results should be accessed with the `db.race_results` method and not by reading the `results` property directly. The `results` property is unreliable because results calculation is delayed to improve system performance. `db.race_results` ensures the calculation is current, will return quickly from cache if possible, or will build it if necessary.

#### db.races
_Read only_
All saved race records. Returns `list[SavedRaceMeta]`.

#### db.race_by_id(race_id)
A single saved race record, retrieved by ID. Returns `SavedRaceMeta`.
- `race_id` (int): ID of saved race record to retrieve

#### db.race_by_heat_round(heat_id, round_number)
A single saved race record, retrieved by heat and round. Returns `SavedRaceMeta`.
- `heat_id` (int): ID of heat used to retrieve saved race
- `round_number` (int): round number used to retrieve saved race

#### db.races_by_heat(heat_id)
Saved race records matching the provided heat ID. Returns `list[RaceClass]`.
- `heat_id` (int): ID of heat used to retrieve saved race

#### db.races_by_raceclass(raceclass_id)
Saved race records matching the provided race class ID. Returns `list[RaceClass]`.
- `raceclass_id` (int): ID of race class used to retrieve saved race

#### db.race_attributes(race_or_id)
All custom attributes assigned to race. Returns `list[SavedRaceMetaAttribute]`.
- `race_or_id` (race|int): Either the race object or the ID of race

#### db.race_attribute_value(race_or_id, name, default_value=None)
The value of a single custom attribute assigned to race. Returns `string` regardless of registered field type, or default value.
- `race_or_id` (race|int): Either the race object or the ID of race
- `name` (string): attribute to retrieve
- `default_value` _(optional)_: value to return if attribute is not registered (uses registered default if available)

#### db.race_ids_by_attribute(name, value)
ID of races with attribute matching the specified attribute/value combination. Returns `list[int]`.
- `name` (string): attribute to match
- `value` (string): value to match

#### db.race_add(round_id, heat_id, class_id, format_id, start_time, start_time_formatted)
Add a saved race directly in the database. Returns `SavedRaceMeta`.
- `round_id` (int): round number
- `heat_id` (int): ID of associated heat
- `class_id` (int): ID of associated race class, or `CLASS_ID_NONE`
- `format_id` (int): ID of associated race format
- `start_time` (int): Internal (monotonic) time value of race start
- `start_time_formatted` (string): Human-readable time of race start

#### db.race_alter(race_id, attributes=None)
Alter race data. Supports only custom attributes. No return value.
- `race_id` (int): ID of race to alter
- `attributes` _(optional)_ (list[dict]): Attributes to alter, attribute values assigned to respective keys

#### db.race_results(race_or_id)
Calculated result set for saved race. Returns `dict`.
- `race_or_id` (int|SavedRaceMeta): Either the saved race object or the ID of saved race

#### db.race_results_rebuild(race_or_id)
Rebuild the result caches that include a saved race (the race, its heat and class, and the event) and update connected clients. Call this after adding or changing race data with `db.race_add` and `db.pilotrun_add`, which do not update results themselves. Returns `True`, or `False` if the race was not found.
- `race_or_id` (int|SavedRaceMeta): Either the saved race object or the ID of saved race

#### db.race_delete(race_or_id, keep_copy=True)
Delete a saved race with its pilot runs, laps, splits and attributes. Other rounds of the heat are not renumbered or altered. Unless `keep_copy` is `False`, a copy of the race is kept as a deleted race (see below) so it can be restored. Result caches are rebuilt, connected clients are updated and `Evt.RACE_DELETE` is triggered with `race_id`, `heat_id`, `round_id`, `class_id`, `deleted_race_id` (`None` without a copy), `race` (the race data, as from `db.deleted_race_data`) and `next_round` (the heat's next round number after the delete). Returns `True` if the race was deleted, `False` if it was not found or could not be deleted. A race is not deleted while the current race is in its heat and is staging, running or not yet saved or discarded.
- `race_or_id` (int|SavedRaceMeta): Either the saved race object or the ID of saved race
- `keep_copy` _(optional)_ (boolean): Keep a copy of the race that can be restored

#### db.races_clear()
Delete all saved races and all deleted-race copies. The next read of `eventresults.results` rebuilds the results without them. No return value.


### Deleted Races
Copies of saved races deleted with `db.race_delete` or the Marshal page. A deleted race can be restored if its heat, round, class, format and pilots still fit.

Deleted races are represented with the `DeletedRace` class, which has the following properties:
- `id` (int): Internal identifier
- `race_id` (int): ID the saved race had
- `round_id` (int): round number
- `heat_id` (int): ID of associated heat
- `class_id` (int): ID of associated race class, or `CLASS_ID_NONE`
- `format_id` (int): ID of associated race format
- `start_time_formatted` (string): Human-readable time of race start
- `deleted_time_formatted` (string): Human-readable time the race was deleted
- `data` (string): Internal use only; use `db.deleted_race_data`

#### db.deleted_races
_Read only_
All deleted race records, newest first. Returns `list[DeletedRace]`.

#### db.deleted_race_by_id(deleted_race_id)
A single deleted race record, retrieved by ID. Returns `DeletedRace`.
- `deleted_race_id` (int): ID of deleted race record to retrieve

#### db.deleted_race_data(deleted_race_or_id)
The stored copy of a deleted race. Returns `dict` with keys `race` (the saved race fields), `attributes` (dict of custom attributes) and `pilotruns` (list of pilot run fields, each with `laps` and `splits` lists), or `None` if not found.
- `deleted_race_or_id` (int|DeletedRace): Either the deleted race object or the ID of deleted race

#### db.deleted_race_conflicts(deleted_race_or_id)
Reasons the deleted race cannot be restored as it was, such as its heat no longer existing, its round of the heat already having a race, or a race in its heat being in progress. Returns `list[string]`, empty if the race can be restored, or `None` if not found.
- `deleted_race_or_id` (int|DeletedRace): Either the deleted race object or the ID of deleted race

#### db.race_restore(deleted_race_or_id)
Restore a deleted race with its pilot runs, laps, splits and attributes, and remove the deleted race record. The race keeps its former ID if no other race has taken it. Nothing is restored if `db.deleted_race_conflicts` reports any conflict or a step fails. Result caches are rebuilt, connected clients are updated and `Evt.RACE_RESTORE` is triggered with `race_id`, `heat_id`, `round_id`, `class_id`, `deleted_race_id` and `next_round` (the heat's next round number after the restore). Returns `SavedRaceMeta`, or `False` if the race was not restored.
- `deleted_race_or_id` (int|DeletedRace): Either the deleted race object or the ID of deleted race


### Saved Race &rarr; Pilot Runs
Pilot Runs store data related to individual pilots in each race, except lap crossings. Each saved race has one or more pilot runs associated with it.

Saved races are represented with the `SavedPilotRace` class, which has the following properties:
- `id` (int): Internal identifier
- `race_id` (int): ID of associated saved race
- `node_index` (int): Seat number
- `pilot_id` (int): ID of associated pilot
- `history_values` (string): JSON-serialized raw RSSI data
- `history_times` (string): JSON-serialized timestamps for raw RSSI data 
- `penalty_time` (int): Not implemented
- `penalty_desc` (string): Not implemented
- `enter_at` (int): Gate enter calibration point
- `exit_at` (int): Gate exit calibration point
- `frequency` (int): Active frequency for this seat at race time

#### db.pilotruns
_Read only_
All pilot run records. Returns `list[SavedPilotRace]`.

#### db.pilotrun_by_id(run_id)
A single pilot run record, retrieved by ID. Returns `SavedPilotRace`.
- `run_id` (int): ID of pilot run record to retrieve

#### db.pilotruns_by_race(race_id)
Pilot run records matching the provided saved race ID. Returns `list[SavedPilotRace]`.
- `race_id` (int): ID of saved race used to retrieve pilot runs

#### db.pilotrun_add(race_id, node_index, pilot_id, history_values, history_times, enter_at, exit_at, frequency, laps, marshal_type=None, splits=None)
Add a `SavedPilotRace` directly in the database. Laps and splits must be added during creation. Returns `True`.
- `race_id` (int): ID of associated saved race
- `node_index` (int): Seat number
- `pilot_id` (int): ID of associated pilot
- `history_values` (string): JSON-serialized raw RSSI data
- `history_times` (string): JSON-serialized timestamps for raw RSSI data 
- `enter_at` (int): Gate enter calibration point
- `exit_at` (int): Gate exit calibration point
- `frequency` (int): Active frequency for this seat at race time
- `laps` (list[Crossing]): List of `Crossing` objects to add to this run
- `marshal_type` _(optional)_ (int): Marshal type of the seat's timing interface
- `splits` _(optional)_ (list[dict]): Splits to add to this run; each item requires `lap_id`, `split_id`, `split_time_stamp` and `split_time`, and may also include `split_time_formatted`, `split_speed`, `speed_only`

#### db.pilotrun_alter(pilotrace_id, enter_at=None, exit_at=None, laps=None)
Apply a marshalled correction to an existing `SavedPilotRace`: enter/exit calibration and/or a replacement lap list. Mirrors the behavior of the built-in Marshal page, including clearing dependent result caches and firing `Evt.LAPS_RESAVE`. Fields left as `None` are unchanged. Returns `True` on success, `False` if `pilotrace_id` (or its saved race) does not exist.
- `pilotrace_id` (int): ID of pilot run record to alter
- `enter_at` (int): Gate enter calibration point
- `exit_at` (int): Gate exit calibration point
- `laps` (list[dict]): Replacement lap list; each item requires `lap_time_stamp` and `lap_time`, and may also include `lap_time_formatted` (computed automatically if omitted), `peak_rssi`, `source`, `deleted`

#### db.pilotrun_suggest_calibration(pilotrace_id)
Suggest EnterAt/ExitAt values for a saved pilot run from its stored RSSI history, as the Marshal page's "Auto Adjust" does: the widest range of EnterAt over which the crossing count holds steady is taken as the gate band, and ExitAt is placed where the recalculated laps are cleanest. Nothing is changed; pass the values to `pilotrun_alter` to apply them. Returns `dict` with `enter_at`, `exit_at` and `lap_count` (the laps a recalculation with those values gives), or `None` if the run has no usable RSSI history or no gate passes stand out.
- `pilotrace_id` (int): ID of pilot run record

#### db.pilotrun_auto_adjust(pilotrace_id)
Apply the Marshal page's "Auto Adjust" to a saved pilot run and save it: the suggested EnterAt/ExitAt (as from `pilotrun_suggest_calibration`) are stored with the run, and its laps are replaced by the laps recalculated with those values plus the run's existing manual and API laps. The run's node also gets the suggested EnterAt/ExitAt, saved to the current profile; if a race is running and the node is crossing the gate, they are set when the crossing ends. A priority message reporting the new values is shown, result caches are rebuilt, the levels are re-tuned if adaptive calibration is on, and `Evt.LAPS_RESAVE` is triggered, as for a save on the Marshal page. The previous values and laps, and the node's previous EnterAt/ExitAt, are kept for `pilotrun_auto_adjust_undo`. Returns `dict` with `enter_at`, `exit_at`, `mode` (`'replace'`), `lap_count` (counted laps after the change), `laps_added` (change in the number of counted laps) and `recovered_laps` (always empty here; see `race.seat_auto_adjust`), or `None` if nothing was changed.
- `pilotrace_id` (int): ID of pilot run record

#### db.pilotrun_auto_adjust_undo(pilotrace_id)
Restore a saved pilot run's EnterAt/ExitAt and laps to what they were before its last `pilotrun_auto_adjust`, and put the node's previous EnterAt/ExitAt back, saved to the current profile, with the same follow-up as that call. Kept values are held in memory until used or the server restarts. Returns `True` if restored, `False` if there was nothing to undo.
- `pilotrace_id` (int): ID of pilot run record

### Saved Race &rarr; Pilot Run &rarr; Laps
Laps store data related to start gate crossings. Each pilot run may have one or more laps associated with it. When displaying laps, be sure to reference the associated race format.

Laps are represented with the `SavedRaceLap` class, which has the following properties:
- `id` (int): Internal identifier
- `race_id` (int): ID of associated saved race
- `pilotrace_id` (int): ID of associated pilot run
- `node_index` (int): Seat number
- `pilot_id` (int): ID of associated pilot
- `lap_time_stamp` (int): Milliseconds since race start time
- `lap_time` (int): Milliseconds since previous counted lap
- `lap_time_formatted` (string): Formatted user-facing text
- `source` (LapSource): Lap source type
- `deleted` (boolean): True if record should not be counted in results calculations

`Database.LapSource` describes the method used to enter a lap into the database:
- `LapSource.REALTIME`: Lap added by (hardware) interface in real time
- `LapSource.MANUAL`: Lap added manually by user in UI
- `LapSource.RECALC`: Lap added after recalculation (marshaling) of RSSI data
- `LapSource.AUTOMATIC`: Lap added by other automatic process
- `LapSource.API`: Lap added by API (plugin)

#### db.laps
_Read only_
All lap records. Returns `list[SavedRaceLap]`.

#### db.laps_by_pilotrun(run_id)
Lap records matching the provided pilot run ID. Returns `list[SavedRaceLap]`.
- `run_id` (int): ID of pilot run used to retrieve laps

### Saved Race &rarr; Pilot Run &rarr; Lap Splits
Lap splits store data related to split-timer crossings reported by secondary timers running in `split` mode. Each pilot run may have zero or more lap splits associated with it. Splits are only recorded when split timers are in use, and `split_speed` is only populated when the secondary timer is configured with a `distance` value.

Lap splits are represented with the `SavedRaceLapSplit` class, which has the following properties:
- `id` (int): Internal identifier
- `race_id` (int): ID of associated saved race
- `pilotrace_id` (int): ID of associated pilot run
- `node_index` (int): Seat number
- `pilot_id` (int): ID of associated pilot
- `lap_id` (int): Number of the lap during which the split was recorded
- `split_id` (int): Index of the split timer that recorded the crossing
- `split_time_stamp` (float): Milliseconds since race start time
- `split_time` (float): Milliseconds since previous split (or since the start of the lap)
- `split_time_formatted` (string): Formatted user-facing text
- `split_speed` (float): Recorded speed, or `None` if not available
- `speed_only` (boolean): True if the record was generated for a speed callout and is not part of the lap's split sequence

Lap splits are stored against the pilot run and lap number rather than against an individual `SavedRaceLap` record, so they are not renumbered when a race is marshaled.

#### db.saved_lap_splits
_Read only_
All saved lap split records. Returns `list[SavedRaceLapSplit]`.

#### db.saved_lap_splits_by_pilotrun(run_id)
Saved lap split records matching the provided pilot run ID. Returns `list[SavedRaceLapSplit]`.
- `run_id` (int): ID of pilot run used to retrieve lap splits

#### db.saved_lap_splits_by_race(race_id)
Saved lap split records matching the provided saved race ID. Returns `list[SavedRaceLapSplit]`.
- `race_id` (int): ID of saved race used to retrieve lap splits


### Options
Options are settings that apply to a server globally.

Options are stored with the `GlobalSettings` class, which has the following properties:
- `id` (int): Internal identifier
- `option_name` (string): name of option
- `option_value` (string): value of option

#### db.options
_Read only_
All options. Returns `list[GlobalSettings]`.

#### db.option(name, default=False, as_int=False)
Value of option with the provided name. Returns the option value.
- `name` (string): name of option to retrieve
- `default` _(optional)_ (string): Value to return if option does not exist
- `as_int` _(optional)_ (boolean): Return value as integer instead of string

#### db.option_set(name, value)
Set value for the option with provided name. No return value.
- `name` (string): name of option to alter
- `value` (string): new value for option

#### db.options_reset()
Delete all options. No return value.

### Other Database Files
Read saved races from database files other than the live one, such as backups in the server's `db_bkp` directory or a database copied from another timer.

#### db.backup_dir
_Read only_
Full path of the directory where the server keeps database backups. Returns `string`.

#### db.backup_list()
Database backup files in `db.backup_dir`, sorted by name. Returns `list[string]` of file names (empty if there are none).

#### db.open_readonly(source, name=None)
Open a database for reading only, without touching the live database. Use it as a context manager, which closes the database at the end, or call `close()` on the result when done:

```
with rhapi.db.open_readonly(os.path.join(rhapi.db.backup_dir, name)) as backup:
    for race in backup.races:
        runs = backup.pilotruns_by_race(race.id)
```

`source` can also be a database's contents, such as a file a user picked in the browser and sent to the plugin. They are read into memory and no file is written:

```
def on_upload(data):
    try:
        with rhapi.db.open_readonly(data['contents'], data['filename']) as upload:
            races = upload.races
    except ValueError as ex:
        rhapi.ui.message_alert(str(ex))
```

Returns a `DatabaseReader`, or raises `FileNotFoundError` if there is no such file, or `ValueError` if it is not a RotorHazard database with saved races (including empty or invalid contents) or was written by a newer server version than this one.
- `source` (string|bytes): path of the database file, where a relative path is relative to the data directory; or the database's contents as `bytes`, `bytearray` or `memoryview`
- `name` _optional_ (string): name to show for a database given as contents, such as the uploaded file's name

Contents are opened with SQLite's in-memory deserialization (Python 3.11 or newer). Where it is not available, such as on Python 3.10, they are written to a temporary file in the system temp directory, copied into memory, and the file is deleted before `open_readonly` returns.

Files from older server versions can be read: each table is read by the columns the file has, and an attribute the file has no column for is `None`. The reader has these properties and methods, named and behaving as the matching `db` ones but returning read-only records (`DatabaseRecord`) instead of live data objects:
- `races`, `race_by_id(race_id)`, `races_by_heat(heat_id)`: saved races, with the attributes of `SavedRaceMeta` except `results`
- `pilotruns`, `pilotrun_by_id(run_id)`, `pilotruns_by_race(race_id)`: pilot runs, with the attributes of `SavedPilotRace`, including RSSI history (see `db.pilotrun_history`)
- `laps_by_pilotrun(run_id)`: laps, with the attributes of `SavedRaceLap`, in time order
- `pilots`, `pilot_by_id(pilot_id)`; `heats`, `heat_by_id(heat_id)`; `raceclasses`, `raceclass_by_id(raceclass_id)`; `raceformats`, `raceformat_by_id(format_id)`: with the attributes stored in their tables (computed ones, such as a heat's `display_name`, are not available)
- `option(name, default=None)`: the stored value of an option
- `server_api` (int): server API version the file was written by (`0` if it does not say)
- `path` (string): the file's path, or `None` for a database given as contents
- `name` (string): the file's name without its directory; for a database given as contents, the `name` passed to `open_readonly`, or `"(in memory)"` if none was
- `close()`: close the database, releasing the memory of one given as contents

A record's attributes cannot be changed; `asdict()` returns them as a `dict`. Methods return `None` (or an empty list) for something not in the file.

#### db.pilotrun_history(pilotrun_or_id)
The RSSI history of a pilot run, decoded. Works with live pilot runs and with records from `db.open_readonly`. Returns `tuple` of `(values, times)`, each a `list` (empty if the run has no history), or `None` if no live pilot run has the given ID.
- `pilotrun_or_id` (SavedPilotRace|DatabaseRecord|int): pilot run, or ID of a live pilot run


## Data input/output

View and import/export data from the database via registered `DataImporter` and `DataExporter`. See [Data Exporters](Plugins.md#data-exporters) and [Data Importers](Plugins.md#data-importers).
These methods are accessed via `RHAPI.io` 

### All Properties and Methods

#### io.exporters
_Read only_
All registered exporters. Returns `list[DataExporter]`.

#### io.run_export(exporter_id)
Run selected exporter. Returns output of exporter or `False` if error.
- `exporter_id` (string): identifier of exporter to run

#### io.importers
_Read only_
All registered importers. Returns `list[DataImporter]`.

#### io.run_import(importer_id, data, import_args=None)
Run selected importer on supplied `data`. Returns output of importer or `False` if error.
- `importer_id` (string): identifier of importer to run
- `data` (any): data to import
- `import_args` _(optional)_ (): arguments passed to the importer, overrides defaults


## Heat Generation

View and Generate heats via registered `HeatGenerator`. See [Heat Generators](Plugins.md#heat-generators).
These methods are accessed via `RHAPI.heatgen` 

### All Properties and Methods

#### heatgen.generators
_Read only_
All registered generators. Returns `list[HeatGenerator]`.

#### heatgen.generate(generator_id, generate_args)
Run selected generator, creating heats and race classes as needed. Returns output of generator or `False` if error.
- `generator_id` (string): identifier of generator to run
- `generate_args` (dict): arguments passed to the generator, overrides defaults



## Class Ranking

View registered `RaceClassRankMethods`.
These methods are accessed via `RHAPI.classrank` 

### All Properties and Methods

#### classrank.methods
_Read only_
All registered class ranking methods. Returns `dict` with the following format:
- `name`: `RaceClassRankMethod`



## Race Points

View registered `RacePointsMethods`.
These methods are accessed via `RHAPI.points` 

### All Properties and Methods

#### points.methods
_Read only_
All registered race points methods. Returns `dict` with the following format:
- `name`: `RacePointsMethod`



## LED

Activate and manage connected LED displays via registered `LEDEffects`.
These methods are accessed via `RHAPI.led` 

### All Properties and Methods

#### led.enabled
_Read only_
Returns True if LED system is enabled.

#### led.effects
_Read only_
All registered LED effects. Returns `list[LEDEffects]`.

#### led.effect_by_event(event)
LED effect assigned to event. Returns `LEDEffect` or None if event does not exist
- `event` (string): event to retrieve effect from

#### led.effect_set(event, name)
Assign effect to event. Returns boolean success value.
- `event` (string): event to assign
- `name` (string): effect to assign to event

#### led.clear
Clears LEDs. No return value.

#### led.display_color(seat_index, from_result=False)
Color of seat in active race. Returns `Color`.
- `seat_index` (int): Seat number
- `from_result` _(optional)_ (boolean): True to use previously active (cached) race data

#### led.activate_effect(args)
Immediately activate an LED effect. **Should usually be called asynchronously with `gevent.spawn()`.**
- `args` (dict): Must include `handler_fn` to activate; other arguments are passed to handler



## Video Receivers

View and manage connected Video Receiver devices.
These methods are accessed via `RHAPI.vrxcontrol` 

**Notice:** The vrx control specification is expected to be modified in future versions. Please consider this while developing plugins.

### All Properties and Methods

#### vrxcontrol.enabled
_Read only_
Returns True if VRx control system is enabled.

#### vrxcontrol.status
_Read only_
Returns status of VRx control system.

#### vrxcontrol.devices
_Read only_
Returns list of attached VRx control devices.

#### vrxcontrol.kill
Shuts down VRx control system.

#### vrxcontrol.devices_by_pilot(seat, pilot_id)
List VRx control devices connected with a specific pilot.
- `seat` (int): seat number
- `pilot_id` (int): ID of pilot



## Active Race

View and manage the currently active race.
These methods are accessed via `RHAPI.race` 

### All Properties and Methods

#### race.pilots
_Read only_
Pilot IDs, indexed by seat. Returns `list[int]`.
To change pilots, adjust the corresponding heat (identified by `race.heat`).

#### race.teams
_Read only_
Team of each pilot, indexed by seat. Returns `list[string]`.
To change teams, adjust the corresponding pilot (identified by matching seat index in `race.pilots`).

#### race.slots
_Read only_
Total number of seats/slots. Returns `int`.

#### race.seat_colors
_Read only_
Active color for each seat, indexed by seat. Returns `list[Color]`.

#### race.update_colors()
_Read only_
Loads color set into current race based on color mode and values in database. No return value.

#### race.heat
_Read/write_
ID of assigned heat (`int` or `None`). `None` is practice mode.
To change active heat options, adjust the assigned heat.

#### race.round
_Read only_
Round number the next race of the current heat will be saved as (`int`). For a class with round type Heat Groups this is the heat's group number; `0` when no heat is assigned.

#### race.frequencyset
_Read/write_
ID of current frequency set (`int`).
To change active frequency set options, adjust the assigned frequency set.

#### race.raceformat
_Read/write_
Active race format object. Returns `RaceFormat`, or `None` if timer is in secondary mode.
To change active format options, adjust the assigned race format.

#### race.status
_Read only_
Current status of system. Returns `RaceStatus`.

`RHRace.RaceStatus` describes the current state:
- `RaceStatus.READY`: Ready to start a new race, no race running
- `RaceStatus.STAGING`: System is staging, race begins imminently
- `RaceStatus.RACING`: Racing is underway
- `RaceStatus.DONE`: System no longer listening for lap crossings, race results must be saved or discarded

#### race.race_time_sec
_Read only_
Duration of the current race in seconds, or `0` if the race is not time-limited. Returns `int` (`float` in co-op mode). Taken from the active race format, but co-op racing mode may override it with the heat's best-time value.

#### race.unlimited_time
_Read only_
Whether the race clock counts up rather than down to a fixed duration. Returns `int` used as a boolean. Taken from the active race format, but co-op racing mode may override it.

#### race.stage_time_internal
_Read only_
Internal (monotonic) timestamp of race staging start time. Returns `int`

#### race.start_time
_Read only_
System timestamp of race start time. Returns `datetime`. 

#### race.start_time_internal
_Read only_
Internal (monotonic) timestamp of race start time. Is a future time during staging. Returns `int`.

#### race.end_time_internal
_Read only_
Internal (monotonic) timestamp of race end time. Invalid unless `race.status` is `DONE`. Returns `int`.

#### race.seats_finished
_Read only_
Flag indicating whether pilot in a seat has completed all laps. Returns `dict` with the format `id` (int):`value` (boolean).

#### race.laps
_Read only_
Calculated lap results. Returns `dict`.

#### race.any_laps_recorded
_Read only_
Whether any laps have been recorded for this race. Returns `boolean`.

#### race.laps_raw
_Read only_
All lap data. Returns `list[dict]`.

#### race.laps_active_raw(filter_late_laps=False)
All lap data, removing deleted laps. Returns `list[dict]`.
- `filter_late_laps` _(optional)_: Set `True` to also remove laps flagged as late.

#### race.lap_add(seat_index, timestamp, peak=None)
Add a lap record to the current race. Laps must be entered sequentially. No return value.
- `seat_index` (int): seat number on which to add lap
- `timestamp` (int): timestamp of lap to add, in server monotonic time
- `peak` _(optional)_ (int): peak RSSI of the pass, stored with the lap

#### race.laps_replace(seat_index, laps)
Replace all laps of a seat in the current race, as the Marshal page does for the current race: laps are renumbered, results recalculated and the lap list broadcast to all clients, and `Evt.RACE_LAPS_REPLACE` is triggered. No return value.
- `seat_index` (int): seat whose laps to replace
- `laps` (list[dict]): replacement lap list, in order; each item requires `lap_time_stamp` and `lap_time` (both in milliseconds), and may also include `source` (default `LapSource.API`), `deleted` (default `False`) and `peak_rssi` (peak RSSI of the pass, default `None`)

#### race.lap_insert(seat_index, lap_time_stamp, source=LapSource.API, peak=None)
Insert a lap into the current race (running or stopped) at its place by time stamp, for a pass the seat missed. Unlike `lap_add`, the lap need not be the latest. Later laps are renumbered, lap times and finished flags recalculated, later splits moved up a lap, the win condition and leader rechecked and the lap list broadcast to all clients, and `Evt.LAP_INSERT` is triggered with `node_index` and `lap_index`. Minimum lap rules are not applied. Returns the index of the new lap in the seat's lap list, or `None` if the race is not running or stopped.
- `seat_index` (int): seat on which to insert the lap
- `lap_time_stamp` (int): time stamp of the lap, in milliseconds since the race start
- `source` _(optional)_ (int): `LapSource` of the lap
- `peak` _(optional)_ (int): peak RSSI of the pass, stored with the lap

#### race.seat_suggest_calibration(seat_index)
Suggest EnterAt/ExitAt values for a seat of the current race from its RSSI history so far, as `db.pilotrun_suggest_calibration` does for a saved run. Nothing is changed. Returns `dict` with `enter_at`, `exit_at` and `lap_count`, or `None` if the seat has no usable RSSI history or no gate passes stand out.
- `seat_index` (int): seat to suggest values for

#### race.seat_auto_adjust(seat_index)
Apply the Marshal page's "Auto Adjust" to a seat of the current race. When a pass is recovered, or once the race is stopped, the suggested EnterAt/ExitAt are set on the node and saved to the current profile.
- While the race is running (`'recover'` mode), only passes the seat has no lap for are added, with `race.lap_insert`, as recalculated laps; existing laps are kept. Passes still in progress or ending within the last few seconds, passes within a second of an existing (or deleted) lap, and, unless the minimum lap behavior is "Highlight", passes closer than the minimum lap time to a counted lap are skipped. With "Ignore lower peaks", a pass with a higher peak replaces the laps timed by the node that are too close to it. If the node is crossing the gate, the new levels are set when the crossing ends. If no pass is added, nothing is changed: EnterAt/ExitAt are left as they were, no undo is kept (an earlier one stays available), and `None` is returned.
- Once the race is stopped (`'replace'` mode), the seat's laps are replaced by the recalculated laps plus its existing manual and API laps, as with `laps_replace`.

The previous values (and, once stopped, laps) are kept for `seat_auto_adjust_undo`. Returns `dict` with `enter_at`, `exit_at`, `mode`, `lap_count` (counted laps after the change), `laps_added` (change in the number of counted laps) and `recovered_laps`, or `None` if nothing was changed, including when no race is running or stopped.

`recovered_laps` lists the laps added in `'recover'` mode that are still present, in time stamp order, and is empty in `'replace'` mode. Each is a `dict` with:
- `lap_number` (int): lap number as the Run page shows it (`-1` for a late lap)
- `lap_time` (int): the lap's own lap time in ms, from the previous crossing
- `lap_time_formatted` (string): the lap time as the Run page shows it
- `lap_time_stamp` (int): the lap's time stamp in ms from the race start
- `seat_index` (int): seat to adjust

#### race.seat_auto_adjust_undo(seat_index)
Undo the seat's last `seat_auto_adjust` in the current race: EnterAt/ExitAt are set back and saved to the profile, and the laps it added are deleted and any it replaced are restored (`'recover'` mode) or its previous laps put back (`'replace'` mode). Laps recorded since the adjustment are kept in `'recover'` mode. Returns `True` if undone, `False` if there was nothing to undo in the current race.
- `seat_index` (int): seat to restore

#### race.last_race
_Read only_
The saved-off copy of the most recent race, set when the current race is cleared (after a save or a discard) and cleared when the next race is staged. Returns `RHRace`, or `None`.

#### race.results
_Read only_
Calculated race results. Returns `dict`.

#### race.team_results
_Read only_
Calculated race team results. Returns `dict`, or `None` if not in team mode.

#### race.win_status
_Read only_
True if a winner has been declared. Returns `boolean`.

#### race.race_winner_name
_Read only_
Callsign of race winner, if declared. Returns `str`, or `None`.

#### race.race_winner_phonetic
_Read only_
Phonetic of race winner, if declared. Returns `str`, or `None`.

#### race.race_winner_lap_id
_Read only_
Lap count of race winner, if declared. Returns `int`, or `None`.

#### race.race_winner_pilot_id
_Read only_
Pilot database ID of race winner, if declared. Returns `int`, or `None`.

#### race.prev_race_winner_name
_Read only_
Callsign of previous race winner, if declared. Updates upon race save. Returns `str`, or `None`.

#### race.prev_race_winner_phonetic
_Read only_
Phonetic of previous race winner, if declared. Updates upon race save.. Returns `str`, or `None`.

#### race.prev_race_winner_pilot_id
_Read only_
Pilot database ID of previous race winner, if declared. Updates upon race save. Returns `int`, or `None`.

#### race.race_leader_lap
_Read only_
Lap count of current race leader. Returns `int`, or `None`.

#### race.race_leader_pilot_id
_Read only_
Pilot database ID of current race leader. Returns `int`, or `None`.

#### race.scheduled
_Read only_
Internal (monotonic) timestamp of scheduled race staging start time. Returns `int`, or `None` if race is not scheduled. 

#### race.schedule(sec_or_none, minutes=0, force_save=False)
The offset targets the first staging tone, or race start when the format has no staging delay. For a ready race, preparation begins up to `SYNC_LEADTIME_SECS` before that target. Once staging begins, use `race.stop()` to abort. The race format still determines any fixed or random delay before race start.

Schedule race with a relative future time offset. Fails if `race.status` is not `READY`. Cancels existing schedule if both values are falsy. Returns boolean success value.
- `sec_or_none`: seconds ahead to schedule race
- `minutes` _(optional)_: minutes ahead to schedule race
- `force_save` _(optional)_: if `True` and active race is stopped at scheduled time, save and stage race

#### race.stage()
Begin race staging sequence. May fail if `race.status` is not `READY`. No return value.

#### race.stop(doSave=False)
Stop race. No return value.
- `doSave` _(optional)_: run race data save routines immediately after stopping

#### race.save()
Save laps and clear race data. May activate heat advance and other procedures. No return value.

#### race.clear()
Clear laps and reset `race.status` to `READY`. Fails if `race.status` is `STAGING` or `RACING`—stop race before using. No return value.



## Event Results

View result data for all races, heats, classes, and event totals.
These methods are accessed via `RHAPI.eventresults` 

### All Properties and Methods

#### eventresults.results
_Read only_
Calculated cumulative results. Returns `dict`.



## Language and Translation

View and retrieve loaded translation strings.
These methods are accessed via `RHAPI.language` 

### All Properties and Methods

#### language.languages
_Read only_
List of available languages. Returns `list[string]`.

#### language.dictionary
_Read only_
Full translation dictionary of all loaded languages. Returns `dict`.

#### language.\_\_(text, domain='')
Translate `text`. Returns translated `string`, or `text` if not possible.
-`text` (string): Input to translate
-`domain` _(optional)_ (string): Language to use, overriding system setting



## Hardware Interface

View information provided by the hardware interface layer.
These methods are accessed via `RHAPI.interface` 

### All Properties and Methods

#### interface.seats
_Read only_
Hardware interface information. Returns `list[Node]`. Each seat's `provider_type` is the `InterfaceType` of the interface it belongs to (see `interface.seat_provider_type`), and `provider` is that interface object. Seats can be added or removed while the server runs (when serial ports or the number of mock nodes are changed); `Evt.NODES_CHANGE` is then triggered, with `num_nodes`, `added` and `removed` (numbers of seats).

#### interface.seat_enter_at_set(seat_index, level)
Set the EnterAt level of a seat on the live node, as the Settings page does: the level is stored in the current profile and broadcast to all clients. No return value.
- `seat_index` (int): seat to change
- `level` (int): new EnterAt level

#### interface.seat_exit_at_set(seat_index, level)
Set the ExitAt level of a seat on the live node, as the Settings page does: the level is stored in the current profile and broadcast to all clients. No return value.
- `seat_index` (int): seat to change
- `level` (int): new ExitAt level

#### interface.seat_crossing_end(seat_index)
End a crossing in progress on a seat, as the server does at race start and stop, so the node reports the pass. Has no effect on nodes whose firmware does not support it. No return value.
- `seat_index` (int): seat whose crossing to end

#### interface.seat_provider_type(seat_index)
The kind of interface a seat belongs to. Returns `InterfaceType` (`from interface_mapper import InterfaceType`): `InterfaceType.MOCK` (0) for a mock (simulated) seat, `InterfaceType.RH` (1) for a seat on RotorHazard node hardware, or `InterfaceType.RHAPI` (2) for a seat on an interface a plugin added with `interface.add`.
- `seat_index` (int): seat to check

#### interface.is_mock_only()
Whether every seat is a mock seat, so no timing hardware is in use. Returns `False` when there are no seats. Returns `boolean`.

#### interface.register_mock_signal(name, label, provider)
Register a signal source for mock (simulated) seats. It is listed under "Mock Node Signal" on the Advanced Settings page, and when chosen there (the `GENERAL` / `MOCK_NODE_SIGNAL` setting holds its `name`), the mock interface reads every mock seat's signal from it. Returns `True` if registered, or `False` if the name is already taken or is a number (numbers are the built-in signals: `0` None, `1` Replay `mock_data_[n].csv`, `2` Simulated, `3` Simulated - Pass Peak Only, `4` Simulated - Pass Peak Only (+RSSI)).
- `name` (string): internal identifier, stored in the setting
- `label` (string): name shown on the Advanced Settings page; it is passed through translation
- `provider` (MockSignalProvider): the signal source; subclass `MockSignalProvider` from `MockSignal` (`from MockSignal import MockSignalProvider, SignalSample`) and override:
  - `read(node, now)`: return a `SignalSample` for the seat (`node` is the seat object, as in `interface.seats`; `now` is the monotonic read time), a list of them in time order, or `None` for no reading this update. Called for each mock seat with a frequency on every update of the mock interface: every 0.5 s by default, set by the `GENERAL` / `MOCK_UPDATE_INTERVAL` setting ("Mock Node Update Interval" on the Advanced Settings page), or by the `RH_UPDATE_INTERVAL` environment variable, which overrides it. To replay readings more often than that, return the ones due since the last update as a list, each with its `read_time`; their crossings and passes are handled one reading at a time.
  - `start()` and `stop()` _(optional)_: called when the provider becomes, or stops being, the active signal.
  - `on_race_status(status)` _(optional)_: called with each `RaceStatus` change while the provider is active.
  - `marshal_type` _(optional)_: class or instance attribute giving the `MarshalType` of the seats it drives (default `MarshalType.FULL_RSSI`).
  - `label_detail` _(optional)_: text shown after the label.

All provider methods run in the mock interface's update greenlet, so they must not block (no blocking I/O or long computation; use `gevent` to do slow work elsewhere). An exception from `read` is logged once and treated as no reading. If the setting names a signal that is not registered (for example when its plugin is not loaded), the seats get no signal until it is registered.

`SignalSample` holds one reading as a node reports it:
- `lap_id` (int): count of passes completed; a change records a pass
- `rssi` (int): current RSSI
- `cross_flag` (boolean): whether a crossing is in progress
- `ms_val` _(optional)_ (int): milliseconds between the pass and this reading
- `node_peak_rssi`, `pass_peak_rssi`, `pass_nadir_rssi`, `node_nadir_rssi`, `loop_time` _(optional)_ (int): node statistics
- `peak_rssi`, `peak_first_time`, `peak_last_time`, `nadir_rssi`, `nadir_first_time`, `nadir_last_time` _(optional)_ (int): peak and nadir since the previous reading, recorded as RSSI history; times are milliseconds before this reading
- `history_flag` _(optional)_ (boolean): `False` records no RSSI history, as pass-peak-only hardware does (default `True`)
- `read_time` _(optional)_ (float): monotonic time of the reading, for one taken earlier than the update it is returned in; pass and history times are taken from it (default: the update's read time)

The built-in "Replay" signal reads `mock_data_[n].csv` (n is the seat number) from the data directory, in the format the hardware interface logs node data. When a file's first column (the read time) rises steadily, readings are replayed at their recorded spacing; otherwise one line is used per update, as before. Malformed lines are skipped and counted in the log.

#### interface.mock_signals
_Read only_
Registered mock signal sources. Returns `list[dict]` with `name` and `label`.



## Persistent Configuration

View information stored in server configuration and persistent (non-event, non-database) storage. Data is organized in sections and then by key. You may register custom sections and store data in them, which is kept persistently and outside of the event database. These methods are accessed via `RHAPI.config` 

### All Properties and Methods

#### config.register_section(section):
Registers a custom data section and allows data to be stored and retrieved. Use during `initialize()`. No return value.
- `section` (string): name of section item is within

#### config.get_all:
_Read only_
Returns the entire current configuration set.

#### config.get(section, name, as_int=False):
Value of item in section with the provided name. Returns the option value.
- `section` (string): name of section item is within
- `name` (string): name of option to retrieve
- `as_int` _(optional)_ (boolean): Return value as integer instead of string

#### config.set(section, name, value):
	return self._racecontext.serverconfig.set_item(section, item, value)
Set value for the item with provided name in section. No return value.
- `section` (string): name of section item is within
- `name` (string): name of option to alter
- `value` (string): new value for option



## Sensors Interface

View data collected by environmental sensors such as temperature, voltage, and current.
These methods are accessed via `RHAPI.sensors` 

### All Properties and Methods

#### sensors.sensors_dict
_Read only_
All sensor names and data. Returns `dict` of `name`(string):`Sensor`.

#### sensors.sensor_names
_Read only_
List of available sensors. Returns `list[string]`.

#### sensors.sensor_objs
_Read only_
List of sensor data. Returns `list[Sensor]`.

#### sensors.sensor_obj(name)
Individual sensor data. Returns `Sensor`.
- `name` (string): Name of sensor to retrieve



## Server State

Information and functions relating to server state.
These methods are accessed via `RHAPI.server` 

### All Properties and Methods

#### server.enable_heartbeat_event(start_background_threads=True)
When enabled, each time the server heartbeat function runs a `Evt.HEARTBEAT` event will be triggered.
Background threads will be started (if not already running), unless 'False' is passed in for the
'start_background_threads' parameter. No return value.

#### server.info
_Read only_
Server information. Returns `dict`.

#### server.plugins
_Read only_
Currently loaded plugins. Returns `list[plugin]`.

#### server.program_start_epoch_time
_Read only_
Time this server was started, in epoch milliseconds. Returns `float`.

#### server.program_start_mtonic
_Read only_
Time this server was started, in monotonic seconds. Returns `float`.

#### server.mtonic_to_epoch_millis_offset
_Read only_
Conversion offset between monotonic seconds and epoch milliseconds. Returns `float`.

#### server.program_start_epoch_formatted
_Read only_
Time this server was started, in epoch milliseconds, displayed without decimals. Returns `string`.

#### server.program_start_time_formatted
_Read only_
Time this server was started, formatted for readability. Returns `string`.

#### server.monotonic_to_epoch_millis(secs)
Convert time value from server monotonic seconds to epoch milliseconds, using this server's conversion offset. Returns `float`.
- `secs` (int|float): time in monotonic seconds

#### server.epoch_millis_to_monotonic(ms)
Convert time value from epoch milliseconds to server monotonic seconds, using this server's conversion offset. Returns `float`.
- `ms` (int|float): time in epoch milliseconds

#### server.seat_color_defaults:
_Read only_
List of sensor data. Returns `list[Sensor]`.

#### server.program_dir:
_Read only_
System path to server instance. Returns `string`.

#### server.data_dir:
_Read only_
System path to user data directory. Returns `string`.


## Utilities

Helper functions and utilities for data handling. 
These methods are accessed via `RHAPI.utils` 

### All Properties and Methods

#### utils.format_time_to_str(millis, time_format=None):
Convert milliseconds converted to formatted time (00:00.000). Returns `string`.
- `time_format` _(optional)_ (string): Time format string, overriding user-specified format 

#### utils.format_split_time_to_str(millis, time_format=None):
Convert milliseconds to formatted time with leading zeros removed (0:00.000). Returns `string`.
- `time_format` _(optional)_ (string): Time format string, overriding user-specified format 

#### utils.format_phonetic_time_to_str(millis, time_format=None):
Convert milliseconds to formatted phonetic callout time (0 0.0). Returns `string`.
- `time_format` _(optional)_ (string): Time format string, overriding user-specified format 

#### utils.generate_unique_name(desired_name, other_names):
Generate unique name within a naming context. Returns `desired_name` if possible, otherwise adds an incremental token: "Name", "Name 2". Returns `string`.
- `desired_name` (string): desired name 
- `other_names` (list[string]): list of names to compare against and avoid 

#### utils.generate_unique_name_from_base(base_name, other_names):
Generate unique name within a naming context. Always adds an incremental token to `base_name`: "Name 1", "Name 2". Returns `string`.
- `base_name` (string): desired base name 
- `other_names` (list[string]): list of names to compare against and avoid 

#### utils.color_hsl_to_hexstring(h, s, l):
Convert HSL color values to a hexadecimal string. Returns `string`.
- `h` (int|float): hue component, from 0 to <360
- `s` (int|float): saturation component, from 0 to 100
- `l` (int|float): luminance component, from 0 to 100
    
#### utils.color_hexstring_to_int(hex_color):
Convert hexadecimal string color to packed int. Accepts strings with or without "#" prefix. Returns `int`.
- `hex_color` (string): hexadecimal color string to convert

#### utils.band_channel_frequencies
_Read only_
The known video channels and their frequencies, keyed by band and channel ("R1", "F4", ...) in lookup order. Returns `dict` of `string` to `int` (MHz).

#### utils.band_channel_for_frequency(frequency):
The band and channel of a frequency. Where several channels share a frequency, the first in `utils.band_channel_frequencies` order is used (5880 is "R7"). Returns `tuple` of (`string`, `int`), or (`None`, `None`) for a frequency that is not a known channel.
- `frequency` (int): frequency in MHz

#### utils.frequency_for_band_channel(band, channel):
The frequency of a band and channel. Returns `int` (MHz), or `None` if there is no such channel.
- `band` (string): band designation, such as "R"
- `channel` (int): channel number



## Filters

Alter the output of functions and processes at specified hooks.
These methods are accessed via `RHAPI.filters` 

For example, the `Flt.EMIT_PHONETIC_DATA` hook runs just before lap announcement data is sent to the frontend. Adding a filter to this hook allows the filter to alter the text that is read aloud.

### All Properties and Methods

#### filters.add(hook, name, fn, priority=200, with_context=False):
Add a new filter function to an existing hook. The filter will be run when the hook is triggered.
- `hook` (Flt|string): Hook to attach this filter to 
- `name` (string): Internal identifier for this filter
- `fn` (function): Function to run when the hook is triggered 
- `priority` _(optional)_ (int): Order in which this filter will run among all attached to this hook
- `with_context` _(optional)_ (boolean): if True, additional data (context) is passed to the function as an additional argument when run, if specified by the runner; if False, function will be run with no additional arguments

#### filters.remove(hook, name):
Remove a filter from a hook.
- `hook` (Flt|string): Hook from which filter to remove is attached
- `name` (string): Internal identifier of filter to remove

#### filters.run(hook, data, context=None):
Run filters attached to specified hook.
- `hook` (Flt|string): Hook on which filters will be called
- `data` (any): Data supplied to filters attached to hook
- `context` (any): additional data passed to filters as an argument

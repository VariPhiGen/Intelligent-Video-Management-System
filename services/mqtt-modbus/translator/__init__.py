"""mqtt-modbus — one coil, one topic, one process on the bus.

The VMS speaks only MQTT (services/camera-mgmt/backend/services/bridge). This
is the translator between that and a Modbus RTU relay board: it subscribes to
one command topic, writes one coil, and publishes the coil's state back on one
state topic. For a single siren that is the whole job, and Home Assistant would
be a second platform to administer for one coil write. When the site grows a
gate and meters, swap this for HA — the VMS side does not change; that is what
the driver port was for.

WHAT ARRIVES on the command topic is whatever the binding renders: the bare
command by default (`on` / `off`), or the operator's payload_template. This
accepts the bare word, 1/0, true/false, and a JSON object carrying `command`.
Anything else is logged and ignored — a relay must never guess.

WHAT IS PUBLISHED on the state topic is the bare state, retained, so the VMS's
subscriber fills peripherals.last_state with it and the wall shows the siren
as `on` only after the coil write was acknowledged by the board.

SAFETY, IN ORDER OF IMPORTANCE. A siren that sticks on is a real incident.
  1. Wire the siren normally-open and put a hardware watchdog or timer relay in
     series. Nothing in software substitutes for that. See README.md.
  2. --max-on-seconds (MODBUS_MAX_ON_S, default 60): the coil is written OFF
     this long after any ON, whether or not an `off` ever arrives. The VMS's
     own pulse follow-up (pending_actions) is the first line; this is the
     second, in a different process, against a different failure.
  3. The coil is written OFF on startup, on broker loss and on shutdown — if
     this process cannot hear the VMS, the siren is silent, not sounding.

--dry-run logs "would write coil N = ON" instead of touching a port, and
publishes state exactly as it would for real, so the whole chain — rule →
alert → MQTT → here → state → wall — can be run before a wire is connected.

Package layout (main.py at the service root is the entry point):

    modbus.py   the wire: CRC, the function-05 frame, the serial and dry-run buses
    coil.py     the translation: payload -> on/off, the coil owner and its watchdog
    broker.py   the MQTT session, the healthcheck heartbeat, the reconnect loop
    config.py   flags and environment
"""

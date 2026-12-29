# ESP32-C3 MicroPython receiver

This is a separate RocketColibri UDP receiver for an ESP32-C3. It creates a
Wi-Fi station connection and supports up to six direct servo PWM
outputs. The C3 has six hardware PWM channels, not eight. Video is not included;
the normal `tdc` telemetry message is sent with an empty telemetry list.

## Setup

1. Install a current official ESP32-C3 MicroPython firmware on the board.
2. Copy `config_example.py` to `config.py`. Set `WIFI_SSID` and a
   `WIFI_PASSWORD` of 8-63 printable ASCII characters. The default `SERVO_PINS` maps channels
   1-5 to GPIO0, GPIO1, GPIO3, GPIO4, and GPIO7, respectively, on a
   typical ESP32-C3 Super Mini. Check your board's pinout before wiring, since
   variants differ; adjust the tuple if necessary or remove trailing pins for
   fewer outputs. `config.py` is ignored by Git; do not commit your password.
   The defaults avoid GPIO2, GPIO8, and GPIO9 boot strapping pins, as well as
   USB and serial pins.
3. Copy `config.py`, `servo.py`, `connection_fsm.py`, `receiver.py`, `display.py`,
   `ssd1306.py`, `res/icon.mono`, and `main.py` to the board's
   filesystem using your preferred MicroPython tool, then reset it. The
   receiver starts automatically. Read the serial console for its DHCP address
   and errors; configure the existing controller to use that address and
   UDP port 30001.

## Async runtime and extensions

`main.py` uses MicroPython's built-in `asyncio` with separate tasks:

- `receive_commands`: reads the non-blocking UDP socket, yielding after every
  datagram and sleeping for 10 ms when no data is ready. `select.poll(0)` never
  blocks the event loop.
- `check_timeouts`: services the existing per-connection timers every 50 ms.
- `send_telemetry`: sends telemetry once per second.
- `update_display`: updates the optional OLED once per second.

Wi-Fi connection attempts also yield while waiting. The receiver and connection
FSM remain synchronous: each message or timeout is processed completely before
another task can change connection state. Reconnect, ownership, and fourth-tick
timeout behavior are unchanged.

To add a feature, define an `async` coroutine and register it in the `tasks` list
inside `main()`, before `await asyncio.gather(*tasks)`. For example, after defining
your `read_sensors(receiver)` coroutine:

```python
tasks.append(asyncio.create_task(read_sensors(receiver)))
```

Long-running coroutines must regularly `await`, for example with
`await asyncio.sleep_ms(100)`. Do not use `time.sleep_ms()` or long blocking I/O:
tasks share one cooperative event loop, and synchronous driver calls still
block other tasks while executing.

Unhandled task failures propagate to the caller. Shutdown, cancellation, and
Ctrl-C cancel and await the background tasks before closing the servos and socket
and disabling Wi-Fi. Expected telemetry send failures remain logged per client.

## Android connection

The receiver uses the address assigned by the configured Wi-Fi network; both
commands and telemetry use UDP 30001.
Use the **RocketColibri Wifi** widget/protocol, not the HobbyKing Wi-Fi protocol.
Set its receiver IP to the DHCP address printed on the serial console, port to
`30001`, and SSID/password to
match `config.py`. Saved models may have different connection settings.

Connect the phone to the same Wi-Fi network as the board. Modern Android versions may require connecting through system Wi-Fi
settings rather than the app's legacy Wi-Fi toggle. For manual connection,
disable **Autoconnect** in the connection settings, connect using system Wi-Fi
settings, then enable the app's Wi-Fi toggle to start UDP on the current network.
With Autoconnect disabled, that toggle stops/starts UDP without changing Wi-Fi
networks. Disable mobile data during the bench test if Android routes traffic
through cellular instead of the board's no-Internet network.
Wait for telemetry to put the app in observe mode, then enable **operate mode**:
Wi-Fi connection alone does not send servo commands. Assign a control widget to
channel 1-5 for the default GPIO mapping above and move it. Unassigned channels
are transmitted as zero; zero drives the configured minimum pulse, not an
output-disable command. The phone's command socket uses an ephemeral source
port, but telemetry is deliberately returned to the phone's port 30001.

The OLED should show `RC:1` once valid protocol messages arrive. If it stays
at zero, check the app's protocol, receiver IP, and connection settings.
After restarting the app, its first message with a restarted sequence number
removes the old session; the next `hello` identifies it again. A receiver reset
is not required.

The example configuration enables a 128x64 SH1106 OLED using I2C0, with SDA
on GPIO5 and SCL on GPIO6. It displays the RocketColibri icon and updates the
status approximately once per second: the receiver's IP address and `RC`, the
number of protocol clients that have not timed out. Connecting to Wi-Fi alone
does not register an RC client. A timed-out controller is excluded from the count
even though it retains control ownership for recovery. `res/icon.mono` is a
monochrome conversion of `res/icon.png`. Keep
both pins out of `SERVO_PINS` when the display is enabled. Set
`DISPLAY_ENABLED = False` to use the receiver without the OLED; existing
configurations without this setting remain display-disabled. The display
driver must provide `SH1106_I2C` as in the supplied `ssd1306.py`.

Use a suitable **separate regulated servo power supply** and connect its ground
to the ESP32 ground. Check that the servo accepts a 3.3 V control signal; do not
power servos from an ESP32 GPIO or the board's 3.3 V regulator.

## Operation and safety

Inputs are RocketColibri version 1 JSON `hello` and `cdc` messages.
`connection_fsm.py` ports the transitions and action order from
[`ConnectionFsm.c`](../ConnectionFsm.c):

| State | `hello` | `cdc` | Timeout | Invalid command |
| --- | --- | --- | --- | --- |
| Idle | Register; identified | Delete | Delete | Delete |
| Identified | Stay identified | Take control; active | Remove; delete | Remove; delete |
| Active | Release; identified | Stay active | Apply failsafe; failsafe | Remove; delete |
| Failsafe | Release; identified | Recover; active | Stay failsafe | Remove; delete |

Connections are keyed by IP, not source port. A `hello` identifies each client;
the first identified client to send `cdc` takes control. While control is held,
other clients' `cdc` messages only refresh their connection timers. A controlling
client returns to passive by sending `hello`, without moving the servos.
A timed-out active client retains ownership and can resume with a newer
sequence number or release ownership with `hello`. Unlike the C integration in
`Connection.c`, Python delivers recovery events to the owning FSM and clears
ownership when an invalid session is removed; it does not reproduce the C
system-state lockouts.

Sequences start above zero and must increase. A duplicate or restarted sequence,
or an invalid protocol header, removes that connection without moving the
servos. A reconnecting client must retry `hello` to register a fresh session;
another identified client may also take control after the removal.

Timeouts match the counter in `Connection.c`: each connection has a periodic
one-second timer, and accepted commands reset its counter without restarting the
timer's phase. Three callbacks increment the counter; the fourth fires the
timeout. This is roughly 3-4 seconds after the last accepted command (four
seconds for a new connection). Delayed polls coalesce missed ticks into one
callback, as with the C timerfd handler, so interpreter pauses can delay expiry.
Passive clients are removed on timeout.

Channel values 0-1000 map to 1000-2000 microseconds at 50 Hz by default;
adjust the limits in `config.py` for your servos. Up to eight protocol values
are accepted, but only configured outputs (at most six) are driven. Missing
channel values disable the corresponding outputs. Failsafe values sent in
`cdc.failsafe` are retained; initially each channel has no failsafe position.
Failsafe positions persist across control handovers, as in the C drivers;
a partial update replaces only the supplied positions.
On the active client's fourth timer callback without an accepted command,
the receiver applies those positions once and disables pulses on channels
without one. Neither `hello` nor session removal applies failsafe.
A board reset, power failure, interpreter
crash, or servo electronics may behave differently: disabling pulses is not a
guarantee that a servo or motor stops. Invalid messages and stale sequence
numbers do not refresh the timeout; stale sequences instead remove the session.
As in C, an unknown string command with a valid header advances the sequence
and refreshes the timer, without changing connection state. Python's existing
servo-value validation and six-output PWM mapping remain in place.
The Wi-Fi password does not authenticate
individual control messages from connected clients.

**Bench-test with actuators mechanically disconnected first.** Verify every
channel's direction and endpoints, failsafe positions, signal-loss behavior,
and recovery with your actual firmware and hardware. Do not use this as a
flight- or safety-critical receiver without independent hardware failsafes and
thorough testing. MicroPython and Wi-Fi can experience timing pauses.

Host-side protocol tests can be run from the repository root with
`python3 -m unittest discover -s esp32_micropython -p 'test_*.py'`.
They do not replace testing on an ESP32-C3.

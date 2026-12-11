# ESP32-C3 MicroPython receiver

This is a separate RocketColibri UDP receiver for an ESP32-C3. It creates a
password-protected Wi-Fi access point and supports up to six direct servo PWM
outputs. The C3 has six hardware PWM channels, not eight. Video is not included;
the normal `tdc` telemetry message is sent with an empty telemetry list.

## Setup

1. Install a current official ESP32-C3 MicroPython firmware on the board.
2. Copy `config_example.py` to `config.py`. Set a unique `AP_PASSWORD` of
   8-63 printable ASCII characters and specify the GPIO numbers in `SERVO_PINS` in channel
   order. `config.py` is ignored by Git; do not commit your password. Choose
   pins only after checking your particular board's schematic: some pins are
   used by flash, USB, boot strapping, or onboard components. No pins are
   selected by default.
3. Copy `config.py`, `servo.py`, `receiver.py`, and `main.py` to the board's
   filesystem using your preferred MicroPython tool, then reset it. The
   receiver starts automatically. Read the serial console for its AP address
   and errors; configure the existing controller to use that address and
   UDP port 30001.

Use a suitable **separate regulated servo power supply** and connect its ground
to the ESP32 ground. Check that the servo accepts a 3.3 V control signal; do not
power servos from an ESP32 GPIO or the board's 3.3 V regulator.

## Operation and safety

Inputs are RocketColibri version 1 JSON `hello` and `cdc` messages. A `hello`
identifies each client; the first identified client to send `cdc` takes control.
Other clients remain passive. A controlling client returns to passive by sending
`hello`. Like the original receiver, a timed-out active client retains ownership
and can resume with a newer sequence number; passive clients expire after three
seconds. Restart the receiver if a lost active client cannot return.

Channel values 0-1000 map to 1000-2000 microseconds at 50 Hz by default;
adjust the limits in `config.py` for your servos. Up to eight protocol values
are accepted, but only configured outputs (at most six) are driven. Missing
channel values disable the corresponding outputs. Failsafe values sent in
`cdc.failsafe` are retained; initially each channel has no failsafe position.
Failsafe positions are cleared when a different control session starts.
After three seconds without a valid message from the active client, or when
that client sends `hello`, the receiver applies those positions and disables
pulses on channels without one. A board reset, power failure, interpreter
crash, or servo electronics may behave differently: disabling pulses is not a
guarantee that a servo or motor stops. Invalid messages and stale sequence
numbers do not refresh the timeout. The Wi-Fi password does not authenticate
individual control messages from connected clients.

**Bench-test with actuators mechanically disconnected first.** Verify every
channel's direction and endpoints, failsafe positions, signal-loss behavior,
and recovery with your actual firmware and hardware. Do not use this as a
flight- or safety-critical receiver without independent hardware failsafes and
thorough testing. MicroPython and Wi-Fi can experience timing pauses.

Host-side protocol tests can be run from the repository root with
`python3 -m unittest discover -s esp32_micropython -p 'test_*.py'`.
They do not replace testing on an ESP32-C3.

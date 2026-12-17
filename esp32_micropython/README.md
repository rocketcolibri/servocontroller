# ESP32-C3 MicroPython receiver

This is a separate RocketColibri UDP receiver for an ESP32-C3. It creates a
password-protected Wi-Fi access point and supports up to six direct servo PWM
outputs. The C3 has six hardware PWM channels, not eight. Video is not included;
the normal `tdc` telemetry message is sent with an empty telemetry list.

## Setup

1. Install a current official ESP32-C3 MicroPython firmware on the board.
2. Copy `config_example.py` to `config.py`. Set a unique `AP_PASSWORD` of
   8-63 printable ASCII characters. The default `SERVO_PINS` maps channels
   1-5 to GPIO0, GPIO1, GPIO3, GPIO4, and GPIO7, respectively, on a
   typical ESP32-C3 Super Mini. Check your board's pinout before wiring, since
   variants differ; adjust the tuple if necessary or remove trailing pins for
   fewer outputs. `config.py` is ignored by Git; do not commit your password.
   The defaults avoid GPIO2, GPIO8, and GPIO9 boot strapping pins, as well as
   USB and serial pins.
3. Copy `config.py`, `servo.py`, `receiver.py`, `display.py`, `ssd1306.py`,
   `res/icon.mono`, and `main.py` to the board's
   filesystem using your preferred MicroPython tool, then reset it. The
   receiver starts automatically. Read the serial console for its AP address
   and errors; configure the existing controller to use that address and
   UDP port 30001.

## Android connection

The access point address is `192.168.200.1`, matching the Android app's default
RocketColibri Wi-Fi receiver address; both commands and telemetry use UDP 30001.
Use the **RocketColibri Wifi** widget/protocol, not the HobbyKing Wi-Fi protocol.
Set its receiver IP to `192.168.200.1`, port to `30001`, and SSID/password to
match `config.py`. Saved models may have different connection settings.

Connect the phone to the board's Wi-Fi (accept staying connected without
Internet). Modern Android versions may require connecting through system Wi-Fi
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

The OLED should show `WiFi:1` after association and `RC:1` once valid protocol
messages arrive. If only `WiFi` rises, check the app's protocol, receiver IP,
and connection settings. If the app is locked out after restarting it while
it owned control, reset the receiver to clear the retained control session.

The example configuration enables a 128x64 SH1106 OLED using I2C0, with SDA
on GPIO5 and SCL on GPIO6. It displays the RocketColibri icon and updates two
counts approximately once per second: `WiFi` is the number of stations connected
to the access point, and `RC` is the number of protocol clients that have sent
a valid message within the last three seconds. Connecting to Wi-Fi alone does
not register an RC client. A timed-out controller is excluded from the count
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

## Linux / Android emulator simulation

The simulator runs the real [receiver](receiver.py) and [servo mapping](servo.py)
on **Unix MicroPython**, replacing only GPIO/PWM with console output. No ESP32,
access point, OLED, or physical servos are needed. Board configuration and
Android production defaults are unchanged; `config.py` is not used. The Android
debug manifest declares the local-network permission needed by API 37 emulators.

### Prerequisites and launch

On Ubuntu, install the Unix interpreter with `sudo apt-get install micropython`.
An Android SDK with an emulator system image and an AVD is also required.
Android Studio is installed locally at `/opt/android-studio`; its Device Manager
can create/start an AVD. The existing SDK is at `$HOME/Android/Sdk`.

1. Start an emulator in Android Studio's Device Manager, or in a terminal:

   ```sh
   export ANDROID_HOME="$HOME/Android/Sdk"
   "$ANDROID_HOME/emulator/emulator" -list-avds
   "$ANDROID_HOME/emulator/emulator" -avd Medium_Phone
   ```

   Replace `Medium_Phone` if using another AVD. Wait for Android to finish booting.
   KVM access is recommended for usable performance on Linux.

2. Build and install the app from the sibling Android project:

   ```sh
   cd /path/to/RocketColibri/rocketcolibri
   export ANDROID_HOME="$HOME/Android/Sdk"
   export JAVA_HOME=/opt/android-studio/jbr
   ./gradlew --no-daemon -Porg.gradle.java.installations.paths="$JAVA_HOME" -Porg.gradle.java.installations.auto-detect=false assembleDebug
   "$ANDROID_HOME/platform-tools/adb" devices
   "$ANDROID_HOME/platform-tools/adb" -s emulator-5554 install -r app/build/outputs/apk/debug/app-debug.apk
   "$ANDROID_HOME/platform-tools/adb" -s emulator-5554 shell am start -n ch.hsr.rocketcolibri/.activity.DesktopActivity
   ```

   The explicit JDK selection avoids reusing a Gradle daemon running the
   VS Code Java extension's bundled JRE, which lacks `jlink`.
   APK installation is per AVD: another emulator (even if it also appears as
   `emulator-5554`) does not inherit the app. If the launcher reports that
   RocketColibri is not installed, repeat the install command for that emulator.

3. In a separate terminal, from this directory:

   ```sh
   bash simulate-android.sh emulator-5554
   ```

   Use the serial printed by `adb devices` if different. The script detects the
   emulator IPv4 address, grants the debug app's local-network permission on
   API 37+, adds UDP telemetry forwarding, and starts MicroPython.
   It does not start, stop, wipe, or reinstall an emulator. Ctrl+C stops the
   receiver, disables simulated outputs, and removes its forwarding rule.

### App settings and verification

Create a separate simulation model so hardware connection settings are retained.
Add/use a **RocketColibri Wifi** connection, set receiver IP **10.0.2.2** and
port **30001**, and disable **Autoconnect**. Do not select the HobbyKing protocol
or try to associate with the ESP32 SSID. Leave the emulator's normal network
enabled, then enable the app's Wi-Fi toggle. Wait for observe mode and enable
operate mode. Assign a slider/joystick to channel 1-5 and move it.

To edit an existing connection, open the bottom menu with its handle, enable
customization, close the menu, tap the connection widget, and select its edit
icon. **Automatic WPA connection** is the settings screen's Autoconnect switch.
Save with **OK**, then leave customization to access Wi-Fi/Operate controls.

The receiver prints JSON `pwm` events only when a pulse changes, with `gpio`,
`frequency_hz`, and `pulse_us`. Channels 1-5 map to GPIO0, GPIO1, GPIO3, GPIO4,
and GPIO7. Values 0/500/1000 produce pulses of 1000/1500/2000 us. A pulse of
zero means disabled, not channel value zero. Status lines report the number of
recent clients and the active controller IP.

To test signal loss, close/force-stop the app without first leaving operate mode:

```sh
"$HOME/Android/Sdk/platform-tools/adb" -s emulator-5554 shell am force-stop ch.hsr.rocketcolibri
```

After three seconds, `Control timeout` is printed and configured failsafe pulses
are applied; channels without a failsafe are disabled. Leaving operate mode
normally sends `hello` and applies failsafe immediately. Restart the simulator
between independent sessions: the real receiver retains ownership and sequence
numbers after a timeout, so a restarted app can otherwise be locked out.
Recheck the model's IP and Autoconnect after force-stopping: in testing, recent
model edits were not retained across an abrupt process stop.

### Networking and limits

```text
Android commands -> 10.0.2.2:30001 -> Linux 127.0.0.1:30001
Linux telemetry  -> 127.0.0.1:30002 -> emulator UDP redirect -> Android :30001
```

`adb forward`/`adb reverse` do not provide this UDP path. The launcher instead
uses the emulator console's `redir add udp:30002:30001`. Port 30002 avoids
colliding with the receiver's command listener. Both Linux ports must be free.
The listener is loopback-only; do not expose this unauthenticated simulator on
a LAN.

NAT hides the Android source IP. The simulator supplies the detected emulator
IP to the receiver so the unchanged Android app recognizes `activeip` as itself.
This intentionally supports **one emulator/controller**, not multi-client
ownership testing. If Android has multiple active IPv4 interfaces, verify the
IP selected by the script matches the app's first non-loopback interface.
For manual setup, add the UDP redirect and run
`micropython simulate.py EMULATOR_IPV4`; remove it afterward with
`adb -s emulator-5554 emu redir del udp:30002`.

If forwarding already exists (for example after a killed terminal), inspect
`adb -s emulator-5554 emu redir list` and remove only the stale `udp:30002` rule
before restarting. If no client appears, check the app IP/port, Autoconnect,
protocol, and Wi-Fi toggle. If observe mode works but control is locked out,
check the emulator IP and restart the simulator to clear old sessions.

On Android 17 / API 37, UDP to local addresses fails with `EPERM` unless
`ACCESS_LOCAL_NETWORK` is declared and granted. Install the **debug APK built
from this checkout** before running the launcher. Only the debug manifest
declares this permission; the launcher grants it with `adb shell pm grant`.
It does not disable Android's network protections globally. Release builds
still need a separate production permission-request flow for API 37 devices.
See [Android local network permission](https://developer.android.com/privacy-and-security/local-network-permission).

This tests UDP protocol handling, ownership, channel mapping, and timeout logic.
It does **not** simulate ESP32 timing, radio behavior, PWM electronics, OLED,
or real actuator safety. Always perform separate hardware tests.

The host-side unittest command above also runs a real Unix MicroPython
subprocess test on temporary UDP ports when `micropython` is installed (otherwise
that case is reported as skipped). It checks registration, controller identity,
control, failsafe pulse output, and shutdown.

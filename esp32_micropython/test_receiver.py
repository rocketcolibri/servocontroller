import json
import runpy
import shutil
import signal
import socket
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

from receiver import Receiver
import simulate


class FakeServos:
    def __init__(self):
        self.calls = []

    def set(self, positions):
        self.calls.append(list(positions))


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.servos = FakeServos()
        self.receiver = Receiver(self.servos, lambda now, previous: now - previous)

    def send(self, ip, command, sequence, now=0, **fields):
        message = {"v": 1, "cmd": command, "sequence": sequence, "user": ip}
        message.update(fields)
        self.receiver.handle(json.dumps(message), (ip, 12345), now)

    def test_control_failsafe_and_recovery(self):
        self.send("a", "cdc", 0, channels=[500])
        self.assertEqual(self.servos.calls, [])
        self.send("a", "hello", 0)
        self.send("a", "cdc", 1, channels=[0, 1000], failsafe=[200])
        self.assertEqual(self.servos.calls[-1], [0, 1000])
        self.receiver.expire(2999)
        self.assertEqual(len(self.servos.calls), 1)
        self.receiver.expire(3000)
        self.assertEqual(self.servos.calls[-1], [200, None, None, None, None, None])
        self.receiver.expire(4000)
        self.assertEqual(len(self.servos.calls), 2)
        self.send("a", "cdc", 2, now=4001, channels=[750])
        self.assertEqual(self.servos.calls[-1], [750])
        self.assertEqual(self.receiver.active, "a")

    def test_active_ownership_release_and_telemetry(self):
        self.send("a", "hello", 1)
        self.send("b", "hello", 1)
        self.send("a", "cdc", 2, channels=[100], failsafe=[400])
        self.send("b", "cdc", 2, channels=[900])
        self.assertEqual(self.servos.calls, [[100]])
        telemetry = json.loads(self.receiver.telemetry())
        self.assertEqual(telemetry["activeip"], {"user": "a", "ip": "a"})
        self.assertEqual(telemetry["passiveip"], [{"user": "b", "ip": "b"}])
        self.assertEqual(telemetry["telemetry"], [])
        self.send("a", "hello", 3)
        self.assertEqual(self.servos.calls[-1][0], 400)
        self.send("b", "cdc", 3, channels=[900])
        self.receiver.expire(3000)
        self.assertEqual(self.servos.calls[-1], [None] * 6)

    def test_invalid_messages_do_not_refresh_timeout_or_move(self):
        self.send("a", "hello", 1)
        self.send("a", "cdc", 2, channels=[500])
        self.send("a", "cdc", 2, now=2000, channels=[100])
        self.send("a", "cdc", 3, now=2000, channels=[1001])
        self.send("a", "cdc", 3, now=2000, channels=[100], failsafe=[True])
        self.receiver.handle(b"not json", ("a", 123), 2000)
        self.assertEqual(self.servos.calls, [[500]])
        self.receiver.expire(3000)
        self.assertEqual(self.servos.calls[-1], [None] * 6)

    def test_protocol_eight_channels_and_passive_expiry(self):
        self.send("a", "hello", 0)
        self.send("a", "cdc", 1, channels=list(range(8)))
        self.send("b", "hello", 0, now=500)
        self.receiver.expire(3500)
        self.assertNotIn("b", self.receiver.clients)
        self.assertIn("a", self.receiver.clients)

    def test_connected_count_excludes_timeouts_and_recovers(self):
        self.assertEqual(self.receiver.connected_count(0), 0)
        self.send("a", "hello", 0)
        self.send("a", "cdc", 1, channels=[500])
        self.send("b", "hello", 0, now=500)
        self.assertEqual(self.receiver.connected_count(2999), 2)
        self.receiver.expire(3000)
        self.assertEqual(self.receiver.connected_count(3000), 1)
        self.assertIn("a", self.receiver.clients)
        self.send("a", "cdc", 2, now=3001, channels=[500])
        self.assertEqual(self.receiver.connected_count(3001), 2)
        self.receiver.expire(3500)
        self.assertEqual(self.receiver.connected_count(3500), 1)


class ServoTests(unittest.TestCase):
    def test_android_commands_pwm_failsafe_disabling_and_cleanup(self):
        instances = []

        class FakePWM:
            def __init__(self, pin, freq, duty_u16):
                self.values = [("init", pin, freq, duty_u16)]
                instances.append(self)

            def duty_ns(self, value):
                self.values.append(("ns", value))

            def duty_u16(self, value):
                self.values.append(("duty", value))

            def deinit(self):
                self.values.append(("deinit",))

        machine = types.ModuleType("machine")
        machine.Pin = lambda pin: pin
        machine.PWM = FakePWM
        with patch.dict(sys.modules, {"machine": machine}):
            from servo import Servos

            servos = Servos((1, 2, 3), 1000, 2000)
            receiver = Receiver(servos, lambda now, previous: now - previous)
            address = ("192.168.200.2", 49152)
            receiver.handle(
                b'{"v":1,"cmd":"hello","sequence":0,"user":"user"}', address, 0)
            self.assertNotIn("activeip", json.loads(receiver.telemetry()))
            receiver.handle(
                b'{"v":1,"cmd":"cdc","sequence":1,"user":"user",'
                b'"channels":[0,500,1000,0,0,0,0,0],'
                b'"failsafe":[500,500,500,0,0,0,0,0]}', address, 20)
            self.assertEqual(instances[0].values[-1], ("ns", 1000000))
            self.assertEqual(instances[1].values[-1], ("ns", 1500000))
            self.assertEqual(instances[2].values[-1], ("ns", 2000000))
            self.assertEqual(json.loads(receiver.telemetry())["activeip"],
                             {"user": "user", "ip": "192.168.200.2"})
            receiver.expire(3020)
            self.assertTrue(all(pwm.values[-1] == ("ns", 1500000)
                                for pwm in instances))
            servos.set([None])
            self.assertTrue(all(pwm.values[-1] == ("duty", 0) for pwm in instances))
            servos.close()
            self.assertTrue(all(pwm.values[-1] == ("deinit",) for pwm in instances))
            with self.assertRaises(ValueError):
                Servos((), 1000, 2000)
            with self.assertRaises(ValueError):
                Servos((1, 1), 1000, 2000)


class SimulationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("micropython"), "Unix MicroPython is not installed")
    def test_unix_micropython_udp_control_timeout_and_shutdown(self):
        with (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reservation,
              socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as telemetry):
            reservation.bind(("127.0.0.1", 0))
            command_port = reservation.getsockname()[1]
            telemetry.bind(("127.0.0.1", 0))
            telemetry.settimeout(0.5)
            code = (
                "import simulate\n"
                "simulate.COMMAND_PORT = {}\n"
                "simulate.TELEMETRY_PORT = {}\n"
                "try:\n"
                "    simulate.run('10.0.2.15')\n"
                "except KeyboardInterrupt:\n"
                "    pass\n"
            ).format(command_port, telemetry.getsockname()[1])
            reservation.close()
            process = subprocess.Popen(
                ["micropython", "-c", code], cwd=Path(__file__).parent,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as command:
                    def send(name, sequence, **fields):
                        message = dict(v=1, cmd=name, sequence=sequence,
                                       user="simulation-test", **fields)
                        command.sendto(json.dumps(message).encode(),
                                       ("127.0.0.1", command_port))

                    for sequence in range(10):
                        send("hello", sequence)
                        try:
                            message = json.loads(telemetry.recv(1500))
                            break
                        except socket.timeout:
                            if process.poll() is not None:
                                self.fail(process.communicate()[0])
                    else:
                        self.fail("Unix MicroPython did not return telemetry")
                    identity = {"user": "simulation-test", "ip": "10.0.2.15"}
                    self.assertEqual(message["passiveip"], [identity])
                    telemetry.settimeout(2)
                    send("cdc", 10, channels=[0, 500, 1000],
                         failsafe=[250, 500, 750])
                    self.assertEqual(json.loads(telemetry.recv(1500))["activeip"],
                                     identity)
                    time.sleep(3.2)
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                try:
                    output = process.communicate(timeout=5)[0]
                except subprocess.TimeoutExpired:
                    process.kill()
                    output = process.communicate()[0]
                    self.fail("Unix MicroPython did not stop:\n" + output)
            self.assertEqual(process.returncode, 0, output)
            self.assertIn("Control timeout: 10.0.2.15", output)
            events = [json.loads(line) for line in output.splitlines()
                      if line.startswith("{")]
            pulses = [event["pulse_us"] for event in events
                      if event["event"] == "pwm" and event["gpio"] == 0]
            self.assertEqual(pulses, [0, 1000, 1250, 0])

    def test_real_servo_mapping_logs_changes_and_disables_on_cleanup(self):
        events = []
        with patch.dict(sys.modules, {"machine": simulate}):
            servo_module = runpy.run_path(str(Path(__file__).with_name("servo.py")))
        with patch("builtins.print", side_effect=lambda value: events.append(json.loads(value))):
            servos = servo_module["Servos"]((0, 1, 3), 1000, 2000)
            servos.set([0, 500, 1000])
            count = len(events)
            servos.set([0, 500, 1000])
            self.assertEqual(len(events), count)
            self.assertEqual([event["pulse_us"] for event in events[-3:]],
                             [1000, 1500, 2000])
            self.assertEqual([event["gpio"] for event in events[-3:]], [0, 1, 3])
            servos.close()
        self.assertEqual([event["pulse_us"] for event in events[-3:]], [0, 0, 0])
        self.assertTrue(all(event["frequency_hz"] == 50 for event in events))

    def test_unsupported_pwm_duty_fails_explicitly(self):
        with patch("builtins.print"):
            pwm = simulate.PWM(simulate.Pin(0), freq=50, duty_u16=0)
        with self.assertRaisesRegex(ValueError, "duty_u16"):
            pwm.duty_u16(100)


class DisplayTests(unittest.TestCase):
    def test_logo_and_status_are_displayed(self):
        events = []

        class FakeDisplay:
            def __init__(self, width, height, i2c):
                events.append(("display", width, height, i2c))

            def rotate(self, value):
                events.append(("rotate", value))

            def contrast(self, value):
                events.append(("contrast", value))

            def fill(self, value):
                events.append(("fill", value))

            def pixel(self, x, y, value):
                events.append(("pixel", x, y, value))

            def fill_rect(self, x, y, width, height, value):
                events.append(("fill_rect", x, y, width, height, value))

            def text(self, value, x, y, color):
                events.append(("text", value, x, y, color))

            def show(self):
                events.append(("show",))

        machine = types.SimpleNamespace(
            Pin=lambda pin: pin,
            I2C=lambda bus, **kwargs: (bus, kwargs),
        )
        modules = {"machine": machine,
                   "ssd1306": types.SimpleNamespace(SH1106_I2C=FakeDisplay)}
        bitmap = Path(__file__).with_name("res").joinpath("icon.mono").read_bytes()
        with patch.dict(sys.modules, modules):
            display = runpy.run_path(str(Path(__file__).with_name("display.py")))
            show_logo = display["show_logo"]
            with patch("builtins.open", mock_open(read_data=bitmap)):
                oled = show_logo((0, 1, 3, 4, 7))
            with self.assertRaisesRegex(ValueError, "GPIO5 and GPIO6"):
                show_logo((0, 6))
            with patch("builtins.open", mock_open(read_data=b"short")):
                with self.assertRaisesRegex(ValueError, "60x60"):
                    show_logo((0, 1))

        self.assertEqual(events[0], ("display", 128, 64,
                                     (0, {"scl": 6, "sda": 5, "freq": 400000})))
        self.assertEqual(events[1:4], [("rotate", 1), ("contrast", 255), ("fill", 0)])
        pixels = {(x, y) for kind, x, y, value in events[4:-1]
                  if kind == "pixel" and value == 1}
        expected = {(x, 2 + y) for y in range(60) for x in range(60)
                    if bitmap[y * 8 + x // 8] & (0x80 >> (x % 8))}
        self.assertTrue(expected)
        self.assertEqual(pixels, expected)
        self.assertEqual(events[-1], ("show",))
        display["show_status"](oled, 12, 3)
        display["show_status"](oled, 1, 0)
        self.assertEqual(events[-8:], [
            ("fill_rect", 64, 0, 64, 64, 0),
            ("text", "WiFi:12", 64, 16, 1),
            ("text", "RC:3", 64, 36, 1), ("show",),
            ("fill_rect", 64, 0, 64, 64, 0),
            ("text", "WiFi:1", 64, 16, 1),
            ("text", "RC:0", 64, 36, 1), ("show",),
        ])


class MainTests(unittest.TestCase):
    def test_receive_telemetry_timeout_and_cleanup(self):
        events = []
        packets = [
            (b'{"v":1,"cmd":"hello","user":"u","sequence":1}', ("1.2.3.4", 123)),
            (b'{"v":1,"cmd":"cdc","user":"u","sequence":2,"channels":[500]}',
             ("1.2.3.4", 123)),
        ]
        ticks = iter([0, 0, 0, 0, 0, 1000, 3000])
        stations = iter([[b"station"], [b"station", b"station2"], []])

        class FakeSocket:
            def bind(self, addr):
                events.append(("bind", addr))

            def recvfrom(self, size):
                return packets.pop(0)

            def sendto(self, payload, addr):
                events.append(("send", json.loads(payload), addr))

            def close(self):
                events.append(("close",))

        class FakePoll:
            def register(self, sock, flags):
                pass

            def poll(self, timeout):
                if packets:
                    return [True]
                if ("idle",) not in events:
                    events.append(("idle",))
                    return []
                if ("idle2",) not in events:
                    events.append(("idle2",))
                    return []
                raise KeyboardInterrupt

        class FakeAP:
            def active(self, state):
                events.append(("ap", state))

            def config(self, **kwargs):
                events.append(("config", kwargs))

            def ifconfig(self, settings=None):
                if settings is not None:
                    events.append(("ifconfig", settings))
                return ("192.168.200.1",)

            def status(self, name):
                if name != "stations":
                    raise AssertionError(name)
                return next(stations)

        class FakeHardware:
            def __init__(self, *args):
                pass

            def set(self, positions):
                events.append(("servo", list(positions)))

            def close(self):
                events.append(("servo_close",))

        modules = {
            "config": types.SimpleNamespace(AP_PASSWORD="some-pass", AP_SSID="test",
                                            SERVO_PINS=(1,), SERVO_MIN_US=1000,
                                            SERVO_MAX_US=2000, DISPLAY_ENABLED=True),
            "network": types.SimpleNamespace(WLAN=lambda _: FakeAP(), AP_IF=1,
                                             AUTH_WPA2_PSK=3),
            "select": types.SimpleNamespace(poll=FakePoll, POLLIN=1),
            "socket": types.SimpleNamespace(socket=lambda *args: FakeSocket(),
                                            AF_INET=1, SOCK_DGRAM=2),
            "time": types.SimpleNamespace(ticks_ms=lambda: next(ticks),
                                          ticks_diff=lambda a, b: a - b),
            "servo": types.SimpleNamespace(Servos=FakeHardware),
            "display": types.SimpleNamespace(
                show_logo=lambda pins: events.append(("logo", pins)) or "oled",
                show_status=lambda oled, wifi, clients:
                    events.append(("status", oled, wifi, clients))),
        }
        with patch.dict(sys.modules, modules):
            with self.assertRaises(KeyboardInterrupt):
                runpy.run_path(str(Path(__file__).with_name("main.py")))
        sent = [event for event in events if event[0] == "send"]
        self.assertEqual(sent[0][1]["activeip"], {"user": "u", "ip": "1.2.3.4"})
        self.assertEqual(sent[0][2], ("1.2.3.4", 30001))
        self.assertIn(("ifconfig", ("192.168.200.1", "255.255.255.0",
                                   "192.168.200.1", "192.168.200.1")), events)
        self.assertIn(("servo", [500]), events)
        self.assertIn(("servo", [None] * 6), events)
        self.assertIn(("servo_close",), events)
        self.assertIn(("ap", False), events)
        self.assertEqual(events[0], ("logo", (1,)))
        self.assertEqual([event for event in events if event[0] == "status"], [
            ("status", "oled", 1, 0),
            ("status", "oled", 2, 1),
            ("status", "oled", 0, 0),
        ])

    def test_display_disabled_does_not_query_stations(self):
        events = []

        class FakeAP:
            def active(self, state):
                events.append(("ap", state))

            def config(self, **kwargs):
                pass

            def ifconfig(self, settings=None):
                return ("192.168.200.1",)

        class FakeSocket:
            def bind(self, addr):
                pass

            def close(self):
                events.append(("close",))

        class FakePoll:
            def register(self, sock, flags):
                pass

            def poll(self, timeout):
                raise KeyboardInterrupt

        class FakeHardware:
            def __init__(self, *args):
                pass

            def close(self):
                events.append(("servo_close",))

        modules = {
            "config": types.SimpleNamespace(AP_PASSWORD="some-pass", AP_SSID="test",
                                            SERVO_PINS=(1,), SERVO_MIN_US=1000,
                                            SERVO_MAX_US=2000, DISPLAY_ENABLED=False),
            "network": types.SimpleNamespace(WLAN=lambda _: FakeAP(), AP_IF=1,
                                             AUTH_WPA2_PSK=3),
            "select": types.SimpleNamespace(poll=FakePoll, POLLIN=1),
            "socket": types.SimpleNamespace(socket=lambda *args: FakeSocket(),
                                            AF_INET=1, SOCK_DGRAM=2),
            "time": types.SimpleNamespace(ticks_ms=lambda: 0,
                                          ticks_diff=lambda a, b: a - b),
            "servo": types.SimpleNamespace(Servos=FakeHardware),
            "display": None,
        }
        with patch.dict(sys.modules, modules):
            with self.assertRaises(KeyboardInterrupt):
                runpy.run_path(str(Path(__file__).with_name("main.py")))
        self.assertIn(("servo_close",), events)
        self.assertIn(("close",), events)
        self.assertIn(("ap", False), events)


if __name__ == "__main__":
    unittest.main()

import json
import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

from receiver import Receiver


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


class ServoTests(unittest.TestCase):
    def test_pwm_conversion_disabling_and_cleanup(self):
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
            servos.set([0, 500, 1000])
            self.assertEqual(instances[0].values[-1], ("ns", 1000000))
            self.assertEqual(instances[1].values[-1], ("ns", 1500000))
            self.assertEqual(instances[2].values[-1], ("ns", 2000000))
            servos.set([None])
            self.assertTrue(all(pwm.values[-1] == ("duty", 0) for pwm in instances))
            servos.close()
            self.assertTrue(all(pwm.values[-1] == ("deinit",) for pwm in instances))
            with self.assertRaises(ValueError):
                Servos((), 1000, 2000)
            with self.assertRaises(ValueError):
                Servos((1, 1), 1000, 2000)


class DisplayTests(unittest.TestCase):
    def test_logo_is_centered_and_displayed(self):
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
            show_logo = runpy.run_path(str(Path(__file__).with_name("display.py")))["show_logo"]
            with patch("builtins.open", mock_open(read_data=bitmap)):
                show_logo((0, 1, 3, 4, 7))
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
        expected = {(34 + x, 2 + y) for y in range(60) for x in range(60)
                    if bitmap[y * 8 + x // 8] & (0x80 >> (x % 8))}
        self.assertTrue(expected)
        self.assertEqual(pixels, expected)
        self.assertEqual(events[-1], ("show",))


class MainTests(unittest.TestCase):
    def test_receive_telemetry_timeout_and_cleanup(self):
        events = []
        packets = [
            (b'{"v":1,"cmd":"hello","user":"u","sequence":1}', ("1.2.3.4", 123)),
            (b'{"v":1,"cmd":"cdc","user":"u","sequence":2,"channels":[500]}',
             ("1.2.3.4", 123)),
        ]
        ticks = iter([0, 0, 0, 0, 0, 1000, 3000])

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

            def ifconfig(self):
                return ("192.168.4.1",)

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
                show_logo=lambda pins: events.append(("logo", pins))),
        }
        with patch.dict(sys.modules, modules):
            with self.assertRaises(KeyboardInterrupt):
                runpy.run_path(str(Path(__file__).with_name("main.py")))
        sent = [event for event in events if event[0] == "send"]
        self.assertEqual(sent[0][1]["activeip"], {"user": "u", "ip": "1.2.3.4"})
        self.assertEqual(sent[0][2], ("1.2.3.4", 30001))
        self.assertIn(("servo", [500]), events)
        self.assertIn(("servo", [None] * 6), events)
        self.assertIn(("servo_close",), events)
        self.assertIn(("ap", False), events)
        self.assertEqual(events[0], ("logo", (1,)))


if __name__ == "__main__":
    unittest.main()

import asyncio
import json
import io
import runpy
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import mock_open, patch

from connection_fsm import ConnectionFsm
from receiver import Receiver


class ConnectionFsmTests(unittest.TestCase):
    def test_all_c_state_event_transitions_and_action_order(self):
        transitions = {
            "idle": {
                "hello": (["add"], "identified"),
                "cdc": (["delete"], "idle"),
                "timeout": (["delete"], "idle"),
                "invalid": (["delete"], "idle"),
            },
            "identified": {
                "hello": ([], "identified"),
                "cdc": (["activate"], "active"),
                "timeout": (["remove", "delete"], "identified"),
                "invalid": (["remove", "delete"], "identified"),
            },
            "active": {
                "hello": (["release"], "identified"),
                "cdc": ([], "active"),
                "timeout": (["failsafe"], "failsafe"),
                "invalid": (["remove", "delete"], "active"),
            },
            "failsafe": {
                "hello": (["release"], "identified"),
                "cdc": ([], "active"),
                "timeout": ([], "failsafe"),
                "invalid": (["remove", "delete"], "failsafe"),
            },
        }
        paths = {
            "idle": (),
            "identified": ("hello",),
            "active": ("hello", "cdc"),
            "failsafe": ("hello", "cdc", "timeout"),
        }
        for state, events in transitions.items():
            for event, (expected_actions, expected_state) in events.items():
                with self.subTest(state=state, event=event):
                    actions = []
                    connection = object()

                    def callback(name):
                        def record(fsm):
                            self.assertIs(fsm.connection, connection)
                            actions.append((name, fsm.state))
                        return record

                    fsm = ConnectionFsm(
                        connection, *(callback(name) for name in
                                      ("add", "activate", "release", "remove",
                                       "delete", "failsafe")))
                    for setup_event in paths[state]:
                        fsm.execute(setup_event)
                    actions.clear()
                    fsm.execute(event)
                    self.assertEqual(actions, [(name, state)
                                               for name in expected_actions])
                    self.assertEqual(fsm.state, expected_state)
                    self.assertEqual(fsm.deleted, "delete" in expected_actions)
                    if fsm.deleted:
                        with self.assertRaises(RuntimeError):
                            fsm.execute("hello")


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

    def test_restarted_sequence_removes_old_session_and_reconnects(self):
        self.send("a", "hello", 10)
        self.send("a", "cdc", 11, channels=[500], failsafe=[200])
        self.send("a", "hello", 1, now=100)
        self.assertNotIn("a", self.receiver.clients)
        self.assertIsNone(self.receiver.active)
        self.assertEqual(self.servos.calls, [[500]])
        self.send("a", "hello", 2, now=200, user="restarted")
        self.send("a", "cdc", 3, now=200, user="restarted", channels=[700])
        self.assertEqual(self.receiver.active, "a")
        self.assertEqual(self.servos.calls, [[500], [700]])

    def test_timeout_fires_on_fourth_timer_callback(self):
        self.send("a", "hello", 1, now=200)
        self.send("a", "cdc", 2, now=1100, channels=[500], failsafe=[200])
        for now in (1200, 2200, 3200, 4199):
            self.receiver.expire(now)
        self.assertEqual(self.servos.calls, [[500]])
        self.receiver.expire(4200)
        self.assertEqual(self.servos.calls[-1], [200, None, None, None, None, None])

    def test_hello_releases_without_moving_and_keeps_failsafe(self):
        self.send("a", "hello", 1)
        self.send("a", "cdc", 2, channels=[100], failsafe=[400])
        self.send("b", "hello", 1)
        self.send("a", "hello", 3)
        self.assertEqual(self.servos.calls, [[100]])
        self.assertIsNone(self.receiver.active)
        self.send("b", "cdc", 2, channels=[900])
        for now in (1000, 2000, 3000, 4000):
            self.receiver.expire(now)
        self.assertEqual(self.servos.calls[-1], [400, None, None, None, None, None])

    def test_control_failsafe_and_recovery(self):
        self.send("a", "cdc", 0, channels=[500])
        self.assertEqual(self.servos.calls, [])
        self.send("a", "hello", 1)
        self.send("a", "cdc", 2, channels=[0, 1000], failsafe=[200])
        self.assertEqual(self.servos.calls[-1], [0, 1000])
        for now in (1000, 2000, 3000, 3999):
            self.receiver.expire(now)
        self.assertEqual(len(self.servos.calls), 1)
        self.receiver.expire(4000)
        self.assertEqual(self.servos.calls[-1], [200, None, None, None, None, None])
        self.receiver.expire(5000)
        self.assertEqual(len(self.servos.calls), 2)
        self.send("a", "cdc", 3, now=5001, channels=[750])
        self.assertEqual(self.servos.calls[-1], [750])
        self.assertEqual(self.receiver.active, "a")
        self.assertEqual(self.receiver.clients["a"]["fsm"].state, "active")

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
        self.assertEqual(self.servos.calls, [[100]])
        self.send("b", "cdc", 3, channels=[900])
        for now in (1000, 2000, 3000, 4000):
            self.receiver.expire(now)
        self.assertEqual(self.servos.calls[-1], [400, None, None, None, None, None])

    def test_invalid_positions_and_malformed_json_do_not_refresh_timeout_or_move(self):
        self.send("a", "hello", 1)
        self.send("a", "cdc", 2, channels=[500])
        self.receiver.expire(1000)
        self.receiver.expire(2000)
        self.send("a", "cdc", 3, now=2000, channels=[1001])
        self.send("a", "cdc", 3, now=2000, channels=[100], failsafe=[True])
        self.receiver.handle(b"not json", ("a", 123), 2000)
        self.assertEqual(self.servos.calls, [[500]])
        self.receiver.expire(3000)
        self.receiver.expire(4000)
        self.assertEqual(self.servos.calls[-1], [None] * 6)

    def test_protocol_eight_channels_and_passive_expiry(self):
        self.send("a", "hello", 1)
        self.send("a", "cdc", 2, channels=list(range(8)))
        self.send("b", "hello", 1, now=500)
        for now in range(1000, 4501, 500):
            self.receiver.expire(now)
        self.assertNotIn("b", self.receiver.clients)
        self.assertIn("a", self.receiver.clients)

    def test_connected_count_excludes_timeouts_and_recovers(self):
        self.assertEqual(self.receiver.connected_count(0), 0)
        self.send("a", "hello", 1)
        self.send("a", "cdc", 2, channels=[500])
        self.send("b", "hello", 1, now=500)
        for now in range(1000, 4000, 500):
            self.receiver.expire(now)
        self.assertEqual(self.receiver.connected_count(3999), 2)
        self.assertEqual(self.receiver.connected_count(4000), 1)
        self.assertIn("a", self.receiver.clients)
        self.send("a", "cdc", 3, now=4001, channels=[500])
        self.assertEqual(self.receiver.connected_count(4001), 2)
        self.assertEqual(self.receiver.connected_count(4500), 1)

    def test_stale_cdc_and_invalid_headers_remove_connection(self):
        for fields in ({"sequence": 2}, {"v": 2}, {"cmd": None},
                       {"sequence": None}, {"user": None}):
            with self.subTest(fields=fields):
                self.setUp()
                self.send("a", "hello", 1)
                self.send("a", "cdc", 2, channels=[500])
                message = {"v": 1, "cmd": "cdc", "sequence": 3,
                           "user": "a", "channels": [700]}
                message.update(fields)
                self.receiver.handle(json.dumps(message), ("a", 12345), 500)
                self.assertEqual(self.receiver.clients, {})
                self.assertNotIn("activeip", json.loads(self.receiver.telemetry()))
                self.assertEqual(self.servos.calls, [[500]])
                self.send("b", "hello", 1)
                self.send("b", "cdc", 2, channels=[900])
                self.assertEqual(self.receiver.active, "b")

    def test_failsafe_owner_keeps_control_until_hello(self):
        self.send("a", "hello", 1)
        self.send("a", "cdc", 2, channels=[500], failsafe=[200])
        for now in (1000, 2000, 3000, 4000):
            self.receiver.expire(now)
        self.send("b", "hello", 1, now=4100)
        self.send("b", "cdc", 2, now=4100, channels=[900])
        self.assertEqual(self.receiver.active, "a")
        self.assertEqual(self.servos.calls[-1][0], 200)
        self.send("a", "hello", 3, now=4200)
        self.send("b", "cdc", 3, now=4200, channels=[900])
        self.assertEqual(self.receiver.active, "b")
        self.assertEqual(self.servos.calls[-1], [900])

    def test_timer_coalesces_delayed_polls_and_keeps_phase_when_reset(self):
        self.send("a", "hello", 1, now=100)
        self.receiver.expire(5100)
        self.assertIn("a", self.receiver.clients)
        self.assertEqual(self.receiver.clients["a"]["timeout"], 1)
        self.receiver.expire(6100)
        self.send("a", "hello", 2, now=7050)
        for now in (7100, 8100, 9100, 10099):
            self.receiver.expire(now)
        self.assertIn("a", self.receiver.clients)
        self.receiver.expire(10100)
        self.assertNotIn("a", self.receiver.clients)

    def test_timer_handles_ticks_wraparound(self):
        period = 1 << 16
        self.receiver = Receiver(
            self.servos, lambda now, old: (now - old + period // 2) % period
            - period // 2)
        self.send("a", "hello", 1, now=65000)
        self.send("a", "cdc", 2, now=65000, channels=[500])
        for elapsed in (1050, 2000, 3000, 3999):
            self.receiver.expire((65000 + elapsed) % period)
        self.assertEqual(self.servos.calls, [[500]])
        self.receiver.expire((65000 + 4000) % period)
        self.assertEqual(self.servos.calls[-1], [None] * 6)

    def test_unknown_command_refreshes_timer_without_changing_state(self):
        self.send("a", "hello", 1)
        for now in (1000, 2000, 3000):
            self.receiver.expire(now)
        self.send("a", "unknown", 2, now=3500)
        self.receiver.expire(4000)
        self.assertIn("a", self.receiver.clients)
        self.assertEqual(self.receiver.clients["a"]["fsm"].state, "identified")
        self.assertEqual(self.receiver.clients["a"]["sequence"], 2)

    def test_first_sequence_must_be_positive_and_source_port_can_change(self):
        self.send("a", "hello", 0)
        self.assertEqual(self.receiver.clients, {})
        self.send("a", "hello", 1)
        self.receiver.handle(
            b'{"v":1,"cmd":"cdc","sequence":2,"user":"a","channels":[600]}',
            ("a", 54321), 100)
        self.assertEqual(len(self.receiver.clients), 1)
        self.assertEqual(self.servos.calls, [[600]])

    def test_valid_commands_are_printed_to_repl(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.send("a", "hello", 4)
            self.send("a", "cdc", 5, channels=[100, 200], failsafe=[300])
            self.send("b", "hello", 6)
            self.send("b", "cdc", 7, channels=[400])
        self.assertIn(
            "Command received: hello from a sequence 4 user a port 12345",
            output.getvalue(),
        )
        self.assertIn(
            "Command received: cdc from a sequence 5 channels [100, 200] "
            "user a port 12345 failsafe [300] applied True",
            output.getvalue(),
        )
        self.assertIn(
            "Command received: cdc from b sequence 7 channels [400] "
            "user b port 12345 failsafe None applied False",
            output.getvalue(),
        )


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
                b'{"v":1,"cmd":"hello","sequence":1,"user":"user"}', address, 0)
            self.assertNotIn("activeip", json.loads(receiver.telemetry()))
            receiver.handle(
                b'{"v":1,"cmd":"cdc","sequence":2,"user":"user",'
                b'"channels":[0,500,1000,0,0,0,0,0],'
                b'"failsafe":[500,500,500,0,0,0,0,0]}', address, 20)
            self.assertEqual(instances[0].values[-1], ("ns", 1000000))
            self.assertEqual(instances[1].values[-1], ("ns", 1500000))
            self.assertEqual(instances[2].values[-1], ("ns", 2000000))
            self.assertEqual(json.loads(receiver.telemetry())["activeip"],
                             {"user": "user", "ip": "192.168.200.2"})
            for now in (1000, 2000, 3000, 4000):
                receiver.expire(now)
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
        display["show_status"](oled, "192.168.10.42", 3)
        display["show_status"](oled, "10.0.0.8", 0)
        self.assertEqual(events[-12:], [
            ("fill_rect", 64, 0, 64, 64, 0),
            ("text", "RC:3", 64, 4, 1),
            ("text", "IP:", 64, 20, 1),
            ("text", "192.168.", 64, 36, 1),
            ("text", "10.42", 64, 52, 1), ("show",),
            ("fill_rect", 64, 0, 64, 64, 0),
            ("text", "RC:0", 64, 4, 1),
            ("text", "IP:", 64, 20, 1),
            ("text", "10.0.", 64, 36, 1),
            ("text", "0.8", 64, 52, 1), ("show",),
        ])


class MainTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.packets = []
        self.now = 0
        self.sleepers = []
        self.connected = True
        self.poll_error = None
        self.display_error = False
        self.send_failures = set()
        self.flood = False
        self.flood_sequence = 0
        self.main_task = None
        test = self

        class FakeSocket:
            def setblocking(self, value):
                test.events.append(("blocking", value))

            def bind(self, addr):
                test.events.append(("bind", addr))

            def recvfrom(self, size):
                test.assertEqual(size, 1501)
                if test.packets:
                    return test.packets.pop(0)
                test.flood_sequence += 1
                message = {"v": 1, "cmd": "hello", "user": "observer",
                           "sequence": test.flood_sequence}
                return json.dumps(message), ("5.6.7.8", 123)

            def sendto(self, payload, addr):
                if addr[0] in test.send_failures:
                    raise OSError("network unreachable")
                test.events.append(("send", json.loads(payload), addr))

            def close(self):
                test.events.append(("close",))

        class FakePoll:
            def register(self, sock, flags):
                pass

            def poll(self, timeout):
                test.assertEqual(timeout, 0)
                if test.poll_error is not None:
                    raise test.poll_error
                return [True] if test.packets or test.flood else []

            def unregister(self, sock):
                test.events.append(("unregister",))

        class FakeWLAN:
            def active(self, state):
                test.events.append(("wlan", state))

            def connect(self, ssid, password):
                test.events.append(("connect", ssid, password))

            def isconnected(self):
                return test.connected

            def ifconfig(self):
                return ("192.168.1.50",)

        class FakeHardware:
            def __init__(self, *args):
                pass

            def set(self, positions):
                test.events.append(("servo", list(positions)))

            def close(self):
                test.events.append(("servo_close",))

        def show_status(oled, address, clients):
            if self.display_error:
                raise RuntimeError("display failed")
            self.events.append(("status", oled, address, clients))

        modules = {
            "config": types.SimpleNamespace(WIFI_PASSWORD="some-pass", WIFI_SSID="test",
                                            SERVO_PINS=(1,), SERVO_MIN_US=1000,
                                            SERVO_MAX_US=2000, DISPLAY_ENABLED=True),
            "network": types.SimpleNamespace(WLAN=lambda _: FakeWLAN(), STA_IF=1),
            "select": types.SimpleNamespace(poll=FakePoll, POLLIN=1),
            "socket": types.SimpleNamespace(socket=lambda *args: FakeSocket(),
                                            AF_INET=1, SOCK_DGRAM=2),
            "time": types.SimpleNamespace(ticks_ms=lambda: self.now,
                                          ticks_diff=lambda a, b: a - b),
            "servo": types.SimpleNamespace(Servos=FakeHardware),
            "display": types.SimpleNamespace(
                show_logo=lambda pins: self.events.append(("logo", pins)) or "oled",
                show_status=show_status),
        }
        for patcher in (patch.dict(sys.modules, modules),
                        patch.object(asyncio, "sleep_ms", self.sleep_ms, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        runtime = runpy.run_path(str(Path(__file__).with_name("main.py")),
                                run_name="test_main")
        self.runtime = runtime["main"].__globals__

    async def asyncTearDown(self):
        if self.main_task is not None:
            self.main_task.cancel()
            await asyncio.gather(self.main_task, return_exceptions=True)

    async def sleep_ms(self, milliseconds):
        if milliseconds == 0:
            await asyncio.sleep(0)
            return
        future = asyncio.get_running_loop().create_future()
        waiter = (self.now + milliseconds, future)
        self.sleepers.append(waiter)
        try:
            await future
        finally:
            self.sleepers.remove(waiter)

    async def flush(self):
        for _ in range(10):
            await asyncio.sleep(0)

    async def advance(self, milliseconds):
        self.now += milliseconds
        for deadline, future in list(self.sleepers):
            if deadline <= self.now and not future.done():
                future.set_result(None)
        await self.flush()

    async def start_main(self):
        self.main_task = asyncio.create_task(self.runtime["main"]())
        await self.flush()

    async def stop_main(self):
        self.main_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.main_task

    def control_packets(self):
        return [
            (b'{"v":1,"cmd":"hello","user":"u","sequence":1}', ("1.2.3.4", 123)),
            (b'{"v":1,"cmd":"cdc","user":"u","sequence":2,"channels":[500]}',
             ("1.2.3.4", 123)),
        ]

    async def test_receive_telemetry_timeout_and_cleanup(self):
        self.connected = False
        self.packets = [(b"x" * 1501, ("1.2.3.4", 123))] + self.control_packets()
        output = io.StringIO()
        with redirect_stdout(output):
            await self.start_main()
            self.assertIn(("connect", "test", "some-pass"), self.events)
            self.connected = True
            await self.advance(200)
            for _ in range(4):
                await self.advance(1000)
            await self.stop_main()
        self.assertIn("Oversized datagram from 1.2.3.4", output.getvalue())
        sent = [event for event in self.events if event[0] == "send"]
        self.assertEqual(len(sent), 4)
        self.assertEqual(sent[0][1]["activeip"], {"user": "u", "ip": "1.2.3.4"})
        self.assertEqual(sent[0][2], ("1.2.3.4", 30001))
        self.assertIn(("blocking", False), self.events)
        self.assertEqual([event for event in self.events if event[0] == "servo"],
                         [("servo", [500]), ("servo", [None] * 6)])
        self.assertEqual(self.events[0], ("logo", (1,)))
        self.assertEqual([event[-1] for event in self.events if event[0] == "status"],
                         [0, 1, 1, 1, 0])
        self.assertEqual(self.events[-4:], [
            ("unregister",), ("servo_close",), ("close",), ("wlan", False)])
        stopped_events = list(self.events)
        await self.advance(1000)
        self.assertEqual(self.events, stopped_events)
        self.assertEqual(self.sleepers, [])

    async def test_display_disabled_does_not_import_display(self):
        self.runtime["config"].DISPLAY_ENABLED = False
        with patch.dict(sys.modules, {"display": None}):
            await self.start_main()
            await self.advance(1000)
            await self.stop_main()
        self.assertFalse(any(event[0] in ("logo", "status") for event in self.events))
        self.assertIn(("servo_close",), self.events)
        self.assertIn(("close",), self.events)
        self.assertIn(("wlan", False), self.events)

    async def test_continuous_udp_yields_to_timeouts_and_telemetry(self):
        self.packets = self.control_packets()
        self.flood = True
        with redirect_stdout(io.StringIO()):
            await self.start_main()
            for _ in range(4):
                await self.advance(1000)
            await self.stop_main()
        self.assertGreater(self.flood_sequence, 4)
        self.assertIn(("servo", [None] * 6), self.events)
        sent = [event for event in self.events if event[0] == "send"]
        self.assertEqual(len(sent), 8)
        self.assertTrue(all(event[1]["activeip"]["ip"] == "1.2.3.4" for event in sent))

    async def test_background_failure_propagates_and_cancels_other_tasks(self):
        await self.start_main()
        self.display_error = True
        with redirect_stdout(io.StringIO()) as output:
            await self.advance(1000)
            with self.assertRaisesRegex(RuntimeError, "display failed"):
                await self.main_task
        self.assertIn("Background task failed: display failed", output.getvalue())
        self.assertEqual(self.events[-3:], [
            ("servo_close",), ("close",), ("wlan", False)])
        stopped_events = list(self.events)
        await self.advance(1000)
        self.assertEqual(self.events, stopped_events)
        self.assertEqual(self.sleepers, [])

    async def test_receive_failure_propagates_and_cleans_up(self):
        self.poll_error = OSError("receive failed")
        with redirect_stdout(io.StringIO()):
            await self.start_main()
            with self.assertRaisesRegex(OSError, "receive failed"):
                await self.main_task
        self.assertIn(("unregister",), self.events)
        self.assertIn(("close",), self.events)
        self.assertEqual(self.sleepers, [])

    async def test_telemetry_send_error_does_not_stop_other_clients(self):
        self.packets = self.control_packets() + [
            (b'{"v":1,"cmd":"hello","user":"observer","sequence":1}', ("5.6.7.8", 123))]
        self.send_failures.add("1.2.3.4")
        with redirect_stdout(io.StringIO()) as output:
            await self.start_main()
            await self.advance(1000)
            await self.stop_main()
        self.assertIn("Telemetry send failed to 1.2.3.4", output.getvalue())
        sent = [event for event in self.events if event[0] == "send"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][2], ("5.6.7.8", 30001))

    async def test_wifi_retry_yields_and_cancellation_releases_resources(self):
        self.connected = False
        progress = []

        async def additional_feature():
            await asyncio.sleep_ms(1000)
            progress.append("ran while connecting")

        with redirect_stdout(io.StringIO()) as output:
            await self.start_main()
            feature_task = asyncio.create_task(additional_feature())
            try:
                await self.flush()
                await self.advance(1000)
                self.assertEqual(progress, ["ran while connecting"])
                await self.advance(19000)
                self.assertEqual(self.events.count(("connect", "test", "some-pass")), 2)
                await self.stop_main()
            finally:
                feature_task.cancel()
                await asyncio.gather(feature_task, return_exceptions=True)
        self.assertIn("Wi-Fi connection timed out; retrying", output.getvalue())
        self.assertIn(("servo_close",), self.events)
        self.assertIn(("wlan", False), self.events)
        self.assertNotIn(("bind", ("0.0.0.0", 30001)), self.events)
        self.assertEqual(self.sleepers, [])


class MainEntrypointTests(unittest.TestCase):
    def test_scheduler_interrupt_cancels_main_and_drains_cleanup(self):
        modules = {
            "network": types.SimpleNamespace(),
            "config": types.SimpleNamespace(),
            "servo": types.SimpleNamespace(Servos=None),
        }
        with patch.dict(sys.modules, modules):
            runtime = runpy.run_path(str(Path(__file__).with_name("main.py")),
                                    run_name="test_main")
        runtime = runtime["run"].__globals__
        loop = asyncio.new_event_loop()
        events = []

        def interrupt():
            raise KeyboardInterrupt

        async def managed_main():
            try:
                loop.call_soon(interrupt)
                await asyncio.sleep(3600)
            finally:
                await asyncio.sleep(0)
                events.append("cleaned")

        runtime["main"] = managed_main
        try:
            with patch.object(asyncio, "get_event_loop", return_value=loop), \
                    patch.object(asyncio, "new_event_loop") as reset_loop:
                with self.assertRaises(KeyboardInterrupt):
                    runtime["run"]()
                reset_loop.assert_called_once_with()
            self.assertEqual(events, ["cleaned"])
            self.assertEqual(asyncio.all_tasks(loop), set())
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main()

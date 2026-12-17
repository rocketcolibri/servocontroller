"""Single-emulator receiver using Unix MicroPython and simulated PWM."""

import json
import select
import socket
import sys
import time

from receiver import Receiver


COMMAND_PORT = 30001
TELEMETRY_PORT = 30002
SERVO_PINS = (0, 1, 3, 4, 7)


class Pin:
    def __init__(self, number):
        self.number = number


class PWM:
    def __init__(self, pin, freq, duty_u16):
        self.pin = pin
        self.frequency = freq
        self.pulse_ns = None
        self.duty_u16(duty_u16)

    def duty_u16(self, value):
        if value != 0:
            raise ValueError("simulation only supports duty_u16(0)")
        self.duty_ns(0)

    def duty_ns(self, value):
        if value != self.pulse_ns:
            self.pulse_ns = value
            print(json.dumps({"event": "pwm", "gpio": self.pin.number,
                              "frequency_hz": self.frequency,
                              "pulse_us": value // 1000}))

    def deinit(self):
        self.duty_u16(0)


class Machine:
    Pin = Pin
    PWM = PWM


def run(emulator_ip):
    # Only this entry point substitutes machine; board startup stays untouched.
    sys.modules["machine"] = Machine
    from servo import Servos

    servos = Servos(SERVO_PINS, 1000, 2000)
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # The Unix port uses native sockaddr buffers, unlike ESP32 tuples.
        bind_address = socket.getaddrinfo(
            "127.0.0.1", COMMAND_PORT, socket.AF_INET, socket.SOCK_DGRAM)[0][-1]
        telemetry_address = socket.getaddrinfo(
            "127.0.0.1", TELEMETRY_PORT, socket.AF_INET, socket.SOCK_DGRAM)[0][-1]
        sock.bind(bind_address)
        poll = select.poll()
        poll.register(sock, select.POLLIN)
        receiver = Receiver(servos, time.ticks_diff)
        last_telemetry = time.ticks_ms()
        print("Simulation: 127.0.0.1:30001, telemetry via 127.0.0.1:30002")
        print("Emulated controller:", emulator_ip)
        while True:
            if poll.poll(50):
                data, _ = sock.recvfrom(1501)
                if len(data) > 1500:
                    print("Oversized datagram from simulated controller")
                else:
                    # The emulator's NAT hides the IP used by Android to
                    # recognize ownership in activeip telemetry.
                    receiver.handle(data, (emulator_ip, 0), time.ticks_ms())

            now = time.ticks_ms()
            receiver.expire(now)
            if time.ticks_diff(now, last_telemetry) >= 1000:
                last_telemetry = now
                print(json.dumps({"event": "status",
                                  "clients": receiver.connected_count(now),
                                  "active": receiver.active}))
                if receiver.clients:
                    payload = receiver.telemetry().encode("utf-8")
                    sock.sendto(payload, telemetry_address)
    finally:
        servos.close()
        if sock is not None:
            sock.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: micropython simulate.py EMULATOR_IPV4")
    parts = sys.argv[1].split(".")
    if (len(parts) != 4
            or any(not part.isdigit() or not 0 <= int(part) <= 255
                   for part in parts)):
        raise ValueError("EMULATOR_IPV4 must be the Android emulator's IPv4 address")
    try:
        run(sys.argv[1])
    except KeyboardInterrupt:
        print("Simulation stopped")

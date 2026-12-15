import network
import select
import socket
import time

import config
from receiver import Receiver
from servo import Servos


PORT = 30001


def main():
    password = config.AP_PASSWORD.encode("utf-8")
    if not 8 <= len(password) <= 63 or any(c < 32 or c > 126 for c in password):
        raise ValueError("set AP_PASSWORD in config.py to 8-63 printable ASCII characters")

    oled = None
    if getattr(config, "DISPLAY_ENABLED", False):
        from display import show_logo, show_status
        oled = show_logo(config.SERVO_PINS)

    servos = Servos(config.SERVO_PINS, config.SERVO_MIN_US, config.SERVO_MAX_US)
    sock = None
    ap = None
    try:
        ap = network.WLAN(network.AP_IF)
        ap.active(True)
        ap.config(essid=config.AP_SSID, password=config.AP_PASSWORD,
                  authmode=network.AUTH_WPA2_PSK)
        ap.ifconfig(("192.168.200.1", "255.255.255.0",
                     "192.168.200.1", "192.168.200.1"))
        print("Access point:", config.AP_SSID, ap.ifconfig()[0])

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("0.0.0.0", PORT))
        poll = select.poll()
        poll.register(sock, select.POLLIN)
        receiver = Receiver(servos, time.ticks_diff)
        last_telemetry = time.ticks_ms()
        if oled is not None:
            show_status(oled, len(ap.status("stations")), 0)
        while True:
            if poll.poll(50):
                data, address = sock.recvfrom(1501)
                if len(data) > 1500:
                    print("Oversized datagram from", address[0])
                else:
                    receiver.handle(data, address, time.ticks_ms())

            now = time.ticks_ms()
            receiver.expire(now)
            if time.ticks_diff(now, last_telemetry) >= 1000:
                last_telemetry = now
                if oled is not None:
                    show_status(oled, len(ap.status("stations")),
                                receiver.connected_count(now))
                payload = receiver.telemetry().encode("utf-8")
                for ip in receiver.clients:
                    try:
                        sock.sendto(payload, (ip, PORT))
                    except OSError as exc:
                        print("Telemetry send failed to", ip, exc)
    finally:
        servos.close()
        if sock is not None:
            sock.close()
        if ap is not None:
            ap.active(False)


main()

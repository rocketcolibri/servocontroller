import asyncio
import network
import select
import socket
import time

import config
from receiver import Receiver
from servo import Servos


PORT = 30001
WIFI_CONNECT_TIMEOUT_MS = 20000


async def receive_commands(sock, receiver):
    poll = select.poll()
    poll.register(sock, select.POLLIN)
    try:
        while True:
            ready = poll.poll(0)
            if ready:
                data, address = sock.recvfrom(1501)
                if len(data) > 1500:
                    print("Oversized datagram from", address[0])
                else:
                    receiver.handle(data, address, time.ticks_ms())
            await asyncio.sleep_ms(0 if ready else 10)
    finally:
        poll.unregister(sock)


async def check_timeouts(receiver):
    while True:
        receiver.expire(time.ticks_ms())
        await asyncio.sleep_ms(50)


async def send_telemetry(sock, receiver):
    while True:
        await asyncio.sleep_ms(1000)
        payload = receiver.telemetry().encode("utf-8")
        for ip in receiver.clients:
            try:
                sock.sendto(payload, (ip, PORT))
                print("Telemetry sent to", ip, PORT)
            except OSError as exc:
                print("Telemetry send failed to", ip, exc)


async def update_display(oled, ip_address, receiver):
    from display import show_status

    while True:
        await asyncio.sleep_ms(1000)
        show_status(oled, ip_address, receiver.connected_count(time.ticks_ms()))


async def main():
    wifi_ssid = getattr(config, "WIFI_SSID", "")
    wifi_password = getattr(config, "WIFI_PASSWORD", "")
    if not wifi_ssid or not wifi_password:
        raise ValueError("upload the updated config.py with WIFI_SSID and WIFI_PASSWORD")
    password = wifi_password.encode("utf-8")
    if not 8 <= len(password) <= 63 or any(c < 32 or c > 126 for c in password):
        raise ValueError("set WIFI_PASSWORD in config.py to 8-63 printable ASCII characters")

    oled = None
    if getattr(config, "DISPLAY_ENABLED", False):
        from display import show_logo, show_status
        oled = show_logo(config.SERVO_PINS)

    servos = Servos(config.SERVO_PINS, config.SERVO_MIN_US, config.SERVO_MAX_US)
    sock = None
    wlan = None
    tasks = []
    try:
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        while not wlan.isconnected():
            print("Connecting to Wi-Fi:", wifi_ssid)
            wlan.connect(wifi_ssid, wifi_password)
            started = time.ticks_ms()
            while (not wlan.isconnected()
                   and time.ticks_diff(time.ticks_ms(), started)
                   < WIFI_CONNECT_TIMEOUT_MS):
                await asyncio.sleep_ms(200)
            if not wlan.isconnected():
                print("Wi-Fi connection timed out; retrying")
        ip_address = wlan.ifconfig()[0]
        print("Connected to Wi-Fi:", wifi_ssid)
        print("IP address:", ip_address)

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        sock.bind(("0.0.0.0", PORT))
        receiver = Receiver(servos, time.ticks_diff)
        if oled is not None:
            show_status(oled, ip_address, 0)
        tasks.append(asyncio.create_task(receive_commands(sock, receiver)))
        tasks.append(asyncio.create_task(check_timeouts(receiver)))
        tasks.append(asyncio.create_task(send_telemetry(sock, receiver)))
        if oled is not None:
            tasks.append(asyncio.create_task(update_display(oled, ip_address, receiver)))
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if (isinstance(result, BaseException)
                        and not isinstance(result, asyncio.CancelledError)):
                    print("Background task failed:", result)
        finally:
            servos.close()
            if sock is not None:
                sock.close()
            if wlan is not None:
                wlan.active(False)


def run():
    loop = asyncio.get_event_loop()
    task = loop.create_task(main())
    try:
        loop.run_until_complete(task)
    except KeyboardInterrupt:
        # MicroPython can interrupt the scheduler without cancelling main().
        task.cancel()
        try:
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            pass
        raise
    finally:
        asyncio.new_event_loop()


if __name__ == "__main__":
    run()

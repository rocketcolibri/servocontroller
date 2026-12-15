import json


TIMEOUT_MS = 3000
MAX_CLIENTS = 8
MAX_PROTOCOL_CHANNELS = 8


class Receiver:
    def __init__(self, servos, ticks_diff):
        self.servos = servos
        self.ticks_diff = ticks_diff
        self.clients = {}
        self.active = None
        self.failsafe = [None] * 6
        self.telemetry_sequence = 0

    def handle(self, data, address, now):
        try:
            message = json.loads(data)
        except ValueError as exc:
            print("Invalid JSON:", exc)
            return
        if not isinstance(message, dict):
            print("Invalid message: expected object")
            return
        command = message.get("cmd")
        sequence = message.get("sequence")
        user = message.get("user")
        if (message.get("v") != 1 or command not in ("hello", "cdc")
                or not isinstance(user, str) or not user
                or type(sequence) is not int or sequence < 0):
            print("Invalid message header from", address[0])
            return

        ip = address[0]
        client = self.clients.get(ip)
        if client is None:
            if command != "hello" or len(self.clients) >= MAX_CLIENTS:
                print("Client must send hello first or client limit reached:", ip)
                return
            client = {"user": user, "sequence": -1, "last": now, "state": "identified"}
            self.clients[ip] = client
        if client["user"] != user or sequence <= client["sequence"]:
            print("Invalid user or sequence from", ip)
            return

        if command == "cdc":
            channels = self._positions(message.get("channels"), required=True)
            failsafe = self._positions(message.get("failsafe"), required=False)
            if channels is None or failsafe is False:
                print("Invalid servo positions from", ip)
                return
            if self.active is None:
                self.active = ip
                self.failsafe = [None] * 6
            if self.active == ip:
                self.servos.set(channels)
                if failsafe is not None:
                    for i, position in enumerate(failsafe[:6]):
                        self.failsafe[i] = position
                client["state"] = "active"
        elif self.active == ip:
            self.servos.set(self.failsafe)
            self.active = None
            client["state"] = "identified"

        client["sequence"] = sequence
        client["last"] = now

    @staticmethod
    def _positions(value, required):
        if value is None:
            return None
        if not isinstance(value, list) or len(value) > MAX_PROTOCOL_CHANNELS:
            return None if required else False
        for position in value:
            if type(position) is not int or not 0 <= position <= 1000:
                return None if required else False
        return value

    def expire(self, now):
        for ip in list(self.clients):
            client = self.clients[ip]
            if self.ticks_diff(now, client["last"]) >= TIMEOUT_MS:
                if ip == self.active:
                    if client["state"] != "failsafe":
                        self.servos.set(self.failsafe)
                        client["state"] = "failsafe"
                        print("Control timeout:", ip)
                else:
                    del self.clients[ip]

    def connected_count(self, now):
        return sum(1 for client in self.clients.values()
                   if self.ticks_diff(now, client["last"]) < TIMEOUT_MS)

    def telemetry(self):
        active = self.clients.get(self.active)
        message = {
            "v": 1,
            "cmd": "tdc",
            "sequence": self.telemetry_sequence,
            "passiveip": [
                {"user": client["user"], "ip": ip}
                for ip, client in self.clients.items() if ip != self.active
            ],
            "telemetry": [],
        }
        if active is not None:
            message["activeip"] = {"user": active["user"], "ip": self.active}
        self.telemetry_sequence += 1
        return json.dumps(message)

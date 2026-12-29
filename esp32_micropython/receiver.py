import json

from connection_fsm import ConnectionFsm


TIMER_INTERVAL_MS = 1000
MAX_TIMEOUT_TIME = 3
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
        ip = address[0]
        client = self.clients.get(ip)
        try:
            message = json.loads(data)
        except ValueError as exc:
            print("Invalid JSON:", exc)
            return
        if not isinstance(message, dict):
            print("Invalid message: expected object")
            self._invalid(client)
            return
        command = message.get("cmd")
        sequence = message.get("sequence")
        user = message.get("user")
        if (message.get("v") != 1 or not isinstance(command, str)
                or not isinstance(user, str) or not user
                or type(sequence) is not int or sequence < 0):
            print("Invalid message header from", ip)
            self._invalid(client)
            return

        if client is None:
            if len(self.clients) >= MAX_CLIENTS:
                print("Client limit reached:", ip)
                return
            client = {
                "ip": ip, "user": user, "sequence": 0, "last": now,
                "timer_last": now, "timer_remainder": 0, "timeout": 0,
            }
            client["fsm"] = ConnectionFsm(
                client, self._add, self._activate, self._release,
                self._remove, self._delete, self._set_failsafe)
        if client["user"] != user or sequence <= client["sequence"]:
            print("Invalid user or sequence from", ip)
            self._invalid(client)
            return

        if command == "cdc":
            channels = self._positions(message.get("channels"), required=True)
            failsafe = self._positions(message.get("failsafe"), required=False)
            if channels is None or failsafe is False:
                print("Invalid servo positions from", ip)
                return
            # Passive clients cannot steal ownership; the owner can recover.
            if self.active is None or self.active == ip:
                client["fsm"].execute("cdc")
                if client["fsm"].deleted:
                    print("Client must send hello first:", ip)
                    return
            applied = client["fsm"].state == "active"
            if applied:
                self.servos.set(channels)
                if failsafe is not None:
                    for i, position in enumerate(failsafe[:6]):
                        self.failsafe[i] = position
            print("Command received:", command, "from", ip, "sequence", sequence,
                  "channels", channels, "user", user, "port", address[1],
                  "failsafe", failsafe, "applied", applied)
        elif command == "hello":
            released = self.active == ip
            client["fsm"].execute("hello")
            if released:
                print("Command received:", command, "from", ip, "sequence", sequence,
                      "user", user, "port", address[1], "control released")
            else:
                print("Command received:", command, "from", ip, "sequence", sequence,
                      "user", user, "port", address[1])
        else:
            print("Unknown command:", command, "from", ip)

        client["sequence"] = sequence
        client["last"] = now
        client["timeout"] = 0

    @staticmethod
    def _invalid(client):
        if client is not None:
            client["fsm"].execute("invalid")

    def _add(self, fsm):
        client = fsm.connection
        self.clients[client["ip"]] = client

    def _activate(self, fsm):
        self.active = fsm.connection["ip"]

    def _release(self, fsm):
        self.active = None

    def _remove(self, fsm):
        ip = fsm.connection["ip"]
        if self.active == ip:
            self.active = None
        del self.clients[ip]

    @staticmethod
    def _delete(fsm):
        fsm.connection = None

    def _set_failsafe(self, fsm):
        self.servos.set(self.failsafe)
        print("Control timeout:", fsm.connection["ip"])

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
            elapsed = (self.ticks_diff(now, client["timer_last"])
                       + client["timer_remainder"])
            if elapsed >= TIMER_INTERVAL_MS:
                client["timer_last"] = now
                client["timer_remainder"] = elapsed % TIMER_INTERVAL_MS
                # Like timerfd, a delayed poll delivers one callback, not a replay.
                if client["timeout"] == MAX_TIMEOUT_TIME:
                    client["fsm"].execute("timeout")
                else:
                    client["timeout"] += 1

    def connected_count(self, now):
        self.expire(now)
        return sum(1 for client in self.clients.values()
                   if client["fsm"].state != "failsafe")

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

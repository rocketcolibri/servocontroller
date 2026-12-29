class ConnectionFsm:
    # Action order and transitions mirror ConnectionFsm.c.
    _TRANSITIONS = {
        "idle": {
            "hello": (("add",), "identified"),
            "cdc": (("delete",), "idle"),
            "timeout": (("delete",), "idle"),
            "invalid": (("delete",), "idle"),
        },
        "identified": {
            "hello": ((), "identified"),
            "cdc": (("activate",), "active"),
            "timeout": (("remove", "delete"), "idle"),
            "invalid": (("remove", "delete"), "idle"),
        },
        "active": {
            "hello": (("release",), "identified"),
            "cdc": ((), "active"),
            "timeout": (("failsafe",), "failsafe"),
            "invalid": (("remove", "delete"), "idle"),
        },
        "failsafe": {
            "hello": (("release",), "identified"),
            "cdc": ((), "active"),
            "timeout": ((), "failsafe"),
            "invalid": (("remove", "delete"), "idle"),
        },
    }

    def __init__(self, connection, add_connection, set_active_connection,
                 set_passive_connection, remove_connection, delete_connection,
                 set_servo_failsafe):
        self.connection = connection
        self.state = "idle"
        self.deleted = False
        self._actions = {
            "add": add_connection,
            "activate": set_active_connection,
            "release": set_passive_connection,
            "remove": remove_connection,
            "delete": delete_connection,
            "failsafe": set_servo_failsafe,
        }

    def execute(self, event):
        if self.deleted:
            raise RuntimeError("Connection state machine has been deleted")
        actions, next_state = self._TRANSITIONS[self.state][event]
        for action in actions:
            self._actions[action](self)
            if action == "delete":
                self.deleted = True
                return
        self.state = next_state

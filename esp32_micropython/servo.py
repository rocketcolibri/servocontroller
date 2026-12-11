from machine import Pin, PWM


class Servos:
    def __init__(self, pins, min_us, max_us):
        if not 1 <= len(pins) <= 6 or len(set(pins)) != len(pins):
            raise ValueError("configure one to six distinct servo GPIOs")
        if not 500 <= min_us < max_us <= 2500:
            raise ValueError("servo pulse range must be within 500-2500 us")
        self.min_us = min_us
        self.max_us = max_us
        self.outputs = []
        try:
            for pin in pins:
                self.outputs.append(PWM(Pin(pin), freq=50, duty_u16=0))
        except Exception:
            self.close()
            raise

    def set(self, positions):
        for i, pwm in enumerate(self.outputs):
            position = positions[i] if i < len(positions) else None
            if position is None:
                pwm.duty_u16(0)
            else:
                pulse_us = self.min_us + (self.max_us - self.min_us) * position // 1000
                pwm.duty_ns(pulse_us * 1000)

    def close(self):
        for pwm in self.outputs:
            pwm.duty_u16(0)
            pwm.deinit()

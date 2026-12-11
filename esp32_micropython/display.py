from machine import I2C, Pin
from ssd1306 import SH1106_I2C


def show_logo(servo_pins):
    if 5 in servo_pins or 6 in servo_pins:
        raise ValueError("GPIO5 and GPIO6 are reserved for the OLED")

    with open("res/icon.mono", "rb") as icon:
        bitmap = icon.read()
    if len(bitmap) != 8 * 60:
        raise ValueError("res/icon.mono must contain a 60x60 monochrome icon")

    i2c = I2C(0, scl=Pin(6), sda=Pin(5), freq=400000)
    oled = SH1106_I2C(128, 64, i2c)
    oled.rotate(1)
    oled.contrast(255)
    oled.fill(0)
    for y in range(60):
        for x in range(60):
            if bitmap[y * 8 + x // 8] & (0x80 >> (x % 8)):
                oled.pixel(34 + x, 2 + y, 1)
    oled.show()

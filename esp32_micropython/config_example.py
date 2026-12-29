# Copy to config.py and configure for your Wi-Fi network before uploading.
WIFI_SSID = ""
WIFI_PASSWORD = ""

# GPIO numbers in channel order. The ESP32-C3 supports at most six PWM channels.
SERVO_PINS = (0, 1, 3, 4, 7)
SERVO_MIN_US = 1000
SERVO_MAX_US = 2000

# Set to False if no compatible OLED is connected to GPIO5 (SDA) and GPIO6 (SCL).
DISPLAY_ENABLED = True

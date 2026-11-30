print("MPY rp2040 start")

from machine import Pin, SPI
from neopixel import NeoPixel
import time

LED_pin = Pin(16, Pin.OUT)
LED_np = NeoPixel(LED_pin, 1)

def LED(r=0, g=0, b=0):
    LED_np[0] = (r, g, b)
    LED_np.write()

LED_blink_flag = True

def LED_blink():
    global LED_blink_flag
    LED_blink_flag = not LED_blink_flag
    if LED_blink_flag:
        LED(10, 10)
    else:
        LED(10)


LED()
time.sleep(0.25)
LED(10)

import sender_test
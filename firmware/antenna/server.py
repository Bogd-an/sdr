from machine import I2C, Pin, PWM, UART, WDT
from micropython import const
import math
import time
import ubluetooth

_IRQ_CENTRAL_CONNECT = const(1)
_IRQ_CENTRAL_DISCONNECT = const(2)
_IRQ_GATTS_WRITE = const(3)

# Піни та параметри підключення
SERVO_PIN = 4
I2C_SDA_PIN = 5
I2C_SCL_PIN = 6
COMPASS_ADDR = 0x2C
GPS_BAUD = 9600

MIN_PULSE_NS = 500_000      # 0.5 мс -> 0°
MAX_PULSE_NS = 2_500_000    # 2.5 мс -> 180°
MOVE_SETTLE_MS = 550        # Час утримання ШІМ перед вимкненням (мс)

UPTIME_INTERVAL_MS = 2000
SENSOR_INTERVAL_MS = 2000
WDT_TIMEOUT_MS = 8000


# --- Ініціалізація периферії ---

def init_gps(baud=GPS_BAUD):
    return UART(1, baud)


def init_i2c(sda_pin=I2C_SDA_PIN, scl_pin=I2C_SCL_PIN):
    return I2C(0, scl=Pin(scl_pin), sda=Pin(sda_pin), freq=100_000)


def init_compass(i2c, addr=COMPASS_ADDR):
    # Базова конфігурація QMC5883P (безперервний режим, +/-8G, 50 Гц)
    try:
        i2c.writeto_mem(addr, 0x0A, bytes([0x69]))
        i2c.writeto_mem(addr, 0x0B, bytes([0x09]))
        return True
    except Exception:
        return False


def init_servo_pwm(pin_num):
    return PWM(Pin(pin_num), freq=50)


def angle_to_duty_ns(angle, min_ns=MIN_PULSE_NS, max_ns=MAX_PULSE_NS):
    clamped = max(0.0, min(180.0, float(angle)))
    return int(min_ns + (clamped / 180.0) * (max_ns - min_ns))


# --- Керування сервоприводом ---

def servo_move(state, angle):
    target = max(0.0, min(180.0, float(angle)))
    if state["pwm"] is None:
        state["pwm"] = init_servo_pwm(state["pin"])
    state["pwm"].duty_ns(angle_to_duty_ns(target, state["min_ns"], state["max_ns"]))
    state["angle"] = target
    state["release_at_ms"] = time.ticks_add(time.ticks_ms(), MOVE_SETTLE_MS)
    return target


def servo_release(state):
    if state["pwm"] is not None:
        try:
            state["pwm"].duty_ns(0)
            state["pwm"].deinit()
        except Exception:
            pass
        state["pwm"] = None
    state["release_at_ms"] = None


def servo_tick(state, now_ms):
    rel = state["release_at_ms"]
    if rel is not None and time.ticks_diff(now_ms, rel) >= 0:
        servo_release(state)


# --- Читання GPS (NMEA) та компаса (QMC5883P) ---

def to_signed_16(lo, hi):
    val = (hi << 8) | lo
    if val >= 0x8000:
        val -= 0x10000
    return val


def read_compass(i2c, addr=COMPASS_ADDR):
    try:
        raw = i2c.readfrom_mem(addr, 0x01, 6)
        if not raw or len(raw) < 6:
            return None
        x = to_signed_16(raw[0], raw[1])
        y = to_signed_16(raw[2], raw[3])
        z = to_signed_16(raw[4], raw[5])
        heading = math.degrees(math.atan2(y, x))
        if heading < 0:
            heading += 360.0
        mag_lsb = math.sqrt(x * x + y * y + z * z)
        return {"heading": heading, "mag": mag_lsb}
    except Exception:
        return None


def parse_rmc_line(line):
    parts = line.split(",")
    if len(parts) < 9:
        return None
    status = parts[2]
    if status != "A":
        return {"fix": False, "status": status}
    return {
        "fix": True,
        "utc": parts[1],
        "lat": parts[3],
        "ns": parts[4],
        "lon": parts[5],
        "ew": parts[6],
        "speed_knots": parts[7],
        "course": parts[8],
    }


def poll_gps_uart(gps_uart, gps_state):
    data = gps_uart.read()
    if not data:
        return

    buf = gps_state["buf"]
    for b in data:
        if b == 10:  # '\n'
            line = buf.strip()
            buf = ""
            if line.startswith("$GPRMC") or line.startswith("$GNRMC"):
                parsed = parse_rmc_line(line)
                if parsed is not None:
                    gps_state["rmc"] = parsed
            elif line.startswith("$GPGGA") or line.startswith("$GNGGA"):
                gps_state["gga"] = line
        elif b == 13:
            pass
        elif 32 <= b <= 126:
            buf = buf + chr(b)

    gps_state["buf"] = buf


def format_telemetry(uptime_sec, gps_state, compass_data):
    rmc = gps_state["rmc"]
    if rmc and rmc.get("fix"):
        gps_part = (
            "GPS: FIX "
            + rmc["lat"] + rmc["ns"] + ","
            + rmc["lon"] + rmc["ew"]
            + " spd=" + rmc["speed_knots"] + "kt"
            + " crs=" + rmc["course"]
        )
    else:
        gps_part = "GPS: NOFIX"

    if compass_data:
        cmp_part = "HDG: " + ("%.1f" % compass_data["heading"]) + "deg"
    else:
        cmp_part = "HDG: N/A"

    return "UP:" + ("%.1f" % uptime_sec) + "s | " + gps_part + " | " + cmp_part + "\n"


# --- BLE NUS зв'язок ---

def ble_advertise(ble_state):
    try:
        name_bytes = ble_state["name"].encode("utf-8")
        adv = (
            b"\x02\x01\x06"
            + bytes([len(name_bytes) + 1, 0x09])
            + name_bytes
        )
        ble_state["ble"].gap_advertise(100_000, adv)
    except Exception:
        pass


def ble_send(ble_state, text):
    try:
        payload = text.encode("utf-8")
        ble_state["ble"].gatts_write(ble_state["tx"], payload, True)
        conn = ble_state["conn_handle"]
        if conn is not None:
            ble_state["ble"].gatts_notify(conn, ble_state["tx"], payload)
    except Exception:
        pass


def bytes_to_ascii_str(raw):
    out = ""
    for b in raw:
        if 32 <= b <= 126 or b in (10, 13):
            out = out + chr(b)
    return out.strip()


def handle_ble_command(ble_state, cmd):
    upper = cmd.upper()
    if upper == "PING":
        ble_state["pending_ping"] = True
        return
    if upper == "STATUS" or upper == "UPTIME":
        ble_state["pending_status"] = True
        return
    if upper in ("SENSOR", "GPS", "COMPASS", "MAG"):
        ble_state["pending_sensor"] = True
        return

    try:
        angle = float(cmd)
        if angle < 0.0 or angle > 180.0:
            ble_send(ble_state, "ERR: angle must be 0..180\n")
            return
        ble_state["pending_angle"] = angle
    except ValueError:
        ble_send(ble_state, "ERR: send 0..180, PING, STATUS or SENSOR\n")


def init_ble(name):
    ble = ubluetooth.BLE()
    ble.active(True)

    nus_uuid = ubluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
    rx_uuid = ubluetooth.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E")
    tx_uuid = ubluetooth.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E")

    ble_rx = (rx_uuid, ubluetooth.FLAG_WRITE | ubluetooth.FLAG_WRITE_NO_RESPONSE)
    ble_tx = (tx_uuid, ubluetooth.FLAG_NOTIFY)
    service = (nus_uuid, (ble_tx, ble_rx))
    ((tx_handle, rx_handle),) = ble.gatts_register_services((service,))

    state = {
        "name": name,
        "ble": ble,
        "tx": tx_handle,
        "rx": rx_handle,
        "conn_handle": None,
        "pending_angle": None,
        "pending_ping": False,
        "pending_status": False,
        "pending_sensor": False,
    }

    def on_irq(event, data):
        if event == _IRQ_CENTRAL_CONNECT:
            state["conn_handle"] = data[0]
            state["pending_status"] = True
            state["pending_sensor"] = True
        elif event == _IRQ_CENTRAL_DISCONNECT:
            state["conn_handle"] = None
            ble_advertise(state)
        elif event == _IRQ_GATTS_WRITE:
            try:
                raw = ble.gatts_read(state["rx"])
                cmd = bytes_to_ascii_str(raw)
                if cmd:
                    handle_ble_command(state, cmd)
            except Exception:
                pass

    ble.irq(on_irq)
    ble_advertise(state)
    return state


def ble_tick(ble_state, servo_state, gps_state, compass_data, uptime_sec):
    if ble_state["pending_ping"]:
        ble_state["pending_ping"] = False
        ble_send(ble_state, "PONG " + ("%.1f" % uptime_sec) + "s\n")

    if ble_state["pending_status"]:
        ble_state["pending_status"] = False
        ang = servo_state["angle"]
        ang_str = "NONE" if ang is None else ("%.1f" % ang)
        ble_send(
            ble_state,
            "STATUS: angle=" + ang_str + " uptime=" + ("%.1f" % uptime_sec) + "s\n",
        )

    if ble_state["pending_sensor"]:
        ble_state["pending_sensor"] = False
        ble_send(ble_state, format_telemetry(uptime_sec, gps_state, compass_data))

    target = ble_state["pending_angle"]
    if target is not None:
        ble_state["pending_angle"] = None
        applied = servo_move(servo_state, target)
        ble_send(ble_state, "OK: " + ("%.1f" % applied) + "\n")


# --- Головний цикл ---

def run_loop(wdt, boot_ms, servo_state, gps_uart, gps_state, i2c, compass_ok, ble_state):
    last_uptime_ms = time.ticks_ms()
    last_sensor_ms = time.ticks_ms()
    compass_data = read_compass(i2c) if compass_ok else None

    while True:
        wdt.feed()
        now_ms = time.ticks_ms()
        uptime_sec = time.ticks_diff(now_ms, boot_ms) / 1000.0

        poll_gps_uart(gps_uart, gps_state)
        servo_tick(servo_state, now_ms)
        ble_tick(ble_state, servo_state, gps_state, compass_data, uptime_sec)

        if time.ticks_diff(now_ms, last_uptime_ms) >= UPTIME_INTERVAL_MS:
            last_uptime_ms = now_ms
            if ble_state["conn_handle"] is not None:
                ble_send(ble_state, "UPTIME: " + ("%.1f" % uptime_sec) + "s\n")
            else:
                ble_advertise(ble_state)

        if time.ticks_diff(now_ms, last_sensor_ms) >= SENSOR_INTERVAL_MS:
            last_sensor_ms = now_ms
            if compass_ok:
                compass_data = read_compass(i2c)
            if ble_state["conn_handle"] is not None:
                ble_send(ble_state, format_telemetry(uptime_sec, gps_state, compass_data))

        time.sleep_ms(20)


def main():
    wdt = WDT(timeout=WDT_TIMEOUT_MS)
    wdt.feed()

    boot_ms = time.ticks_ms()
    servo_state = {
        "pin": SERVO_PIN,
        "min_ns": MIN_PULSE_NS,
        "max_ns": MAX_PULSE_NS,
        "pwm": None,
        "angle": None,
        "release_at_ms": None,
    }
    gps_state = {
        "buf": "",
        "rmc": None,
        "gga": None,
    }

    gps_uart = init_gps(GPS_BAUD)
    i2c = init_i2c(I2C_SDA_PIN, I2C_SCL_PIN)
    compass_ok = init_compass(i2c, COMPASS_ADDR)
    ble_state = init_ble("ESP32 Servo")

    servo_move(servo_state, 90)
    print("start ESP32 Servo")

    run_loop(wdt, boot_ms, servo_state, gps_uart, gps_state, i2c, compass_ok, ble_state)


main()
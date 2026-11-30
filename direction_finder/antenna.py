import asyncio
import json
import math
import re
import threading
import time
from pathlib import Path
from bleak import BleakClient, BleakScanner

DEVICE_NAME = "ESP32 Servo"
RX_CHAR_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_CHAR_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

PING_INTERVAL = 3.0

FIX_COORD_RE = re.compile(
    r"GPS:\s*FIX\s+([0-9]+\.[0-9]+)([NS]),\s*([0-9]+\.[0-9]+)([EW])",
    re.IGNORECASE,
)
SPD_RE = re.compile(r"\bspd=([0-9]+(?:\.[0-9]+)?)kt\b", re.IGNORECASE)
CRS_RE = re.compile(r"\bcrs=([0-9]+(?:\.[0-9]+)?)\b", re.IGNORECASE)
HDG_RE = re.compile(r"\bHDG:\s*([0-9]+(?:\.[0-9]+)?)deg\b", re.IGNORECASE)
SERVO_ANGLE_RE = re.compile(r"\bangle=([0-9]+(?:\.[0-9]+)?|NONE)\b", re.IGNORECASE)
SERVO_OK_RE = re.compile(r"\bOK:\s*([0-9]+(?:\.[0-9]+)?)\b", re.IGNORECASE)

BLE_RECONNECT_INITIAL_SECONDS = 1.0
BLE_RECONNECT_MAX_SECONDS = 15.0
BLE_STALE_SECONDS = 8.0
SERVO_ANGLE_STEP_DEGREES = 1.0
SERVO_ANGLE_STEP_OPTIONS = (0.5, 1.0, 2.0, 5.0, 10.0)
TRACKING_SMOOTHING_OPTIONS = (0.10, 0.25, 0.50, 1.0)
AUTO_DIRECTION_PROBE_SAMPLES = 5
AUTO_DIRECTION_PROBE_THRESHOLD_DEGREES = 2.0


def _quantize_servo_angle(
    angle: float, step_degrees: float = SERVO_ANGLE_STEP_DEGREES
) -> float:
    return (
        math.floor(angle / step_degrees + 0.5)
        * step_degrees
    )


def nmea_to_deg(raw_val: str, hemi: str) -> float | None:
    """Перетворює NMEA-координату DDMM.MMMMM / DDDMM.MMMMM у десяткові градуси."""
    try:
        val = float(raw_val)
    except ValueError:
        return None
    deg = int(val // 100)
    minutes = val - (deg * 100)
    if minutes < 0 or minutes >= 60:
        return None
    hemi_u = hemi.upper()
    limit = 90 if hemi_u in ("N", "S") else 180 if hemi_u in ("E", "W") else None
    if limit is None or deg > limit or (deg == limit and minutes != 0):
        return None
    decimal = deg + (minutes / 60.0)
    if hemi_u in ("S", "W"):
        decimal = -decimal
    return round(decimal, 6)


def make_gmaps_url(lat: float, lon: float) -> str:
    return f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}"


class AntennaController:
    """Reconnectable BLE link and servo/sensor state for the dashboard."""

    def __init__(
        self,
        device_name: str = DEVICE_NAME,
        settings_path: Path | None = None,
    ):
        self.device_name = device_name
        self.settings_path = settings_path or (
            Path(__file__).resolve().parent.parent
            / "data"
            / "antenna_settings.json"
        )
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._notification_buffer = ""
        self._pong_event: asyncio.Event | None = None
        self._status = "disconnected"
        self._error: str | None = None
        self._angle: float | None = None
        self._target_angle: float | None = None
        self._target_revision = 0
        self._pending_command: str | None = None
        self._command_revision = 0
        self._angle_step_degrees = SERVO_ANGLE_STEP_DEGREES
        self._tracking_smoothing = 0.25
        self._auto_tracking = True
        self._reverse_direction = False
        self._automatic_direction_sign = 1.0
        self._direction_order_status = "waiting"
        self._direction_probe_pending = False
        self._direction_probe_baseline: float | None = None
        self._direction_probe_samples: list[float] = []
        self._last_auto_update_at = float("-inf")
        self._filtered_bearing: float | None = None
        self._heading: float | None = None
        self._gps_fix = False
        self._latitude: float | None = None
        self._longitude: float | None = None
        self._gps_url: str | None = None
        self._speed_kmh: float | None = None
        self._course: float | None = None
        self._last_rx: float | None = None
        self._last_sensor: str | None = None
        self._load_settings()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._thread_main,
            name="esp32-ble-controller",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                raise TimeoutError("BLE controller did not stop within 10 seconds")
            self._thread = None
        with self._lock:
            self._status = "disconnected"

    def _load_settings(self) -> None:
        try:
            value = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return
        if not isinstance(value, dict):
            return
        angle_step = value.get("angle_step_degrees")
        if (
            isinstance(angle_step, (int, float))
            and not isinstance(angle_step, bool)
            and float(angle_step) in SERVO_ANGLE_STEP_OPTIONS
        ):
            self._angle_step_degrees = float(angle_step)
        smoothing = value.get("tracking_smoothing")
        if (
            isinstance(smoothing, (int, float))
            and not isinstance(smoothing, bool)
            and float(smoothing) in TRACKING_SMOOTHING_OPTIONS
        ):
            self._tracking_smoothing = float(smoothing)

    def _persist_settings(self) -> None:
        value = {
            "angle_step_degrees": self._angle_step_degrees,
            "tracking_smoothing": self._tracking_smoothing,
        }
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self.settings_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(value, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            temporary_path.replace(self.settings_path)
        except OSError as exc:
            print(f"Could not persist antenna settings: {exc}", flush=True)

    def request_command(self, command: str) -> None:
        normalized = command.upper()
        if normalized not in {"PING", "STATUS", "SENSOR"}:
            raise ValueError("unsupported antenna command")
        with self._lock:
            self._pending_command = normalized
            self._command_revision += 1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "status": self._status,
                "error": self._error,
                "angle": self._angle,
                "target_angle": self._target_angle,
                "angle_step_degrees": self._angle_step_degrees,
                "tracking_smoothing": self._tracking_smoothing,
                "auto_tracking": self._auto_tracking,
                "reverse_direction": self._reverse_direction,
                "direction_order_status": self._direction_order_status,
                "heading": self._heading,
                "gps_fix": self._gps_fix,
                "latitude": self._latitude,
                "longitude": self._longitude,
                "gps_url": self._gps_url,
                "speed_kmh": self._speed_kmh,
                "course": self._course,
                "last_rx": self._last_rx,
                "last_sensor": self._last_sensor,
            }

    def set_auto_tracking(self, enabled: bool) -> None:
        if not isinstance(enabled, bool):
            raise ValueError("auto_tracking must be a boolean")
        with self._lock:
            self._auto_tracking = enabled
            self._filtered_bearing = None
            self._last_auto_update_at = float("-inf")
            self._reset_direction_detection()
        self._persist_settings()

    def set_reverse_direction(self, reverse: bool) -> None:
        if not isinstance(reverse, bool):
            raise ValueError("reverse_direction must be a boolean")
        with self._lock:
            self._reverse_direction = reverse
            self._filtered_bearing = None
            self._last_auto_update_at = float("-inf")
            self._reset_direction_detection()
        self._persist_settings()

    def set_angle_step(self, step_degrees: object) -> float:
        if (
            isinstance(step_degrees, bool)
            or not isinstance(step_degrees, (int, float))
            or not math.isfinite(step_degrees)
            or float(step_degrees) not in SERVO_ANGLE_STEP_OPTIONS
        ):
            raise ValueError(
                f"servo angle step must be one of {SERVO_ANGLE_STEP_OPTIONS}"
            )
        step = float(step_degrees)
        with self._lock:
            self._angle_step_degrees = step
            if self._target_angle is not None:
                target = _quantize_servo_angle(self._target_angle, step)
                if target != self._target_angle:
                    self._target_angle = target
                    self._target_revision += 1
        self._persist_settings()
        return step

    def set_tracking_smoothing(self, smoothing: object) -> float:
        if (
            isinstance(smoothing, bool)
            or not isinstance(smoothing, (int, float))
            or not math.isfinite(smoothing)
            or float(smoothing) not in TRACKING_SMOOTHING_OPTIONS
        ):
            raise ValueError(
                f"tracking smoothing must be one of {TRACKING_SMOOTHING_OPTIONS}"
            )
        value = float(smoothing)
        with self._lock:
            self._tracking_smoothing = value
        self._persist_settings()
        return value

    def set_angle(self, angle: object) -> float:
        if isinstance(angle, bool) or not isinstance(angle, (int, float)):
            raise ValueError("servo angle must be a number between 0 and 180")
        value = float(angle)
        if not math.isfinite(value) or not 0 <= value <= 180:
            raise ValueError("servo angle must be a number between 0 and 180")
        with self._lock:
            value = _quantize_servo_angle(value, self._angle_step_degrees)
            self._auto_tracking = False
            self._filtered_bearing = None
            self._reset_direction_detection()
            self._target_angle = value
            self._target_revision += 1
        self._persist_settings()
        return value

    def _reset_direction_detection(self) -> None:
        self._automatic_direction_sign = 1.0
        self._direction_probe_pending = False
        self._direction_probe_baseline = None
        self._direction_probe_samples.clear()
        if self._auto_tracking:
            self._direction_order_status = "detecting"
        else:
            self._direction_order_status = "manual"

    def update_bearing(self, bearing: float | None) -> None:
        if bearing is None or not math.isfinite(bearing):
            return
        with self._lock:
            if not self._auto_tracking or self._status != "connected":
                return
            if self._filtered_bearing is None:
                self._filtered_bearing = bearing
            else:
                self._filtered_bearing = (
                    self._tracking_smoothing * bearing
                    + (1.0 - self._tracking_smoothing) * self._filtered_bearing
                )
            if self._direction_probe_pending:
                self._direction_probe_samples.append(abs(self._filtered_bearing))
                if len(self._direction_probe_samples) < AUTO_DIRECTION_PROBE_SAMPLES:
                    return
                observed_error = sorted(self._direction_probe_samples)[
                    len(self._direction_probe_samples) // 2
                ]
                baseline = self._direction_probe_baseline
                self._direction_probe_pending = False
                self._direction_probe_samples.clear()
                if baseline is not None and (
                    observed_error
                    > baseline + AUTO_DIRECTION_PROBE_THRESHOLD_DEGREES
                ):
                    self._automatic_direction_sign *= -1.0
                    self._direction_order_status = "rx2_rx1"
                elif baseline is not None and (
                    observed_error
                    < baseline - AUTO_DIRECTION_PROBE_THRESHOLD_DEGREES
                ):
                    self._direction_order_status = "rx1_rx2"
                else:
                    self._direction_order_status = "uncertain"
                if self._direction_order_status == "uncertain":
                    return
            now = time.monotonic()
            if now - self._last_auto_update_at < 0.8:
                return
            if abs(self._filtered_bearing) < 2.5:
                return
            current = (
                self._angle
                if self._angle is not None
                else self._target_angle
                if self._target_angle is not None
                else 90.0
            )
            direction = self._automatic_direction_sign * (
                -1.0 if self._reverse_direction else 1.0
            )
            maximum_step = max(4.0, self._angle_step_degrees)
            step = max(
                -maximum_step,
                min(maximum_step, self._filtered_bearing * 0.3),
            )
            target = _quantize_servo_angle(
                max(0.0, min(180.0, current + direction * step)),
                self._angle_step_degrees,
            )
            if target == current:
                return
            self._target_angle = target
            self._target_revision += 1
            self._last_auto_update_at = now
            if self._direction_order_status in {"waiting", "detecting"}:
                self._direction_order_status = "detecting"
                self._direction_probe_pending = True
                self._direction_probe_baseline = abs(self._filtered_bearing)

    def _set_status(self, status: str, error: str | None = None) -> None:
        with self._lock:
            self._status = status
            self._error = error

    def _handle_line(self, line: str) -> None:
        now = time.time()
        if line.upper().startswith("PONG") and self._pong_event is not None:
            self._pong_event.set()
        with self._lock:
            self._last_rx = now
            self._status = "connected"
            self._error = None

            match = SERVO_ANGLE_RE.search(line)
            if match and match.group(1).upper() != "NONE":
                self._angle = float(match.group(1))
            match = SERVO_OK_RE.search(line)
            if match:
                self._angle = float(match.group(1))

            parsed = parse_telemetry(line)
            if "GPS:" in line.upper() or "HDG:" in line.upper():
                self._last_sensor = line
            if parsed["fix"]:
                self._gps_fix = True
                self._latitude = parsed["lat"]
                self._longitude = parsed["lon"]
                self._gps_url = parsed["gmaps_url"]
            elif "GPS:" in line.upper():
                self._gps_fix = False
            if parsed["heading"] is not None:
                self._heading = parsed["heading"]
            if parsed["speed_kmh"] is not None:
                self._speed_kmh = parsed["speed_kmh"]
            if parsed["course"] is not None:
                self._course = parsed["course"]

    @staticmethod
    def _select_device(devices, device_name: str):
        return next(
            (device for device in devices if device.name == device_name),
            next(
                (
                    device
                    for device in devices
                    if device.name and "ESP32" in device.name
                ),
                None,
            ),
        )

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._connection_loop())
        except Exception as exc:
            self._set_status("disconnected", str(exc))

    async def _connection_loop(self) -> None:
        retry_delay = BLE_RECONNECT_INITIAL_SECONDS
        while not self._stop.is_set():
            try:
                self._set_status("searching")
                devices = await BleakScanner.discover(timeout=4.0)
                device = self._select_device(devices, self.device_name)
                if device is None:
                    raise RuntimeError(f"BLE device '{self.device_name}' was not found")

                self._set_status("connecting")
                async with BleakClient(device, timeout=10.0) as client:
                    self._notification_buffer = ""
                    await client.start_notify(TX_CHAR_UUID, self._notification)
                    self._set_status("connected")
                    await client.write_gatt_char(
                        RX_CHAR_UUID, b"STATUS\n", response=True
                    )
                    await client.write_gatt_char(
                        RX_CHAR_UUID, b"SENSOR\n", response=True
                    )
                    retry_delay = BLE_RECONNECT_INITIAL_SECONDS
                    await self._connected_loop(client)
            except Exception as exc:
                if self._stop.is_set():
                    break
                self._set_status("reconnecting", str(exc))
                await asyncio.to_thread(self._stop.wait, retry_delay)
                retry_delay = min(retry_delay * 2, BLE_RECONNECT_MAX_SECONDS)
        self._set_status("disconnected")

    def _notification(self, _sender, data: bytearray) -> None:
        self._notification_buffer += data.decode("utf-8", errors="replace")
        lines = self._notification_buffer.split("\n")
        self._notification_buffer = lines.pop()
        for line in lines:
            line = line.strip()
            if line:
                self._handle_line(line)

    async def _connected_loop(self, client: BleakClient) -> None:
        pong_event = asyncio.Event()
        self._pong_event = pong_event
        last_ping = 0.0
        last_pong = time.monotonic()
        last_target_revision = -1
        last_command_revision = -1
        with self._lock:
            self._last_rx = time.time()
        while not self._stop.is_set():
            if not client.is_connected:
                raise ConnectionError("BLE connection was lost")

            with self._lock:
                target = self._target_angle
                revision = self._target_revision
                command = self._pending_command
                command_revision = self._command_revision
                last_rx = self._last_rx
            if target is not None and revision != last_target_revision:
                await client.write_gatt_char(
                    RX_CHAR_UUID, f"{target:.0f}\n".encode(), response=True
                )
                last_target_revision = revision

            if command is not None and command_revision != last_command_revision:
                await client.write_gatt_char(
                    RX_CHAR_UUID, f"{command}\n".encode(), response=True
                )
                last_command_revision = command_revision

            now = time.monotonic()
            if pong_event.is_set():
                pong_event.clear()
                last_pong = now
            if last_rx is not None and time.time() - last_rx > BLE_STALE_SECONDS:
                raise TimeoutError("no BLE telemetry received")
            if now - last_pong > BLE_STALE_SECONDS:
                raise TimeoutError("Antenna controller did not answer PING")
            if now - last_ping >= PING_INTERVAL:
                await client.write_gatt_char(RX_CHAR_UUID, b"PING\n", response=False)
                last_ping = now
            await asyncio.sleep(0.2)



def parse_telemetry(line: str) -> dict:
    """Parse an antenna telemetry line into a structured dictionary."""
    info = {
        "raw": line,
        "fix": False,
        "lat": None,
        "lon": None,
        "gmaps_url": None,
        "speed_knots": None,
        "speed_kmh": None,
        "course": None,
        "heading": None,
    }

    m_fix = FIX_COORD_RE.search(line)
    if m_fix:
        lat = nmea_to_deg(m_fix.group(1), m_fix.group(2))
        lon = nmea_to_deg(m_fix.group(3), m_fix.group(4))
        if lat is not None and lon is not None:
            info["fix"] = True
            info["lat"] = lat
            info["lon"] = lon
            info["gmaps_url"] = make_gmaps_url(lat, lon)

    m_spd = SPD_RE.search(line)
    if m_spd:
        kt = float(m_spd.group(1))
        info["speed_knots"] = kt
        info["speed_kmh"] = round(kt * 1.852, 1)

    m_crs = CRS_RE.search(line)
    if m_crs:
        info["course"] = float(m_crs.group(1))

    m_hdg = HDG_RE.search(line)
    if m_hdg:
        info["heading"] = float(m_hdg.group(1))

    return info


async def main():
    controller = AntennaController()
    controller.start()
    print(
        "Пошук BLE-пристрою антени у фоні; введіть кут 0..180 або "
        "команду: ping, status, sensor, map, q"
    )
    try:
        while True:
            command = (await asyncio.to_thread(input, "> ")).strip()
            if not command:
                continue
            normalized = command.lower()
            if normalized in {"q", "quit", "exit"}:
                break
            state = controller.snapshot()
            if normalized in {"ping", "status"}:
                controller.request_command("STATUS")
                print(
                    f"BLE={state['status']} angle={state['angle']} "
                    f"heading={state['heading']} gps_fix={state['gps_fix']}"
                )
                if state["error"]:
                    print(f"Помилка: {state['error']}")
                continue
            if normalized == "sensor":
                controller.request_command("SENSOR")
                print(state["last_sensor"] or "Очікую телеметрію датчиків.")
                continue
            if normalized in {"map", "gps"}:
                if state["gps_url"]:
                    print(
                        f"Координати: {state['latitude']:.6f}, "
                        f"{state['longitude']:.6f}"
                    )
                    print(f"Google Maps: {state['gps_url']}")
                else:
                    print("Немає валідних координат FIX для карти.")
                continue
            try:
                angle = controller.set_angle(float(command))
            except ValueError as exc:
                print(f"{exc}. Команди: ping, status, sensor, map, q")
                continue
            print(f"Кут {angle:.1f}° поставлено в чергу; команда піде після підключення.")
    finally:
        controller.stop()
    print("Вихід.")


if __name__ == "__main__":
    asyncio.run(main())
"""Local browser dashboard for the dual-RX nRF24 receiver."""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import webbrowser
from datetime import datetime, timezone
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

if TYPE_CHECKING:
    from .antenna import AntennaController
    from .receiver import ReceiverMeasurement


class MjpegFrameTracker:
    def __init__(self, boundary: str, on_frame: Callable[[], None]):
        self.boundary = f"--{boundary}".encode("ascii")
        self.on_frame = on_frame
        self.buffer = bytearray()
        self.seen_boundary = False

    def feed(self, chunk: bytes) -> None:
        self.buffer.extend(chunk)
        while True:
            boundary_index = self.buffer.find(self.boundary)
            if boundary_index < 0:
                keep = len(self.boundary) - 1
                if len(self.buffer) > keep:
                    del self.buffer[:-keep]
                return
            del self.buffer[: boundary_index + len(self.boundary)]
            if self.seen_boundary:
                self.on_frame()
            self.seen_boundary = True


class ReceiverDashboard:
    MAX_CALIBRATION_POINTS = 1000
    MAX_REQUEST_BYTES = 64 * 1024
    MAX_PACKET_HISTORY = 100
    MAX_SPECTRUM_HISTORY = 90

    def __init__(
        self,
        port: int = 8765,
        open_browser: bool = True,
        calibration_path: Path | None = None,
        camera_stream_url: str | None = None,
        antenna_controller: AntennaController | None = None,
        antenna_spacing_mm: float = 23.0,
        maximum_antenna_spacing_mm: float = 61.3,
        fixed_frequency_hz: float = 2_441_000_000,
    ):
        if not 1 <= port <= 65535:
            raise ValueError("dashboard port must be between 1 and 65535")
        if (
            not math.isfinite(antenna_spacing_mm)
            or antenna_spacing_mm <= 0
            or not math.isfinite(maximum_antenna_spacing_mm)
            or maximum_antenna_spacing_mm <= 0
            or antenna_spacing_mm > maximum_antenna_spacing_mm
        ):
            raise ValueError("antenna spacing is outside the valid range")
        self.port = port
        self.open_browser = open_browser
        self.camera_stream_url = camera_stream_url
        self.antenna_controller = antenna_controller
        self._antenna_spacing_mm = antenna_spacing_mm
        self.maximum_antenna_spacing_mm = maximum_antenna_spacing_mm
        self.fixed_frequency_hz = fixed_frequency_hz
        self._pending_receiver_configuration: tuple[float, bool] | None = None
        self._pending_frequency: float | None = None
        self._pending_receiver_mode: str | None = None
        self._receiver_mode = "fixed"
        self._sdr_status = "disconnected"
        self._sdr_uri: str | None = None
        self._sdr_error: str | None = None
        self._camera_frame_sequence = 0
        self.calibration_path = calibration_path or (
            Path(__file__).resolve().parent.parent
            / "data"
            / "range_calibration.json"
        )
        self._lock = threading.Lock()
        self._latest: ReceiverMeasurement | None = None
        self._packets: deque[dict[str, object]] = deque(
            maxlen=self.MAX_PACKET_HISTORY
        )
        self._spectra: deque[dict[str, object]] = deque(
            maxlen=self.MAX_SPECTRUM_HISTORY
        )
        self._spectrum_sequence = 0
        self._log_path = (
            Path(__file__).resolve().parent.parent
            / "data"
            / "received_signals.jsonl"
        )
        self._log: deque[dict[str, object]] = deque(maxlen=1000)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def configure_receiver(self, value: object) -> tuple[float, bool]:
        if not isinstance(value, dict) or set(value) != {
            "antenna_spacing_mm",
            "recalibrate",
        }:
            raise ValueError("receiver configuration is invalid")
        spacing = value["antenna_spacing_mm"]
        recalibrate = value["recalibrate"]
        if (
            isinstance(spacing, bool)
            or not isinstance(spacing, (int, float))
            or spacing <= 0
            or spacing > self.maximum_antenna_spacing_mm
            or not math.isfinite(spacing)
            or not isinstance(recalibrate, bool)
        ):
            raise ValueError("receiver configuration is invalid")

        configuration = (float(spacing), recalibrate)
        with self._lock:
            self._antenna_spacing_mm = configuration[0]
            self._pending_receiver_configuration = configuration
        return configuration

    def take_receiver_configuration(self) -> tuple[float, bool] | None:
        with self._lock:
            configuration = self._pending_receiver_configuration
            self._pending_receiver_configuration = None
            return configuration

    def set_receiver_mode(self, mode: object, frequency_hz: object = None) -> dict[str, object]:
        if mode not in {"scan", "fixed"}:
            raise ValueError("receiver mode is invalid")
        if mode == "fixed":
            if not isinstance(frequency_hz, (int, float)) or isinstance(frequency_hz, bool):
                frequency_hz = self.fixed_frequency_hz
            frequency = float(frequency_hz)
        else:
            if not isinstance(frequency_hz, (int, float)) or isinstance(frequency_hz, bool):
                raise ValueError("scan frequency is required")
            frequency = float(frequency_hz)
        if not math.isfinite(frequency) or frequency <= 0:
            raise ValueError("receiver frequency is invalid")
        with self._lock:
            self._receiver_mode = str(mode)
            self._pending_frequency = frequency
            self._pending_receiver_mode = str(mode)
        return {"mode": str(mode), "frequency_hz": frequency}

    def take_receiver_mode(self) -> str | None:
        with self._lock:
            mode = self._pending_receiver_mode
            self._pending_receiver_mode = None
            return mode

    def take_receiver_frequency(self) -> float | None:
        with self._lock:
            frequency = self._pending_frequency
            self._pending_frequency = None
            return frequency

    def signal_log_snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            return [record.copy() for record in reversed(list(self._log))]

    def receiver_configuration(self) -> dict[str, float]:
        with self._lock:
            return {
                "antenna_spacing_mm": self._antenna_spacing_mm,
                "maximum_antenna_spacing_mm": self.maximum_antenna_spacing_mm,
            }

    @classmethod
    def _validate_calibration_points(
        cls, value: object
    ) -> list[dict[str, float]]:
        if not isinstance(value, list) or len(value) > cls.MAX_CALIBRATION_POINTS:
            raise ValueError(
                f"calibration must contain at most {cls.MAX_CALIBRATION_POINTS} points"
            )

        points = []
        for index, point in enumerate(value):
            if not isinstance(point, dict) or set(point) != {"distance", "power"}:
                raise ValueError(f"calibration point {index + 1} is invalid")
            raw_distance = point["distance"]
            raw_power = point["power"]
            if (
                isinstance(raw_distance, bool)
                or not isinstance(raw_distance, (int, float))
                or isinstance(raw_power, bool)
                or not isinstance(raw_power, (int, float))
            ):
                raise ValueError(f"calibration point {index + 1} is invalid")
            try:
                distance = float(raw_distance)
                power = float(raw_power)
            except OverflowError as exc:
                raise ValueError(f"calibration point {index + 1} is invalid") from exc
            if not math.isfinite(distance) or not math.isfinite(power) or distance <= 0:
                raise ValueError(f"calibration point {index + 1} is invalid")
            points.append({"distance": float(distance), "power": float(power)})
        return points

    def load_calibration(self) -> tuple[list[dict[str, float]], bool]:
        with self._lock:
            try:
                content = self.calibration_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return [], False
            except OSError as exc:
                raise RuntimeError(
                    f"could not read {self.calibration_path}: {exc}"
                ) from exc

            try:
                value = json.loads(content)
                points = self._validate_calibration_points(value)
            except (json.JSONDecodeError, ValueError) as exc:
                raise RuntimeError(
                    f"invalid calibration file {self.calibration_path}: {exc}"
                ) from exc
            return points, True

    def save_calibration(self, value: object) -> list[dict[str, float]]:
        points = self._validate_calibration_points(value)
        temporary_path = None
        with self._lock:
            try:
                self.calibration_path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=self.calibration_path.parent,
                    prefix=f".{self.calibration_path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                    json.dump(points, temporary_file, allow_nan=False, indent=2)
                    temporary_file.write("\n")
                    temporary_file.flush()
                    os.fsync(temporary_file.fileno())
                os.replace(temporary_path, self.calibration_path)
            except OSError as exc:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
                raise RuntimeError(
                    f"could not save {self.calibration_path}: {exc}"
                ) from exc
        return points

    def publish(self, measurement: ReceiverMeasurement) -> None:
        packet = self._measurement_data(measurement)
        with self._lock:
            self._latest = measurement
            self._packets.append(packet)
            antenna = (
                self.antenna_controller.snapshot()
                if self.antenna_controller is not None
                else None
            )
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "measurement_timestamp": measurement.timestamp,
                "channel": measurement.channel,
                "bearing_degrees": measurement.bearing_degrees,
                "bearing_status": measurement.bearing_status,
                "power_db": measurement.power_db,
                "payload_text": measurement.payload_text,
                "payload_hex": measurement.payload_hex,
                "antenna": antenna,
            }
            self._log.append(record)
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as log_file:
                log_file.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:
            print(f"Could not write signal log: {exc}", flush=True)
        if self.antenna_controller is not None:
            self.antenna_controller.update_bearing(measurement.bearing_degrees)

    def publish_camera_frame(self) -> None:
        with self._lock:
            self._camera_frame_sequence += 1

    def set_sdr_status(
        self,
        status: str,
        uri: str | None = None,
        error: str | None = None,
    ) -> None:
        if status not in {"connecting", "connected", "reconnecting", "disconnected"}:
            raise ValueError(f"unsupported SDR status: {status}")
        with self._lock:
            self._sdr_status = status
            self._sdr_uri = uri
            self._sdr_error = error

    @staticmethod
    def _measurement_data(measurement: ReceiverMeasurement) -> dict[str, object]:
        return {
            "sequence": measurement.sequence,
            "timestamp": measurement.timestamp,
            "channel": measurement.channel,
            "bearing_degrees": measurement.bearing_degrees,
            "bearing_status": measurement.bearing_status,
            "power_db": measurement.power_db,
            "rx1_power_db": measurement.rx1_power_db,
            "rx2_power_db": measurement.rx2_power_db,
            "rx1_decoded_packets": measurement.rx1_decoded_packets,
            "rx2_decoded_packets": measurement.rx2_decoded_packets,
            "payload_hex": measurement.payload_hex,
            "payload_text": measurement.payload_text,
        }

    def publish_spectrum(
        self,
        timestamp: float,
        sample_rate: float,
        center_frequency: float,
        rx1_db: list[float],
        rx2_db: list[float],
    ) -> None:
        if (
            not math.isfinite(timestamp)
            or not math.isfinite(sample_rate)
            or sample_rate <= 0
            or not math.isfinite(center_frequency)
            or center_frequency <= 0
        ):
            raise ValueError("spectrum metadata must be finite and positive")
        if (
            not rx1_db
            or len(rx1_db) != len(rx2_db)
            or len(rx1_db) > 2048
            or not all(math.isfinite(value) for value in (*rx1_db, *rx2_db))
        ):
            raise ValueError("spectrum data must be finite and have matching bins")

        with self._lock:
            self._spectrum_sequence += 1
            self._spectra.append(
                {
                    "sequence": self._spectrum_sequence,
                    "timestamp": timestamp,
                    "sample_rate": sample_rate,
                    "center_frequency": center_frequency,
                    "rx1_db": rx1_db.copy(),
                    "rx2_db": rx2_db.copy(),
                }
            )

    def history_snapshot(
        self, packets_after: int = 0, spectra_after: int = 0
    ) -> dict[str, list[dict[str, object]]]:
        if packets_after < 0 or spectra_after < 0:
            raise ValueError("history cursors must be non-negative")
        with self._lock:
            packets = [
                packet.copy()
                for packet in self._packets
                if packet["sequence"] > packets_after
            ]
            spectra = [
                spectrum.copy()
                for spectrum in self._spectra
                if spectrum["sequence"] > spectra_after
            ]
        return {"packets": packets, "spectra": spectra}

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            if self._latest is None:
                snapshot: dict[str, object] = {
                    "sequence": 0,
                    "timestamp": None,
                    "channel": "--",
                    "bearing_degrees": None,
                    "bearing_status": "waiting",
                    "power_db": None,
                    "rx1_power_db": None,
                    "rx2_power_db": None,
                    "rx1_decoded_packets": 0,
                    "rx2_decoded_packets": 0,
                    "payload_hex": "",
                    "payload_text": "",
                }
            else:
                snapshot = self._measurement_data(self._latest)
            snapshot.update(
                {
                    "sdr_status": self._sdr_status,
                    "sdr_uri": self._sdr_uri,
                    "sdr_error": self._sdr_error,
                    "camera_frame_sequence": self._camera_frame_sequence,
                    "antenna": (
                        self.antenna_controller.snapshot()
                        if self.antenna_controller is not None
                        else {
                            "status": "disabled",
                            "error": None,
                            "angle": None,
                            "target_angle": None,
                            "angle_step_degrees": None,
                            "tracking_smoothing": None,
                            "auto_tracking": False,
                            "reverse_direction": False,
                            "direction_order_status": "disabled",
                            "heading": None,
                            "gps_fix": False,
                            "latitude": None,
                            "longitude": None,
                            "gps_url": None,
                            "speed_kmh": None,
                            "course": None,
                            "last_rx": None,
                        }
                    ),
                }
            )
            return snapshot

    def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("dashboard is already running")

        state = self
        page_path = Path(__file__).with_name("dashboard.html")
        manifest_path = Path(__file__).with_name("dashboard.webmanifest")

        class DashboardHandler(BaseHTTPRequestHandler):
            def _send_json(self, status: int, value: object) -> None:
                body = json.dumps(value, allow_nan=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _stream_camera(self) -> None:
                if state.camera_stream_url is None:
                    self.send_error(404)
                    return

                try:
                    upstream = urlopen(state.camera_stream_url, timeout=5)
                except (HTTPError, URLError, TimeoutError, OSError) as exc:
                    self._send_json(502, {"error": f"camera stream unavailable: {exc}"})
                    return

                with upstream:
                    content_type = upstream.headers.get("Content-Type")
                    if content_type is None:
                        content_type = "application/octet-stream"
                    boundary = upstream.headers.get_param("boundary")
                    tracker = (
                        MjpegFrameTracker(boundary, state.publish_camera_frame)
                        if boundary
                        else None
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    frame_counted = False
                    try:
                        while chunk := upstream.read1(8192):
                            if tracker is not None:
                                tracker.feed(chunk)
                            elif not frame_counted:
                                state.publish_camera_frame()
                                frame_counted = True
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    except (HTTPError, URLError, TimeoutError, OSError) as exc:
                        print(f"Camera stream interrupted: {exc}", flush=True)

            def do_GET(self) -> None:
                if self.path == "/api/config":
                    self._send_json(
                        200,
                        {
                            "camera_stream_url": state.camera_stream_url,
                            **state.receiver_configuration(),
                            "fixed_frequency_hz": state.fixed_frequency_hz,
                        },
                    )
                elif self.path == "/api/log":
                    self._send_json(200, {"records": state.signal_log_snapshot()})
                elif urlsplit(self.path).path == "/api/camera-stream":
                    self._stream_camera()
                elif self.path == "/api/state":
                    self._send_json(200, state.snapshot())
                elif urlsplit(self.path).path == "/api/history":
                    query = parse_qs(urlsplit(self.path).query)
                    try:
                        packets_after = int(query.get("packets_after", ["0"])[0])
                        spectra_after = int(query.get("spectra_after", ["0"])[0])
                        history = state.history_snapshot(
                            packets_after, spectra_after
                        )
                    except (IndexError, ValueError) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(200, history)
                elif self.path == "/api/calibration":
                    try:
                        points, persisted = state.load_calibration()
                    except RuntimeError as exc:
                        self._send_json(500, {"error": str(exc)})
                        return
                    self._send_json(
                        200,
                        {
                            "points": points,
                            "persisted": persisted,
                            "file": state.calibration_path.name,
                        },
                    )
                elif self.path in ("/", "/index.html"):
                    body = page_path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/manifest.webmanifest":
                    body = manifest_path.read_bytes()
                    self.send_response(200)
                    self.send_header(
                        "Content-Type", "application/manifest+json; charset=utf-8"
                    )
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                if path == "/api/receiver/mode":
                    try:
                        content_length = int(self.headers.get("Content-Length", ""))
                    except ValueError:
                        self._send_json(400, {"error": "Content-Length is required"})
                        return
                    if content_length <= 0 or content_length > state.MAX_REQUEST_BYTES:
                        self._send_json(400, {"error": "invalid request body"})
                        return
                    try:
                        value = json.loads(
                            self.rfile.read(content_length).decode("utf-8")
                        )
                        result = state.set_receiver_mode(
                            value.get("mode"),
                            value.get("frequency_hz"),
                        )
                    except (
                        UnicodeDecodeError,
                        json.JSONDecodeError,
                        ValueError,
                    ) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(202, result)
                    return
                if path == "/api/receiver/config":
                    try:
                        content_length = int(self.headers.get("Content-Length", ""))
                    except ValueError:
                        self._send_json(400, {"error": "Content-Length is required"})
                        return
                    if content_length <= 0:
                        self._send_json(400, {"error": "request body is empty"})
                        return
                    if content_length > state.MAX_REQUEST_BYTES:
                        self._send_json(413, {"error": "receiver request is too large"})
                        return
                    try:
                        value = json.loads(
                            self.rfile.read(content_length).decode("utf-8")
                        )
                        spacing, recalibrate = state.configure_receiver(value)
                    except (
                        UnicodeDecodeError,
                        json.JSONDecodeError,
                        ValueError,
                    ) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(
                        202,
                        {
                            "antenna_spacing_mm": spacing,
                            "recalibrate": recalibrate,
                        },
                    )
                    return
                if path == "/api/antenna/control":
                    if state.antenna_controller is None:
                        self._send_json(503, {"error": "antenna control is disabled"})
                        return
                    try:
                        content_length = int(self.headers.get("Content-Length", ""))
                    except ValueError:
                        self._send_json(400, {"error": "Content-Length is required"})
                        return
                    if content_length <= 0:
                        self._send_json(400, {"error": "request body is empty"})
                        return
                    if content_length > state.MAX_REQUEST_BYTES:
                        self._send_json(413, {"error": "antenna request is too large"})
                        return
                    try:
                        value = json.loads(
                            self.rfile.read(content_length).decode("utf-8")
                        )
                        if (
                            isinstance(value, dict)
                            and set(value) == {"auto_tracking"}
                        ):
                            state.antenna_controller.set_auto_tracking(
                                value["auto_tracking"]
                            )
                        elif isinstance(value, dict) and set(value) == {"angle"}:
                            state.antenna_controller.set_angle(value["angle"])
                        elif (
                            isinstance(value, dict)
                            and set(value) == {"angle_step_degrees"}
                        ):
                            state.antenna_controller.set_angle_step(
                                value["angle_step_degrees"]
                            )
                        elif (
                            isinstance(value, dict)
                            and set(value) == {"reverse_direction"}
                        ):
                            state.antenna_controller.set_reverse_direction(
                                value["reverse_direction"]
                            )
                        elif (
                            isinstance(value, dict)
                            and set(value) == {"tracking_smoothing"}
                        ):
                            state.antenna_controller.set_tracking_smoothing(
                                value["tracking_smoothing"]
                            )
                        else:
                            raise ValueError("antenna command is invalid")
                    except (
                        UnicodeDecodeError,
                        json.JSONDecodeError,
                        ValueError,
                    ) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self._send_json(
                        202, {"antenna": state.antenna_controller.snapshot()}
                    )
                    return
                if path != "/api/calibration":
                    self.send_error(404)
                    return
                try:
                    content_length = int(self.headers.get("Content-Length", ""))
                except ValueError:
                    self._send_json(400, {"error": "Content-Length is required"})
                    return
                if content_length <= 0:
                    self._send_json(400, {"error": "request body is empty"})
                    return
                if content_length > state.MAX_REQUEST_BYTES:
                    self._send_json(413, {"error": "calibration request is too large"})
                    return
                try:
                    value = json.loads(self.rfile.read(content_length).decode("utf-8"))
                    points = state.save_calibration(value)
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except RuntimeError as exc:
                    self._send_json(500, {"error": str(exc)})
                    return
                self._send_json(
                    200,
                    {
                        "points": points,
                        "persisted": True,
                        "file": state.calibration_path.name,
                    },
                )

            def log_message(self, _format: str, *args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), DashboardHandler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="direction-dashboard",
            daemon=True,
        )
        self._thread.start()
        url = f"http://127.0.0.1:{self.port}/"
        print(f"Direction dashboard: {url}", flush=True)
        if self.open_browser:
            webbrowser.open(url)

    def close(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join()
        self._server = None
        self._thread = None

from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from direction_finder.antenna import AntennaController, nmea_to_deg, parse_telemetry


_settings_directory = TemporaryDirectory()
_constructor_patcher = None


def setUpModule():
    global _constructor_patcher
    original_init = AntennaController.__init__

    def isolated_init(controller, device_name="ESP32 Servo", settings_path=None):
        if settings_path is None:
            settings_path = Path(_settings_directory.name) / "antenna_settings.json"
        original_init(controller, device_name=device_name, settings_path=settings_path)

    _constructor_patcher = patch.object(
        AntennaController,
        "__init__",
        isolated_init,
    )
    _constructor_patcher.start()


def tearDownModule():
    global _constructor_patcher
    if _constructor_patcher is not None:
        _constructor_patcher.stop()
    _settings_directory.cleanup()


class IsolatedAntennaSettingsMixin:
    def setUp(self):
        global _settings_directory
        _settings_directory.cleanup()
        _settings_directory = TemporaryDirectory()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        global _settings_directory
        _settings_directory.cleanup()
        _settings_directory = TemporaryDirectory()


class AntennaControllerTests(IsolatedAntennaSettingsMixin, unittest.TestCase):
    def test_auto_tracking_turns_from_broadside_and_holds_during_packet_loss(self):
        controller = AntennaController()
        controller._set_status("connected")

        with patch("direction_finder.antenna.time.monotonic", side_effect=[100.0, 101.0]):
            controller.update_bearing(30.0)
            controller.update_bearing(None)
            self.assertEqual(controller.snapshot()["target_angle"], 94.0)
            controller._handle_line("OK: 94.0")
            for _ in range(5):
                controller.update_bearing(20.0)
        self.assertEqual(controller.snapshot()["target_angle"], 98.0)
        self.assertEqual(controller.snapshot()["direction_order_status"], "rx1_rx2")

    def test_auto_tracking_reverses_when_probe_increases_bearing_error(self):
        controller = AntennaController()
        controller._set_status("connected")

        with patch("direction_finder.antenna.time.monotonic", side_effect=[100.0, 101.0]):
            controller.update_bearing(20.0)
            self.assertEqual(controller.snapshot()["target_angle"], 94.0)
            controller._handle_line("OK: 94.0")
            for _ in range(5):
                controller.update_bearing(40.0)

        self.assertEqual(controller.snapshot()["direction_order_status"], "rx2_rx1")
        self.assertEqual(controller.snapshot()["target_angle"], 90.0)

    def test_auto_tracking_stops_if_probe_cannot_determine_antenna_order(self):
        controller = AntennaController()
        controller._set_status("connected")

        with patch("direction_finder.antenna.time.monotonic", side_effect=[100.0]):
            controller.update_bearing(10.0)
        controller._handle_line("OK: 93.0")
        for _ in range(5):
            controller.update_bearing(10.0)

        self.assertEqual(controller.snapshot()["direction_order_status"], "uncertain")
        self.assertEqual(controller.snapshot()["target_angle"], 93.0)

    def test_auto_tracking_converges_from_both_sides_without_running_to_limits(self):
        for source_angle, bearing_for_angle, expected_order in (
            (120.0, lambda angle: 120.0 - angle, "rx1_rx2"),
            (60.0, lambda angle: angle - 60.0, "rx2_rx1"),
        ):
            controller = AntennaController()
            controller._set_status("connected")
            servo_angle = 90.0
            clock = iter(100.0 + index * 0.1 for index in range(1000))

            with patch(
                "direction_finder.antenna.time.monotonic",
                side_effect=lambda: next(clock),
            ):
                for _ in range(500):
                    bearing = bearing_for_angle(servo_angle)
                    controller.update_bearing(bearing)
                    target = controller.snapshot()["target_angle"]
                    if target is not None and target != servo_angle:
                        controller._handle_line(f"OK: {target}")
                        servo_angle = target
                    if (
                        controller.snapshot()["direction_order_status"]
                        == expected_order
                        and abs(servo_angle - source_angle) <= 5
                    ):
                        break

            self.assertEqual(
                controller.snapshot()["direction_order_status"],
                expected_order,
            )
            self.assertLessEqual(abs(servo_angle - source_angle), 5)
            self.assertGreater(servo_angle, 0)
            self.assertLess(servo_angle, 180)

    def test_angle_step_is_configurable_and_quantizes_manual_commands(self):
        controller = AntennaController()

        self.assertEqual(controller.set_angle_step(5), 5.0)
        self.assertEqual(controller.set_angle(123), 125.0)
        self.assertEqual(controller.snapshot()["angle_step_degrees"], 5.0)
        with self.assertRaises(ValueError):
            controller.set_angle_step(0.3)

    def test_servo_settings_persist_across_sessions(self):
        with TemporaryDirectory() as directory:
            settings_path = Path(directory) / "antenna_settings.json"
            first = AntennaController(settings_path=settings_path)
            first.set_angle_step(0.5)
            first.set_tracking_smoothing(0.1)
            first.set_auto_tracking(False)
            first.set_reverse_direction(True)

            restored = AntennaController(settings_path=settings_path)
            state = restored.snapshot()
            self.assertEqual(state["angle_step_degrees"], 0.5)
            self.assertEqual(state["tracking_smoothing"], 0.1)

    def test_tracking_smoothing_is_configurable(self):
        controller = AntennaController()

        self.assertEqual(controller.set_tracking_smoothing(0.1), 0.1)
        self.assertEqual(controller.snapshot()["tracking_smoothing"], 0.1)
        with self.assertRaises(ValueError):
            controller.set_tracking_smoothing(0.3)

    def test_servo_stays_within_travel_limits(self):
        controller = AntennaController()
        controller._handle_line("STATUS: angle=179.0 uptime=2.0s")
        controller._direction_order_status = "rx1_rx2"

        with patch(
            "direction_finder.antenna.time.monotonic",
            side_effect=[float(value) for value in range(100, 110)],
        ):
            controller.update_bearing(90.0)
            self.assertEqual(controller.snapshot()["target_angle"], 180.0)
            controller._handle_line("OK: 180.0")
            for _ in range(9):
                controller.update_bearing(-90.0)
                target = controller.snapshot()["target_angle"]
                self.assertGreaterEqual(target, 0)
                self.assertLessEqual(target, 180)
                if target != controller.snapshot()["angle"]:
                    controller._handle_line(f"OK: {target}")

    def test_auto_tracking_ignores_small_bearing_jitter(self):
        controller = AntennaController()
        controller._set_status("connected")

        controller.update_bearing(1.5)
        controller.update_bearing(-1.5)

        self.assertIsNone(controller.snapshot()["target_angle"])

    def test_manual_angle_disables_tracking_and_validates_range(self):
        controller = AntennaController()

        self.assertEqual(controller.set_angle(45.4), 45.0)
        controller.update_bearing(20.0)
        self.assertFalse(controller.snapshot()["auto_tracking"])
        self.assertEqual(controller.snapshot()["target_angle"], 45.0)
        with self.assertRaises(ValueError):
            controller.set_angle(float("nan"))

    def test_reverse_servo_direction_changes_tracking_sign(self):
        controller = AntennaController()
        controller._set_status("connected")
        controller.set_reverse_direction(True)

        controller.update_bearing(10.0)

        self.assertEqual(controller.snapshot()["target_angle"], 87.0)

    def test_telemetry_parses_compass_and_signed_nmea_coordinates(self):
        telemetry = parse_telemetry(
            "UP:12.0s | GPS: FIX 5026.9520N,03027.4020E "
            "spd=1.5kt crs=93.0 | HDG: 270.0deg"
        )

        self.assertTrue(telemetry["fix"])
        self.assertAlmostEqual(telemetry["lat"], 50.4492)
        self.assertAlmostEqual(telemetry["lon"], 30.4567)
        self.assertEqual(telemetry["heading"], 270.0)
        self.assertAlmostEqual(telemetry["speed_kmh"], 2.8)
        self.assertEqual(nmea_to_deg("9000.001", "N"), None)
        self.assertEqual(nmea_to_deg("18100.000", "E"), None)
        self.assertAlmostEqual(nmea_to_deg("5026.952", "S"), -50.4492)

    def test_status_and_ok_lines_update_servo_position(self):
        controller = AntennaController()

        controller._handle_line("STATUS: angle=73.5 uptime=12.0s")
        self.assertEqual(controller.snapshot()["angle"], 73.5)
        controller._handle_line("OK: 80.0")
        self.assertEqual(controller.snapshot()["angle"], 80.0)


class AntennaReconnectTests(IsolatedAntennaSettingsMixin, unittest.IsolatedAsyncioTestCase):
    async def test_ble_link_scans_and_reconnects_after_disconnect(self):
        controller = AntennaController()
        controller.set_angle(123.4)
        clients = []
        writes = []
        scan_count = 0

        class FakeClient:
            def __init__(self, _device, timeout):
                self.is_connected = False
                self.notify = None
                self.number = len(clients) + 1
                clients.append(self)

            async def __aenter__(self):
                self.is_connected = True
                return self

            async def __aexit__(self, *_args):
                self.is_connected = False

            async def start_notify(self, _uuid, callback):
                self.notify = callback

            async def write_gatt_char(self, _uuid, data, response):
                writes.append((data, response))
                if data == b"PING\n":
                    self.notify(None, b"PONG 1.0s\n")
                    if self.number == 1:
                        self.is_connected = False
                    else:
                        controller._stop.set()

        async def discover(timeout):
            nonlocal scan_count
            scan_count += 1
            return [SimpleNamespace(name="ESP32 Servo")]

        with (
            patch("direction_finder.antenna.BLE_RECONNECT_INITIAL_SECONDS", 0.01),
            patch("direction_finder.antenna.BleakScanner.discover", side_effect=discover),
            patch("direction_finder.antenna.BleakClient", FakeClient),
        ):
            await controller._connection_loop()

        self.assertEqual(scan_count, 2)
        self.assertEqual(len(clients), 2)
        self.assertIn((b"123\n", True), writes)
        self.assertEqual(controller.snapshot()["status"], "disconnected")


if __name__ == "__main__":
    unittest.main()

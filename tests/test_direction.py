import unittest

import numpy as np

from direction_finder.decoder import (
    SPEED_OF_LIGHT,
    estimate_bearing_degrees,
    estimate_phase_difference,
)


class DirectionEstimateTests(unittest.TestCase):
    def test_estimates_rx2_relative_phase(self):
        sample_count = 512
        phase = np.linspace(0, 8 * np.pi, sample_count)
        rx1 = np.exp(1j * phase).astype(np.complex64)
        expected_phase = 0.6
        rx2 = (rx1 * np.exp(1j * expected_phase)).astype(np.complex64)

        measured = estimate_phase_difference(rx1, rx2, 20, 400)

        self.assertIsNotNone(measured)
        self.assertAlmostEqual(measured, expected_phase, places=5)

    def test_compensates_one_sample_skew_between_rx_channels(self):
        sample_count = 12_000
        samples_per_bit = 1_200_000 / 250_000
        rng = np.random.default_rng(41)
        bits = rng.integers(
            0, 2, size=int(np.ceil(sample_count / samples_per_bit))
        )
        bit_indices = np.floor(
            np.arange(sample_count) / samples_per_bit
        ).astype(int)
        frequencies = np.where(bits[bit_indices], 150_000, -150_000)
        phase = np.zeros(sample_count)
        phase[1:] = np.cumsum(2 * np.pi * frequencies[:-1] / 1_200_000)
        signal = np.exp(1j * phase).astype(np.complex64)
        expected_phase = 0.7
        rx2 = np.empty_like(signal)
        rx2[0] = signal[0] * np.exp(1j * expected_phase)
        rx2[1:] = signal[:-1] * np.exp(1j * expected_phase)

        measured = estimate_phase_difference(signal, rx2, 100, 1_152)

        self.assertIsNotNone(measured)
        self.assertAlmostEqual(measured, expected_phase, places=5)

    def test_bearing_uses_broadside_calibration(self):
        frequency = 2_446_000_000
        spacing = 0.023
        calibration = 0.4
        target_angle = 30
        phase_limit = 2 * np.pi * spacing * frequency / SPEED_OF_LIGHT
        measured_phase = calibration - phase_limit * np.sin(np.radians(target_angle))

        bearing = estimate_bearing_degrees(
            measured_phase, frequency, spacing, calibration
        )

        self.assertIsNotNone(bearing)
        self.assertAlmostEqual(bearing, target_angle, places=5)

    def test_bearing_rejects_phase_outside_array_limit(self):
        bearing = estimate_bearing_degrees(2.0, 2_446_000_000, 0.023)

        self.assertIsNone(bearing)

    def test_bearing_rejects_ambiguous_spacing(self):
        with self.assertRaises(ValueError):
            estimate_bearing_degrees(0.1, 2_446_000_000, 0.1)


if __name__ == "__main__":
    unittest.main()

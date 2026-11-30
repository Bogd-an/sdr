import unittest

import numpy as np

from direction_finder.decoder import ADDRESS, BIT_RATE, PAYLOAD_SIZE, SAMPLE_RATE, decode_iq
from direction_finder.protocol import bits_from_bytes, crc16_nrf24


class Nrf24DecoderTests(unittest.TestCase):
    @staticmethod
    def make_iq_signal(payload):
        crc = crc16_nrf24(ADDRESS[::-1] + payload)
        bits = np.asarray(
            [1, 0] * 4
            + list(bits_from_bytes(ADDRESS))
            + list(bits_from_bytes(payload))
            + list(bits_from_bytes(crc.to_bytes(2, "big"))),
            dtype=np.uint8,
        )
        samples_per_bit = SAMPLE_RATE / BIT_RATE
        sample_indices = np.arange(
            int(np.ceil((len(bits) + 16) * samples_per_bit))
        )
        bit_indices = np.floor(
            (sample_indices - 8 * samples_per_bit) / samples_per_bit
        ).astype(int)
        active = (bit_indices >= 0) & (bit_indices < len(bits))
        frequencies = np.zeros(len(sample_indices), dtype=np.float64)
        frequencies[active] = np.where(
            bits[bit_indices[active]] == 1, 150_000, -150_000
        )
        phase = np.empty(len(sample_indices), dtype=np.float64)
        phase[0] = 0
        phase[1:] = np.cumsum(
            2 * np.pi * frequencies[:-1] / SAMPLE_RATE
        )
        return np.exp(1j * phase).astype(np.complex64)

    def test_decodes_packet_at_dual_rx_default_sample_rate(self):
        payload = bytes(range(PAYLOAD_SIZE))
        crc = crc16_nrf24(ADDRESS[::-1] + payload)
        bits = np.asarray(
            [1, 0] * 4
            + list(bits_from_bytes(ADDRESS))
            + list(bits_from_bytes(payload))
            + list(bits_from_bytes(crc.to_bytes(2, "big"))),
            dtype=np.uint8,
        )

        samples_per_bit = SAMPLE_RATE / BIT_RATE
        lead_samples = 8 * samples_per_bit
        sample_indices = np.arange(
            int(np.ceil((len(bits) + 16) * samples_per_bit))
        )
        bit_indices = np.floor(
            (sample_indices - lead_samples) / samples_per_bit
        ).astype(int)
        active = (bit_indices >= 0) & (bit_indices < len(bits))
        frequencies = np.zeros(len(sample_indices), dtype=np.float64)
        frequencies[active] = np.where(
            bits[bit_indices[active]] == 1, 150_000, -150_000
        )
        phase = np.empty(len(sample_indices), dtype=np.float64)
        phase[0] = 0
        phase[1:] = np.cumsum(2 * np.pi * frequencies[:-1] / SAMPLE_RATE)
        samples = np.exp(1j * phase).astype(np.complex64)

        packets = decode_iq(samples)

        self.assertTrue(any(packet.payload == payload for packet in packets))

    def test_decodes_noisy_packet_by_integrating_bit_centers(self):
        payload = bytes(range(PAYLOAD_SIZE))
        signal = self.make_iq_signal(payload)
        rng = np.random.default_rng(0)
        noise = np.sqrt(10 ** (-1) / 2) * (
            rng.normal(size=len(signal)) + 1j * rng.normal(size=len(signal))
        )

        packets = decode_iq(signal + noise)

        self.assertTrue(any(packet.payload == payload for packet in packets))

    def test_decodes_weaker_channel_signal_with_noise(self):
        payload = bytes(range(PAYLOAD_SIZE))
        signal = self.make_iq_signal(payload)
        rng = np.random.default_rng(0)
        noise = np.sqrt(10 ** (-1) / 2) * (
            rng.normal(size=len(signal)) + 1j * rng.normal(size=len(signal))
        )

        packets = decode_iq(0.6 * signal + noise)

        self.assertTrue(any(packet.payload == payload for packet in packets))


if __name__ == "__main__":
    unittest.main()

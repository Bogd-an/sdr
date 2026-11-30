"""Incremental decoding of nRF24 IQ streams in bounded windows."""

import numpy as np

from .decoder import ADDRESS, BIT_RATE, PAYLOAD_SIZE, SAMPLE_RATE, decode_iq
from .protocol import Packet


class Nrf24StreamDecoder:
    def __init__(
        self,
        sample_rate: float = SAMPLE_RATE,
        bit_rate: float = BIT_RATE,
        address: bytes = ADDRESS,
        payload_size: int = PAYLOAD_SIZE,
        window_seconds: float = 0.25,
    ):
        if sample_rate <= 0 or bit_rate <= 0 or window_seconds <= 0:
            raise ValueError("sample_rate, bit_rate, and window_seconds must be positive")
        if len(address) != 5:
            raise ValueError("nRF24 address must be exactly 5 bytes")
        if not 1 <= payload_size <= 32:
            raise ValueError("static payload size must be between 1 and 32 bytes")

        self.sample_rate = float(sample_rate)
        self.bit_rate = float(bit_rate)
        self.address = address
        self.payload_size = payload_size
        self.window_samples = int(self.sample_rate * window_seconds)
        self.overlap_samples = int(self.sample_rate * 0.003)
        if self.window_samples <= 0 or self.overlap_samples <= 0:
            raise ValueError("window_seconds is too small")

        self.buffer = np.empty(0, dtype=np.complex64)
        self.sample_offset = 0
        self.last_packet_sample = -1
        self.min_packet_spacing = int(2 * self.sample_rate / self.bit_rate)

    def feed(self, samples: np.ndarray) -> list[Packet]:
        if samples.size:
            self.buffer = np.concatenate((self.buffer, samples))

        packets: list[Packet] = []
        window_with_overlap = self.window_samples + self.overlap_samples
        while len(self.buffer) >= window_with_overlap:
            packets.extend(self._decode_window(self.buffer[:window_with_overlap]))
            self.buffer = self.buffer[self.window_samples :]
            self.sample_offset += self.window_samples
        return packets

    def flush(self) -> list[Packet]:
        packets = self._decode_window(self.buffer) if self.buffer.size else []
        self.buffer = np.empty(0, dtype=np.complex64)
        return packets

    def _decode_window(self, samples: np.ndarray) -> list[Packet]:
        decoded = decode_iq(
            samples,
            self.sample_rate,
            self.bit_rate,
            self.address,
            self.payload_size,
        )
        packets = []
        for packet in decoded:
            sample_index = self.sample_offset + packet.sample_index
            if (
                self.last_packet_sample >= 0
                and sample_index - self.last_packet_sample <= self.min_packet_spacing
            ):
                continue
            self.last_packet_sample = sample_index
            packets.append(Packet(sample_index, packet.payload))
        return packets

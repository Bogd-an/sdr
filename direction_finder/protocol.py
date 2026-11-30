"""Static nRF24 packet framing, address matching, and CRC validation."""

from dataclasses import dataclass

import numpy as np


PREAMBLE_BITS = 8
ADDRESS_BITS = 40
CRC_BITS = 16


@dataclass(frozen=True)
class Packet:
    sample_index: int
    payload: bytes


def bits_from_bytes(data: bytes, *, lsb_first: bool = False) -> tuple[int, ...]:
    bit_positions = range(8) if lsb_first else range(7, -1, -1)
    return tuple((byte >> bit) & 1 for byte in data for bit in bit_positions)


def bits_to_bytes(bits: np.ndarray, *, lsb_first: bool = False) -> bytes:
    if len(bits) % 8:
        raise ValueError("bit sequence length must be a multiple of 8")
    values = bytearray()
    for start in range(0, len(bits), 8):
        byte = 0
        for index, bit in enumerate(bits[start : start + 8]):
            shift = index if lsb_first else 7 - index
            byte |= int(bit) << shift
        values.append(byte)
    return bytes(values)


def address_patterns(address: bytes) -> tuple[tuple[int, ...], ...]:
    patterns = {
        bits_from_bytes(candidate, lsb_first=lsb_first)
        for candidate in (address, address[::-1])
        for lsb_first in (False, True)
    }
    return tuple(sorted(patterns))


def crc16_nrf24(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        for shift in range(7, -1, -1):
            feedback = ((crc >> 15) & 1) ^ ((byte >> shift) & 1)
            crc = (crc << 1) & 0xFFFF
            if feedback:
                crc ^= 0x1021
    return crc


def preamble_starts(bits: np.ndarray) -> np.ndarray:
    if len(bits) < PREAMBLE_BITS:
        return np.empty(0, dtype=np.int64)
    alternating = bits[:-7] != bits[1:-6]
    for offset in range(2, PREAMBLE_BITS):
        same_as_first = offset % 2 == 0
        comparison = bits[:-7] == bits[offset : offset + len(bits) - 7]
        alternating &= comparison if same_as_first else ~comparison
    return np.flatnonzero(alternating)


def decode_frame(
    bits: np.ndarray,
    start: int,
    sample_index: int,
    patterns: tuple[tuple[int, ...], ...],
    address: bytes,
    payload_size: int,
) -> Packet | None:
    frame_start = start + PREAMBLE_BITS
    payload_start = frame_start + ADDRESS_BITS
    payload_end = payload_start + payload_size * 8
    frame_end = payload_end + CRC_BITS
    if frame_end > len(bits):
        return None

    address_bits = bits[frame_start:payload_start]
    if not any(
        np.array_equal(address_bits, np.asarray(pattern, dtype=np.uint8))
        for pattern in patterns
    ):
        return None

    payload = bits_to_bytes(bits[payload_start:payload_end])
    received_crc = int.from_bytes(bits_to_bytes(bits[payload_end:frame_end]), "big")
    if received_crc != crc16_nrf24(address[::-1] + payload):
        return None
    return Packet(sample_index, payload)

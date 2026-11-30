"""Recover static nRF24 packets from complex IQ samples."""

import math

import numpy as np

from .protocol import (
    ADDRESS_BITS,
    CRC_BITS,
    PREAMBLE_BITS,
    Packet,
    address_patterns,
    decode_frame,
    preamble_starts,
)


BIT_RATE = 250_000
SAMPLE_RATE = 1_200_000
CHANNEL = 46
ADDRESS = bytes.fromhex("e1f0f0f0f0")
PAYLOAD_SIZE = 22
SPEED_OF_LIGHT = 299_792_458.0


def decode_iq(
    samples: np.ndarray,
    sample_rate: float = SAMPLE_RATE,
    bit_rate: float = BIT_RATE,
    address: bytes = ADDRESS,
    payload_size: int = PAYLOAD_SIZE,
) -> list[Packet]:
    """Recover address- and CRC-validated static payloads from complex IQ."""
    if sample_rate <= 0 or bit_rate <= 0:
        raise ValueError("sample_rate and bit_rate must be positive")
    if len(address) != 5:
        raise ValueError("nRF24 address must be exactly 5 bytes")
    if not 1 <= payload_size <= 32:
        raise ValueError("static payload size must be between 1 and 32 bytes")

    samples_per_bit = sample_rate / bit_rate
    frame_bits = PREAMBLE_BITS + ADDRESS_BITS + payload_size * 8 + CRC_BITS
    if len(samples) < int(samples_per_bit * frame_bits):
        return []

    differential = samples[1:] * np.conj(samples[:-1])
    patterns = address_patterns(address)
    found: list[Packet] = []
    for phase in range(int(np.ceil(samples_per_bit))):
        bit_count = int((len(differential) - phase) / samples_per_bit) - 1
        if bit_count < frame_bits:
            continue
        indices = np.rint(
            phase + (np.arange(bit_count, dtype=np.float64) + 0.5) * samples_per_bit
        ).astype(np.int64)
        integration_radius = min(2, max(1, int(np.ceil(samples_per_bit / 4))))
        if (
            indices[0] - integration_radius < 0
            or indices[-1] + integration_radius >= len(differential)
        ):
            continue
        bit_differential = np.zeros(len(indices), dtype=np.complex128)
        for offset in range(-integration_radius, integration_radius + 1):
            bit_differential += differential[indices + offset]
        levels = np.angle(bit_differential) * sample_rate / (2 * np.pi)
        low, high = np.percentile(levels, (10, 90))
        if not np.isfinite(low + high) or high - low < 1:
            continue
        threshold = (low + high) / 2
        for invert in (False, True):
            bits = (levels > threshold).astype(np.uint8)
            if invert:
                bits ^= 1
            for start in preamble_starts(bits):
                if start + frame_bits > len(bits):
                    continue
                sample_index = int(round(phase + start * samples_per_bit))
                packet = decode_frame(
                    bits, int(start), sample_index, patterns, address, payload_size
                )
                if packet is not None:
                    found.append(packet)

    found.sort(key=lambda packet: packet.sample_index)
    unique: list[Packet] = []
    for packet in found:
        if (
            unique
            and packet.sample_index - unique[-1].sample_index < samples_per_bit * 2
        ):
            continue
        unique.append(packet)
    return unique


def estimate_phase_difference(
    rx1: np.ndarray,
    rx2: np.ndarray,
    sample_index: int,
    window_samples: int,
    max_lag_samples: int = 8,
) -> float | None:
    """Estimate RX2-to-RX1 phase while compensating small RX sample skew."""
    if rx1.shape != rx2.shape:
        raise ValueError("RX1 and RX2 sample arrays must have the same shape")
    if sample_index < 0 or window_samples <= 0:
        raise ValueError("sample_index must be non-negative and window_samples positive")
    if max_lag_samples < 0:
        raise ValueError("max_lag_samples must be non-negative")
    end = sample_index + window_samples
    if end > len(rx1):
        return None

    window_rx1 = rx1[sample_index:end]
    window_rx2 = rx2[sample_index:end]
    best_coherence = -1.0
    best_phase = None
    for lag_magnitude in range(max_lag_samples + 1):
        lags = (0,) if lag_magnitude == 0 else (-lag_magnitude, lag_magnitude)
        for lag in lags:
            if lag > 0:
                channel_1 = window_rx1[:-lag]
                channel_2 = window_rx2[lag:]
            elif lag < 0:
                channel_1 = window_rx1[-lag:]
                channel_2 = window_rx2[:lag]
            else:
                channel_1 = window_rx1
                channel_2 = window_rx2

            products = channel_2 * np.conj(channel_1)
            magnitudes = np.abs(products)
            valid = magnitudes > np.finfo(np.float32).tiny
            if not np.any(valid):
                continue

            products = products[valid]
            coherence = abs(np.sum(products)) / np.sqrt(
                np.sum(np.abs(channel_1[valid]) ** 2)
                * np.sum(np.abs(channel_2[valid]) ** 2)
            )
            if coherence > best_coherence + 0.005:
                best_coherence = float(coherence)
                best_phase = float(np.angle(np.sum(products)))

    if best_phase is None or best_coherence < 0.1:
        return None
    return best_phase


def estimate_bearing_degrees(
    phase_difference: float,
    frequency: float,
    antenna_spacing_m: float,
    calibration_phase: float = 0.0,
) -> float | None:
    """Return broadside-relative bearing, positive toward the RX2 side."""
    if frequency <= 0 or antenna_spacing_m <= 0:
        raise ValueError("frequency and antenna_spacing_m must be positive")
    if not all(
        math.isfinite(value)
        for value in (phase_difference, calibration_phase, frequency, antenna_spacing_m)
    ):
        raise ValueError("phase, frequency, and antenna spacing must be finite")

    wavelength = SPEED_OF_LIGHT / frequency
    if antenna_spacing_m > wavelength / 2:
        raise ValueError("antenna spacing must not exceed half the wavelength")
    phase_limit = 2 * math.pi * antenna_spacing_m / wavelength
    corrected_phase = (phase_difference - calibration_phase + math.pi) % (
        2 * math.pi
    ) - math.pi
    sine = -corrected_phase / phase_limit
    if abs(sine) > 1:
        return None
    return math.degrees(math.asin(sine))

"""PlutoSDR receiver and terminal output for static nRF24 payloads."""

import argparse
import math
import signal
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Protocol

import numpy as np

from .decoder import (
    ADDRESS,
    BIT_RATE,
    CHANNEL,
    PAYLOAD_SIZE,
    SAMPLE_RATE,
    SPEED_OF_LIGHT,
    estimate_bearing_degrees,
    estimate_phase_difference,
)
from .protocol import ADDRESS_BITS, CRC_BITS, PREAMBLE_BITS, Packet
from .stream import Nrf24StreamDecoder

GY87_STRUCT = struct.Struct("<hhhhhhhhhHH")
RP2040_STRUCT = struct.Struct("<II")
DEFAULT_URI = "ip:192.168.2.1"
DEFAULT_URI_CANDIDATES = (DEFAULT_URI, "ip:192.168.3.3")
DEFAULT_RX_BUFFER_SIZE = 8_192
DEFAULT_DECODE_WINDOW_MS = 10.0
SDR_RECONNECT_INTERVAL_SECONDS = 3.0
SPECTRUM_FFT_SIZE = 512
SPECTRUM_INTERVAL_SECONDS = 0.2


class PlutoDevice(Protocol):
    rx_enabled_channels: list[int]
    sample_rate: int
    rx_rf_bandwidth: int
    rx_lo: int
    gain_control_mode_chan0: str
    gain_control_mode_chan1: str
    rx_hardwaregain_chan0: float
    rx_hardwaregain_chan1: float
    rx_buffer_size: int

    def rx(self) -> object: ...

    def rx_destroy_buffer(self) -> None: ...


@dataclass(frozen=True)
class ReceiverMeasurement:
    sequence: int
    timestamp: float
    channel: str
    bearing_degrees: float | None
    bearing_status: str
    power_db: float | None
    rx1_power_db: float | None = None
    rx2_power_db: float | None = None
    rx1_decoded_packets: int = 0
    rx2_decoded_packets: int = 0
    payload_hex: str = ""
    payload_text: str = ""


class AutoGainCalibrator:
    sample_count = 20
    target_tolerance_db = 2.0
    max_adjustment_db = 6.0
    max_adjustments = 4
    settling_packets = 3

    def __init__(
        self,
        gain_rx1: float,
        gain_rx2: float,
        apply_gains: Callable[[float, float], None],
        active: bool = True,
    ):
        self.gain_rx1 = gain_rx1
        self.gain_rx2 = gain_rx2
        self.apply_gains = apply_gains
        self.samples: list[float] = []
        self.adjustments = 0
        self.settling_remaining = 0
        self.complete = not active

    def reset(self) -> None:
        self.samples.clear()
        self.adjustments = 0
        self.settling_remaining = 0
        self.complete = False

    def observe(
        self, rx1_power_db: float | None, rx2_power_db: float | None
    ) -> str | None:
        if self.complete:
            return None
        if self.settling_remaining:
            self.settling_remaining -= 1
            return "gain-settling"
        if rx1_power_db is None or rx2_power_db is None:
            return f"gain-calibrating({len(self.samples)}/{self.sample_count})"

        self.samples.append(rx1_power_db - rx2_power_db)
        if len(self.samples) < self.sample_count:
            return f"gain-calibrating({len(self.samples)}/{self.sample_count})"

        offset_db = float(np.median(self.samples))
        self.samples.clear()
        if abs(offset_db) <= self.target_tolerance_db:
            self.complete = True
            self._report(f"levels balanced ({offset_db:+.1f} dB)")
            return None
        if self.adjustments >= self.max_adjustments:
            self.complete = True
            self._report(
                f"stopped after {self.adjustments} adjustments "
                f"({offset_db:+.1f} dB residual)"
            )
            return None

        adjustment = min(abs(offset_db), self.max_adjustment_db)
        gain_rx1 = self.gain_rx1
        gain_rx2 = self.gain_rx2
        if offset_db > 0:
            increase_rx2 = min(adjustment, 73 - gain_rx2)
            gain_rx2 += increase_rx2
            gain_rx1 -= min(adjustment - increase_rx2, gain_rx1)
        else:
            increase_rx1 = min(adjustment, 73 - gain_rx1)
            gain_rx1 += increase_rx1
            gain_rx2 -= min(adjustment - increase_rx1, gain_rx2)

        if gain_rx1 == self.gain_rx1 and gain_rx2 == self.gain_rx2:
            self.complete = True
            self._report(f"cannot correct remaining {offset_db:+.1f} dB offset")
            return None

        try:
            self.apply_gains(gain_rx1, gain_rx2)
        except OSError as exc:
            self.complete = True
            print(
                "Auto gain calibration stopped: "
                f"could not set Pluto RX gain: {exc}",
                flush=True,
            )
            return "gain-calibration-error"
        self.gain_rx1 = gain_rx1
        self.gain_rx2 = gain_rx2
        self.adjustments += 1
        self.settling_remaining = self.settling_packets
        print(
            "Auto gain calibration: "
            f"RX1={gain_rx1:g} dB RX2={gain_rx2:g} dB; "
            f"measured offset={offset_db:+.1f} dB",
            flush=True,
        )
        return "gain-adjusted"

    def _report(self, result: str) -> None:
        print(
            "Auto gain calibration complete: "
            f"RX1={self.gain_rx1:g} dB RX2={self.gain_rx2:g} dB; {result}. "
            f"Reuse with --gain-rx1 {self.gain_rx1:g} "
            f"--gain-rx2 {self.gain_rx2:g}.",
            flush=True,
        )


def format_packet(packet: Packet, payload_format: str = "auto") -> str:
    payload = packet.payload
    n = len(payload)

    if payload_format not in ("auto", "raw", "rp2040", "gy87"):
        raise ValueError(f"unsupported payload format: {payload_format}")

    if payload_format == "raw":
        return f"nRF24 payload[{n}]=0x{payload.hex()}"

    if payload_format == "gy87":
        if n != GY87_STRUCT.size:
            return f"nRF24 payload[{n}]=0x{payload.hex()} (expected {GY87_STRUCT.size}B for gy87)"
        (
            ax_mg, ay_mg, az_mg,
            gx_dps10, gy_dps10, gz_dps10,
            mx_mgaus, my_mgaus, mz_mgaus,
            temp_c100, press_hpa10,
        ) = GY87_STRUCT.unpack(payload)
        return (
            f"ax={ax_mg}mg ay={ay_mg}mg az={az_mg}mg "
            f"gx={gx_dps10 / 10:.1f}dps gy={gy_dps10 / 10:.1f}dps gz={gz_dps10 / 10:.1f}dps "
            f"mx={mx_mgaus}mG my={my_mgaus}mG mz={mz_mgaus}mG "
            f"temp={temp_c100 / 100:.2f}C press={press_hpa10 / 10:.1f}hPa"
        )

    if payload_format == "rp2040":
        if n != RP2040_STRUCT.size:
            return f"nRF24 payload[{n}]=0x{payload.hex()} (expected {RP2040_STRUCT.size}B for rp2040)"
        timestamp_ms, count = RP2040_STRUCT.unpack(payload)
        return f"ms={timestamp_ms} count={count}"

    # payload_format == "auto"
    if n == GY87_STRUCT.size:
        (
            ax_mg, ay_mg, az_mg,
            gx_dps10, gy_dps10, gz_dps10,
            mx_mgaus, my_mgaus, mz_mgaus,
            temp_c100, press_hpa10,
        ) = GY87_STRUCT.unpack(payload)
        return (
            f"ax={ax_mg}mg ay={ay_mg}mg az={az_mg}mg "
            f"gx={gx_dps10 / 10:.1f}dps gy={gy_dps10 / 10:.1f}dps gz={gz_dps10 / 10:.1f}dps "
            f"mx={mx_mgaus}mG my={my_mgaus}mG mz={mz_mgaus}mG "
            f"temp={temp_c100 / 100:.2f}C press={press_hpa10 / 10:.1f}hPa"
        )

    if n == RP2040_STRUCT.size:
        timestamp_ms, count = RP2040_STRUCT.unpack(payload)
        return f"ms={timestamp_ms} count={count}"

    return f"nRF24 payload[{n}]=0x{payload.hex()}"


class PacketPrintSink:
    def __init__(
        self,
        sample_rate=SAMPLE_RATE,
        bit_rate=BIT_RATE,
        address=ADDRESS,
        payload_size=PAYLOAD_SIZE,
        payload_format="auto",
        frequency=(2400 + CHANNEL) * 1e6,
        antenna_spacing_mm=23.0,
        phase_calibration_deg=None,
        calibrate_packets=0,
        decode_window_ms=DEFAULT_DECODE_WINDOW_MS,
        measurement_callback: Callable[[ReceiverMeasurement], None] | None = None,
        print_packets=True,
        gain_calibrator: AutoGainCalibrator | None = None,
    ):
        self.decoder_rx1 = Nrf24StreamDecoder(
            sample_rate=sample_rate,
            bit_rate=bit_rate,
            address=address,
            payload_size=payload_size,
            window_seconds=decode_window_ms / 1000,
        )
        self.decoder_rx2 = Nrf24StreamDecoder(
            sample_rate=sample_rate,
            bit_rate=bit_rate,
            address=address,
            payload_size=payload_size,
            window_seconds=decode_window_ms / 1000,
        )
        self.payload_format = payload_format
        self.frequency = frequency
        self.antenna_spacing_m = antenna_spacing_mm / 1000
        self.phase_calibration_rad = (
            math.radians(phase_calibration_deg)
            if phase_calibration_deg is not None
            else None
        )
        self.calibration_phases: list[float] = []
        self.calibrate_packets = calibrate_packets
        self.gain_calibrator = gain_calibrator
        self.measurement_callback = measurement_callback
        self.print_packets = print_packets
        self.spectrum_callback: Callable[
            [float, float, float, list[float], list[float]], None
        ] | None = None
        self.last_spectrum_at = float("-inf")
        self.measurement_sequence = 0
        self.rx1_decoded_packets = 0
        self.rx2_decoded_packets = 0
        self.bearing_history: deque[float] = deque(maxlen=5)
        self.frame_samples = math.ceil(
            sample_rate
            / bit_rate
            * (PREAMBLE_BITS + ADDRESS_BITS + payload_size * 8 + CRC_BITS)
        )
        self.history_rx1 = np.empty(0, dtype=np.complex64)
        self.history_rx2 = np.empty(0, dtype=np.complex64)
        self.history_start = 0
        self.total_samples = 0

    def set_antenna_spacing_mm(self, spacing_mm: float) -> None:
        validate_antenna_spacing_mm(spacing_mm, self.frequency)
        self.antenna_spacing_m = spacing_mm / 1000
        self.bearing_history.clear()

    def set_frequency(self, frequency: float) -> None:
        if not math.isfinite(frequency) or frequency <= 0:
            raise ValueError("receiver frequency must be positive and finite")
        self.frequency = float(frequency)
        self.bearing_history.clear()

    def start_broadside_calibration(self) -> None:
        self.phase_calibration_rad = None
        self.calibration_phases.clear()
        self.calibrate_packets = 20
        self.bearing_history.clear()
        if self.gain_calibrator is not None:
            self.gain_calibrator.reset()

    def _append_history(self, rx1: np.ndarray, rx2: np.ndarray) -> None:
        self.history_rx1 = np.concatenate((self.history_rx1, rx1))
        self.history_rx2 = np.concatenate((self.history_rx2, rx2))
        self.total_samples += len(rx1)
        keep_samples = max(
            len(rx1) + self.decoder_rx1.window_samples + self.frame_samples,
            self.decoder_rx1.window_samples + self.decoder_rx1.overlap_samples
            + self.frame_samples,
        )
        if len(self.history_rx1) > keep_samples:
            trim = len(self.history_rx1) - keep_samples
            self.history_rx1 = self.history_rx1[trim:]
            self.history_rx2 = self.history_rx2[trim:]
        self.history_start = self.total_samples - len(self.history_rx1)

    def _publish_spectrum(self, rx1_samples: np.ndarray, rx2_samples: np.ndarray) -> None:
        if self.spectrum_callback is None:
            return
        now = time.monotonic()
        if now - self.last_spectrum_at < SPECTRUM_INTERVAL_SECONDS:
            return

        fft_size = SPECTRUM_FFT_SIZE
        usable_count = min(len(rx1_samples), len(rx2_samples))
        usable_count = usable_count // fft_size * fft_size
        if usable_count < fft_size:
            return
        self.last_spectrum_at = now

        window = np.hanning(fft_size)

        def spectrum(samples: np.ndarray) -> list[float]:
            frames = samples[-usable_count:].reshape(-1, fft_size)
            transformed = np.fft.fftshift(
                np.fft.fft(frames * window, axis=1), axes=1
            )
            power = np.mean(np.abs(transformed) ** 2, axis=0)
            return (
                10
                * np.log10(np.maximum(power, np.finfo(np.float64).tiny))
            ).tolist()

        self.spectrum_callback(
            time.time(),
            self.decoder_rx1.sample_rate,
            self.frequency,
            spectrum(rx1_samples),
            spectrum(rx2_samples),
        )

    def _packet_pairs(
        self, rx1_packets: list[Packet], rx2_packets: list[Packet]
    ) -> list[tuple[Packet | None, Packet | None]]:
        tolerance = max(
            1, round(2 * self.decoder_rx1.sample_rate / self.decoder_rx1.bit_rate)
        )
        used_rx2: set[int] = set()
        pairs: list[tuple[Packet | None, Packet | None]] = []
        for packet_rx1 in rx1_packets:
            candidate_index = next(
                (
                    index
                    for index, packet_rx2 in enumerate(rx2_packets)
                    if index not in used_rx2
                    and packet_rx1.payload == packet_rx2.payload
                    and abs(packet_rx1.sample_index - packet_rx2.sample_index)
                    <= tolerance
                ),
                None,
            )
            if candidate_index is None:
                pairs.append((packet_rx1, None))
            else:
                used_rx2.add(candidate_index)
                pairs.append((packet_rx1, rx2_packets[candidate_index]))
        pairs.extend(
            (None, packet)
            for index, packet in enumerate(rx2_packets)
            if index not in used_rx2
        )
        pairs.sort(
            key=lambda pair: min(
                packet.sample_index for packet in pair if packet is not None
            )
        )
        return pairs

    def _phase_difference(self, packet: Packet) -> float | None:
        local_start = packet.sample_index - self.history_start
        if local_start < 0:
            return None
        return estimate_phase_difference(
            self.history_rx1,
            self.history_rx2,
            local_start,
            self.frame_samples,
        )

    def _direction_result(
        self, phase_difference: float | None
    ) -> tuple[float | None, str]:
        if phase_difference is None:
            return None, "unavailable"
        if self.calibrate_packets:
            self.calibration_phases.append(phase_difference)
            current = len(self.calibration_phases)
            if current < self.calibrate_packets:
                return None, f"calibrating({current}/{self.calibrate_packets})"

            circular_mean = np.mean(
                np.exp(1j * np.asarray(self.calibration_phases))
            )
            if abs(circular_mean) < 0.1:
                self.calibration_phases.clear()
                return None, "calibration-unstable; restarting"
            self.phase_calibration_rad = float(np.angle(circular_mean))
            self.calibrate_packets = 0
            self.bearing_history.clear()
            if self.print_packets:
                print(
                    "Broadside phase calibration: "
                    f"{math.degrees(self.phase_calibration_rad):+.1f} deg",
                    flush=True,
                )
            return None, "calibrated"

        if self.phase_calibration_rad is None:
            return None, "uncalibrated"
        bearing = estimate_bearing_degrees(
            phase_difference,
            self.frequency,
            self.antenna_spacing_m,
            self.phase_calibration_rad,
        )
        if bearing is None:
            self.bearing_history.clear()
            return None, "out-of-range"
        self.bearing_history.append(bearing)
        smoothed_bearing = float(np.median(self.bearing_history))
        return smoothed_bearing, f"{smoothed_bearing:+.1f}deg"

    def _packet_power_db(
        self, packet: Packet
    ) -> tuple[float | None, float | None, float | None]:
        local_start = packet.sample_index - self.history_start
        local_end = local_start + self.frame_samples
        if local_start < 0 or local_end > len(self.history_rx1):
            return None, None, None
        power_rx1 = float(
            np.mean(np.abs(self.history_rx1[local_start:local_end]) ** 2)
        )
        power_rx2 = float(
            np.mean(np.abs(self.history_rx2[local_start:local_end]) ** 2)
        )
        mean_power = (power_rx1 + power_rx2) / 2

        def as_db(power: float) -> float | None:
            if not math.isfinite(power) or power <= 0:
                return None
            return float(10 * np.log10(power))

        return as_db(mean_power), as_db(power_rx1), as_db(power_rx2)

    def _print_packet(
        self, packet: Packet, channel: str, direction_suffix: str
    ) -> None:
        try:
            line = format_packet(packet, self.payload_format)
        except Exception as exc:
            line = f"format error: {exc} raw=0x{packet.payload.hex()}"
        print(f"[{channel}] {line} {direction_suffix}", flush=True)

    @staticmethod
    def _packet_channel(
        packet_rx1: Packet | None, packet_rx2: Packet | None
    ) -> str:
        if packet_rx1 is not None and packet_rx2 is not None:
            return "RX1+RX2"
        return "RX1" if packet_rx1 is not None else "RX2"

    def _handle_packet(
        self, packet_rx1: Packet | None, packet_rx2: Packet | None
    ) -> None:
        packet = packet_rx1 if packet_rx1 is not None else packet_rx2
        if packet is None:
            return
        if packet_rx1 is not None:
            self.rx1_decoded_packets += 1
        if packet_rx2 is not None:
            self.rx2_decoded_packets += 1
        power_db, rx1_power_db, rx2_power_db = self._packet_power_db(packet)
        gain_status = (
            self.gain_calibrator.observe(rx1_power_db, rx2_power_db)
            if self.gain_calibrator is not None
            else None
        )
        if gain_status is None:
            phase = self._phase_difference(packet)
            bearing, bearing_status = self._direction_result(phase)
        else:
            bearing, bearing_status = None, gain_status
        channel = self._packet_channel(packet_rx1, packet_rx2)
        self.measurement_sequence += 1
        if self.measurement_callback is not None:
            self.measurement_callback(
                ReceiverMeasurement(
                    sequence=self.measurement_sequence,
                    timestamp=time.time(),
                    channel=channel,
                    bearing_degrees=bearing,
                    bearing_status=bearing_status,
                    power_db=power_db,
                    rx1_power_db=rx1_power_db,
                    rx2_power_db=rx2_power_db,
                    rx1_decoded_packets=self.rx1_decoded_packets,
                    rx2_decoded_packets=self.rx2_decoded_packets,
                    payload_hex=packet.payload.hex(),
                    payload_text=format_packet(packet, self.payload_format),
                )
            )
        if self.print_packets:
            self._print_packet(packet, channel, f"bearing={bearing_status}")

    def process(self, rx1_samples: np.ndarray, rx2_samples: np.ndarray) -> None:
        if rx1_samples.shape != rx2_samples.shape:
            raise ValueError("RX1 and RX2 sample buffers must have the same shape")
        self._append_history(rx1_samples, rx2_samples)
        self._publish_spectrum(rx1_samples, rx2_samples)
        rx1_packets = self.decoder_rx1.feed(rx1_samples)
        rx2_packets = self.decoder_rx2.feed(rx2_samples)
        for packet_rx1, packet_rx2 in self._packet_pairs(rx1_packets, rx2_packets):
            self._handle_packet(packet_rx1, packet_rx2)

    def stop(self):
        rx1_packets = self.decoder_rx1.flush()
        rx2_packets = self.decoder_rx2.flush()
        for packet_rx1, packet_rx2 in self._packet_pairs(rx1_packets, rx2_packets):
            self._handle_packet(packet_rx1, packet_rx2)


def build_receiver(
    uri: str = DEFAULT_URI,
    frequency: float = (2400 + CHANNEL) * 1e6,
    sample_rate: float = SAMPLE_RATE,
    bit_rate: float = BIT_RATE,
    address: bytes = ADDRESS,
    payload_size: int = PAYLOAD_SIZE,
    gain: float = 50,
    payload_format: str = "auto",
    antenna_spacing_mm: float = 23.0,
    phase_calibration_deg: float | None = None,
    calibrate_packets: int = 0,
    device_factory: Callable[..., PlutoDevice] | None = None,
    rx_buffer_size: int = DEFAULT_RX_BUFFER_SIZE,
    decode_window_ms: float = DEFAULT_DECODE_WINDOW_MS,
    measurement_callback: Callable[[ReceiverMeasurement], None] | None = None,
    print_packets: bool = True,
    gain_rx1: float | None = None,
    gain_rx2: float | None = None,
    auto_gain_calibration: bool = False,
) -> tuple[PlutoDevice, PacketPrintSink]:
    if not math.isfinite(gain) or not 0 <= gain <= 73:
        raise ValueError("PlutoSDR gain must be between 0 and 73 dB")
    if gain_rx1 is None:
        gain_rx1 = gain
    if gain_rx2 is None:
        gain_rx2 = gain
    if not math.isfinite(gain_rx1) or not 0 <= gain_rx1 <= 73:
        raise ValueError("RX1 gain must be between 0 and 73 dB")
    if not math.isfinite(gain_rx2) or not 0 <= gain_rx2 <= 73:
        raise ValueError("RX2 gain must be between 0 and 73 dB")
    if rx_buffer_size <= 0:
        raise ValueError("rx_buffer_size must be positive")
    if decode_window_ms <= 0 or not math.isfinite(decode_window_ms):
        raise ValueError("decode_window_ms must be positive and finite")
    validate_antenna_spacing_mm(antenna_spacing_mm, frequency)
    if phase_calibration_deg is not None and not math.isfinite(
        phase_calibration_deg
    ):
        raise ValueError("phase_calibration_deg must be finite")
    if calibrate_packets < 0:
        raise ValueError("calibrate_packets must be non-negative")
    if auto_gain_calibration and calibrate_packets <= 0:
        raise ValueError("automatic gain calibration requires broadside calibration")
    if payload_format == "rp2040" and payload_size != RP2040_STRUCT.size:
        raise ValueError("RP2040 format requires an 8-byte payload")
    if payload_format == "gy87" and payload_size != GY87_STRUCT.size:
        raise ValueError("GY-87 format requires a 22-byte payload")

    if device_factory is None:
        try:
            import adi
        except ImportError as exc:
            raise RuntimeError(
                "pyadi-iio is required; run 'poetry install' in the project"
            ) from exc
        device_factory = adi.ad9361

    device = device_factory(uri=uri)
    device.rx_enabled_channels = [0, 1]
    device.sample_rate = int(sample_rate)
    device.rx_rf_bandwidth = int(sample_rate)
    device.rx_lo = int(frequency)
    device.gain_control_mode_chan0 = "manual"
    device.gain_control_mode_chan1 = "manual"
    device.rx_hardwaregain_chan0 = gain_rx1
    device.rx_hardwaregain_chan1 = gain_rx2
    device.rx_buffer_size = rx_buffer_size

    def apply_gains(new_gain_rx1: float, new_gain_rx2: float) -> None:
        if new_gain_rx1 != device.rx_hardwaregain_chan0:
            device.rx_hardwaregain_chan0 = new_gain_rx1
        if new_gain_rx2 != device.rx_hardwaregain_chan1:
            device.rx_hardwaregain_chan1 = new_gain_rx2

    gain_calibrator = AutoGainCalibrator(
        gain_rx1, gain_rx2, apply_gains, active=auto_gain_calibration
    )

    packet_sink = PacketPrintSink(
        sample_rate,
        bit_rate,
        address,
        payload_size,
        payload_format,
        frequency,
        antenna_spacing_mm,
        phase_calibration_deg,
        calibrate_packets,
        decode_window_ms,
        measurement_callback,
        print_packets,
        gain_calibrator,
    )
    return device, packet_sink


def validate_antenna_spacing_mm(spacing_mm: float, frequency: float) -> None:
    if not math.isfinite(spacing_mm) or spacing_mm <= 0:
        raise ValueError("antenna spacing must be positive and finite")
    if not math.isfinite(frequency) or frequency <= 0:
        raise ValueError("frequency must be positive and finite")
    max_spacing_mm = SPEED_OF_LIGHT / frequency * 500
    if spacing_mm > max_spacing_mm:
        raise ValueError(
            f"antenna spacing must not exceed half a wavelength "
            f"({max_spacing_mm:.1f} mm at this frequency)"
        )


def read_rx_pair(device: PlutoDevice) -> tuple[np.ndarray, np.ndarray]:
    samples = device.rx()
    if not isinstance(samples, (list, tuple)) or len(samples) != 2:
        raise RuntimeError("Pluto did not return two RX streams; RX1 and RX2 are required")
    rx1_samples, rx2_samples = (
        np.asarray(channel, dtype=np.complex64) for channel in samples
    )
    if rx1_samples.ndim != 1 or rx2_samples.ndim != 1:
        raise RuntimeError("Pluto returned RX data with an invalid shape")
    if rx1_samples.shape != rx2_samples.shape:
        raise RuntimeError("Pluto returned RX1 and RX2 buffers with different lengths")
    return rx1_samples, rx2_samples


def read_rx1(device: PlutoDevice) -> np.ndarray:
    samples = device.rx()
    if isinstance(samples, (list, tuple)):
        if not samples:
            raise RuntimeError("Pluto returned no RX streams")
        samples = samples[0]
    rx1_samples = np.asarray(samples, dtype=np.complex64)
    if rx1_samples.ndim != 1:
        raise RuntimeError("RX1 stream must be a one-dimensional sample array")
    return rx1_samples


def receiver_uri_candidates(uri: str) -> list[str]:
    return list(dict.fromkeys((uri, *DEFAULT_URI_CANDIDATES)))


def connect_receiver(
    uri_candidates: list[str],
    receiver_factory: Callable[[str], tuple[PlutoDevice, PacketPrintSink]],
) -> tuple[PlutoDevice, PacketPrintSink, str]:
    errors = []
    for uri in uri_candidates:
        try:
            device, packet_sink = receiver_factory(uri)
            return device, packet_sink, uri
        except Exception as exc:
            errors.append(f"{uri}: {exc}")
    raise RuntimeError("Could not connect to PlutoSDR (" + "; ".join(errors) + ")")


def _parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Broadside phase calibration (RX1/RX2):
  1. Keep both antennas in their final positions and enter their center spacing
     with --antenna-spacing-mm (23 mm is the default).
  2. Place the active nRF24 transmitter about 1 m away, in front of the midpoint
     of the antennas and perpendicular to the RX1-RX2 line.
  3. Run: poetry run ./scripts/run_receiver.sh --calibrate-broadside
  4. Keep the transmitter still while the receiver balances the channel gains
     and then collects 20 packets for phase calibration.
  5. Keep the transmitter still until "Broadside phase calibration" appears.
  6. Move the transmitter and read bearing: positive is toward RX2. Recalibrate
     after restarting; the measured offset is kept only for the current run.

Without calibration, bearing is reported as uncalibrated. Manual alternative:
  poetry run ./scripts/run_receiver.sh --phase-calibration-deg PHASE_DEGREES
""",
    )
    parser.add_argument(
        "--uri",
        default=DEFAULT_URI,
        help=(
            "Pluto IIO URI to try first (default: USB network interface "
            "ip:192.168.2.1; known Pluto addresses are tried as fallback)"
        ),
    )
    parser.add_argument("--frequency", type=float, default=(2400 + CHANNEL) * 1e6)
    parser.add_argument("--sample-rate", type=float, default=SAMPLE_RATE)
    parser.add_argument("--bit-rate", type=float, default=BIT_RATE)
    parser.add_argument(
        "--rx-buffer-size",
        type=int,
        default=DEFAULT_RX_BUFFER_SIZE,
        help="IIO samples per read; smaller values reduce latency but increase overhead",
    )
    parser.add_argument(
        "--decode-window-ms",
        type=float,
        default=DEFAULT_DECODE_WINDOW_MS,
        help="IQ decode window in milliseconds",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="open the local browser direction and range dashboard",
    )
    parser.add_argument(
        "--gui-port",
        type=int,
        default=8765,
        help="localhost port for the browser dashboard",
    )
    parser.add_argument(
        "--no-open-browser",
        action="store_true",
        help="serve the dashboard without opening it in the default browser",
    )
    parser.add_argument(
        "--camera-stream-url",
        default=None,
        dest="camera_stream_url",
        help="camera MJPEG stream URL to show behind the 3D direction scene",
    )
    parser.add_argument(
        "--esp32-stream-url",
        dest="camera_stream_url",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--address", default=ADDRESS.hex())
    parser.add_argument("--payload-size", type=int, default=PAYLOAD_SIZE)
    parser.add_argument("--gain", type=float, default=50)
    parser.add_argument(
        "--gain-rx1",
        type=float,
        default=None,
        help="override --gain for RX1; use manual fixed gain to keep phase stable",
    )
    parser.add_argument(
        "--gain-rx2",
        type=float,
        default=None,
        help="override --gain for RX2; use manual fixed gain to keep phase stable",
    )
    parser.add_argument(
        "--payload-format",
        choices=("auto", "raw", "rp2040", "gy87"),
        default="auto",
        help="auto decodes 22B GY-87 or 8B RP2040 payloads; raw prints hex bytes only",
    )
    parser.add_argument(
        "--antenna-spacing-mm",
        type=float,
        default=23.0,
        help="distance between RX1 and RX2 antenna centers",
    )
    calibration = parser.add_mutually_exclusive_group()
    calibration.add_argument(
        "--phase-calibration-deg",
        type=float,
        default=None,
        help="measured RX2-to-RX1 phase offset with a broadside transmitter",
    )
    calibration.add_argument(
        "--calibrate-broadside",
        action="store_true",
        help="balance RX gains, then calibrate phase from broadside packets",
    )
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = _parse_args(argv)
    if not math.isfinite(args.frequency) or args.frequency <= 0:
        raise SystemExit("Frequency must be positive and finite")
    try:
        address = bytes.fromhex(args.address)
    except ValueError as exc:
        raise SystemExit(f"Invalid nRF24 address: {exc}") from exc

    dashboard = None
    antenna_controller = None
    if args.gui:
        from .dashboard import ReceiverDashboard
        from .antenna import AntennaController

        try:
            antenna_controller = AntennaController()
            dashboard = ReceiverDashboard(
                port=args.gui_port,
                open_browser=not args.no_open_browser,
                camera_stream_url=args.camera_stream_url,
                antenna_controller=antenna_controller,
                antenna_spacing_mm=args.antenna_spacing_mm,
                maximum_antenna_spacing_mm=SPEED_OF_LIGHT / args.frequency * 500,
                fixed_frequency_hz=args.frequency,
            )
        except ValueError as exc:
            raise SystemExit(f"Dashboard setup error: {exc}") from exc

    stop_requested = threading.Event()

    def request_stop(_signum, _frame):
        stop_requested.set()

    previous_sigint_handler = signal.signal(signal.SIGINT, request_stop)
    device = None
    packet_sink = None
    packet_sink_previous = None
    connected_uri = None

    def create_receiver(uri: str) -> tuple[PlutoDevice, PacketPrintSink]:
        receiver_device, receiver_sink = build_receiver(
            uri=uri,
            frequency=args.frequency,
            sample_rate=args.sample_rate,
            bit_rate=args.bit_rate,
            address=address,
            payload_size=args.payload_size,
            gain=args.gain,
            gain_rx1=args.gain_rx1,
            gain_rx2=args.gain_rx2,
            payload_format=args.payload_format,
            antenna_spacing_mm=args.antenna_spacing_mm,
            phase_calibration_deg=args.phase_calibration_deg,
            calibrate_packets=20 if args.calibrate_broadside else 0,
            auto_gain_calibration=args.calibrate_broadside,
            rx_buffer_size=args.rx_buffer_size,
            decode_window_ms=args.decode_window_ms,
            measurement_callback=dashboard.publish if dashboard else None,
            print_packets=not args.gui,
        )
        receiver_sink.spectrum_callback = (
            dashboard.publish_spectrum if dashboard else None
        )
        return receiver_device, receiver_sink

    def destroy_device(receiver_device: PlutoDevice) -> None:
        try:
            receiver_device.rx_destroy_buffer()
        except Exception as exc:
            print(f"Could not release PlutoSDR buffer: {exc}", flush=True)

    try:
        print(
            f"Listening on {args.frequency / 1e6:g} MHz, "
            f"{args.bit_rate / 1e3:g} kbps, payload_size={args.payload_size}; "
            "RX1+RX2 channels=2; press Ctrl+C to stop"
        )
        if args.calibrate_broadside:
            print(
                "Calibration: keep the transmitter broadside to the antenna pair "
                "while gain and phase are calibrated.",
                flush=True,
            )
        if dashboard:
            dashboard.start()
            antenna_controller.start()
        receiver_mode = "fixed"
        while not stop_requested.is_set():
            if device is None:
                if dashboard:
                    dashboard.set_sdr_status("connecting")
                try:
                    device, packet_sink, connected_uri = connect_receiver(
                        receiver_uri_candidates(args.uri), create_receiver
                    )
                except RuntimeError as exc:
                    print(
                        f"{exc}; retrying in "
                        f"{SDR_RECONNECT_INTERVAL_SECONDS:g} seconds",
                        flush=True,
                    )
                    if dashboard:
                        dashboard.set_sdr_status(
                            "disconnected", error=str(exc)
                        )
                    stop_requested.wait(SDR_RECONNECT_INTERVAL_SECONDS)
                    continue

                if packet_sink is not None:
                    if packet_sink_previous is not None:
                        packet_sink.measurement_sequence = (
                            packet_sink_previous.measurement_sequence
                        )
                        packet_sink.rx1_decoded_packets = (
                            packet_sink_previous.rx1_decoded_packets
                        )
                        packet_sink.rx2_decoded_packets = (
                            packet_sink_previous.rx2_decoded_packets
                        )
                    packet_sink_previous = packet_sink
                print(f"Connected to PlutoSDR at {connected_uri}", flush=True)
                if dashboard:
                    dashboard.set_sdr_status("connected", uri=connected_uri)

            if dashboard and packet_sink is not None:
                receiver_configuration = dashboard.take_receiver_configuration()
                if receiver_configuration is not None:
                    spacing_mm, recalibrate = receiver_configuration
                    packet_sink.set_antenna_spacing_mm(spacing_mm)
                    args.antenna_spacing_mm = spacing_mm
                    if recalibrate:
                        packet_sink.start_broadside_calibration()
                    action = (
                        "Broadside gain and phase recalibration started"
                        if recalibrate
                        else "Antenna spacing updated"
                    )
                    print(f"{action}: {spacing_mm:g} mm", flush=True)
                receiver_mode_update = dashboard.take_receiver_mode()
                if receiver_mode_update is not None:
                    receiver_mode = receiver_mode_update
                    device.rx_enabled_channels = (
                        [0] if receiver_mode == "scan" else [0, 1]
                    )
                receiver_frequency = dashboard.take_receiver_frequency()
                if receiver_frequency is not None:
                    packet_sink.set_frequency(receiver_frequency)
                    device.rx_lo = int(receiver_frequency)
                    print(
                        f"PlutoRX LO changed to "
                        f"{receiver_frequency / 1e6:g} MHz",
                        flush=True,
                    )
                    try:
                        device.rx_destroy_buffer()
                    except Exception as exc:
                        print(f"Could not flush PlutoSDR buffer: {exc}", flush=True)

            try:
                if receiver_mode == "scan":
                    rx1_samples = read_rx1(device)
                    rx2_samples = np.zeros_like(rx1_samples)
                else:
                    rx1_samples, rx2_samples = read_rx_pair(device)
            except Exception as exc:
                print(
                    f"Lost PlutoSDR connection at {connected_uri}: {exc}",
                    flush=True,
                )
                if dashboard:
                    dashboard.set_sdr_status(
                        "reconnecting", uri=connected_uri, error=str(exc)
                    )
                destroy_device(device)
                device = None
                packet_sink = None
                stop_requested.wait(SDR_RECONNECT_INTERVAL_SECONDS)
                continue
            packet_sink.process(rx1_samples, rx2_samples)
        print("Stopping receiver", flush=True)
    finally:
        try:
            if packet_sink is not None:
                packet_sink.stop()
        finally:
            try:
                if device is not None:
                    destroy_device(device)
            finally:
                try:
                    if dashboard:
                        dashboard.close()
                finally:
                    try:
                        if antenna_controller is not None:
                            antenna_controller.stop()
                    finally:
                        signal.signal(signal.SIGINT, previous_sigint_handler)


if __name__ == "__main__":
    main()
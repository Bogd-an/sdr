# Пеленгатор

This project contains the receiver application, dashboard, firmware examples,
and desktop launcher. Radio-specific implementation details remain documented
where they are needed for setup and compatibility.

## Radio configuration

| Setting | Default |
|---|---:|
| nRF24 channel | 46 |
| RF frequency | 2446 MHz |
| Air data rate | 250 kbit/s |
| Five-byte address | `e1 f0 f0 f0 f0` |
| Static payload | 22 bytes |
| nRF24 CRC | 16-bit |
| Pluto sample rate | 1.2 MSPS |
| RX antenna spacing | 23 mm |

The receiver gets two synchronized complex IQ streams from PlutoSDR RX1 and
RX2. A valid payload is reported only after the preamble, address, and CRC have
all passed validation.

## End-to-end data flow

```mermaid
flowchart LR
    subgraph Transmitter["RP2040-Zero transmitter"]
        IMU["Synthetic GY-87 sample"]
        PACK["Pack 22-byte payload"]
        NRF_TX["nRF24L01+<br/>channel 46, 250 kbit/s"]
        IMU --> PACK --> NRF_TX
    end

    AIR(("2446 MHz RF"))

    subgraph Receiver["Mac / Python receiver"]
        Pluto["PlutoSDR<br/>RX1 + RX2"]
        IIO["PyADI-IIO / libiio<br/>synchronized IQ"]
        Decode["Streaming nRF24 decoder"]
        CRC{"Preamble, address,<br/>and CRC valid?"}
        Measure["Payload, power,<br/>and bearing"]
        UI["Terminal and local dashboard"]
        Pluto --> IIO --> Decode --> CRC
        CRC -->|yes| Measure --> UI
    end

    NRF_TX --> AIR --> Pluto
```

## Packet processing

Each receiver read returns an aligned RX1/RX2 IQ pair. The streaming decoder
keeps a small overlap between consecutive windows so a packet crossing a
buffer boundary is still considered. The default receive buffer contains 8192
samples per channel and the decode window is 10 ms.

```mermaid
flowchart TD
    IQ["Complex IQ samples"] --> DIFF["Differential product<br/>s[n+1] × conj(s[n])"]
    DIFF --> FREQ["Convert product angle<br/>to instantaneous frequency"]
    FREQ --> ALIGN["Try bit/sample alignments"]
    ALIGN --> AVG["Integrate samples near each bit center"]
    AVG --> THRESH["Estimate threshold from 10th/90th percentiles"]
    THRESH --> POL["Try both bit polarities"]
    POL --> PRE["Find alternating 8-bit preamble"]
    PRE --> ADDR["Match 40-bit address and bit order"]
    ADDR --> PAYLOAD["Read fixed-size payload"]
    PAYLOAD --> CRC{"CRC-16 matches?"}
    CRC -->|yes| DEDUP["Keep packet; remove duplicate detections"]
    CRC -->|no| DROP["Discard candidate"]
```

The decoder computes adjacent-sample products
`s[n+1] * conj(s[n])`; their phase represents the FSK frequency shift. It
integrates several products around each candidate bit center, estimates a
threshold from the 10th and 90th percentiles, and checks both bit polarities.
The frame consists of an 8-bit alternating preamble, a 40-bit address, the
configured static payload, and a 16-bit CRC. The CRC check uses the nRF24
address byte order and payload. Candidates with invalid address or CRC are
discarded.

## Direction estimate

The bearing is derived from the phase difference between the synchronized
channels around the detected packet. A small integer sample skew is searched
and compensated before phase is measured.

```mermaid
flowchart LR
    Pair["Synchronized RX1/RX2 IQ"] --> Skew["Compensate small sample skew"]
    Skew --> Phase["Measure RX phase difference"]
    Phase --> Cal["Subtract broadside calibration offset"]
    Cal --> Angle["Convert phase to broadside-relative bearing"]
    Angle --> Median["Median of recent 5 packet bearings"]
    Median --> Smooth["Dashboard UI smoothing (1.5 s)"]
    Smooth --> Display["3D beam and drone"]
```

For wavelength `λ = c / f` and antenna spacing `d`, the estimator uses:

```text
phase_limit = 2πd / λ
corrected_phase = wrap(phase_difference - calibration_phase)
bearing = asin(-corrected_phase / phase_limit)
```

The baseline must not exceed half a wavelength. At 2446 MHz, half a wavelength
is about 61.3 mm, so a 60 mm baseline is close to the limit. Broadside means
the transmitter is perpendicular to the RX1–RX2 line; positive bearing points
toward RX2. A two-element linear array has a 180° front/back ambiguity at a
fixed orientation. Automatic steering now probes a short servo movement and
checks whether the measured bearing error shrinks. If it grows, the controller
automatically reverses its inferred RX1/RX2 order; if the probe is inconclusive,
it holds position instead of driving to a travel limit. This requires a valid
phase calibration and a servo whose 90° position is broadside. With no fresh
packet, the servo holds its last position; tracking resumes when packets return.
Indoor reflections can still skew the estimate.

When `--gui` is enabled, the application searches for the `ESP32 Servo` BLE
device, reconnects with backoff, and checks the link with periodic PING/PONG.
The dashboard displays servo angle, BLE status, compass, GPS fix/coordinates,
and the detected antenna order. Automatic steering is enabled by default once
valid bearings arrive; manual angle control temporarily disables it. The
dashboard's **Крок кута** control selects 1°, 2°, or 5° resolution (1° default)
for manual and automatic commands.

When started with `--gui`, open **Антени та напрямок** on the dashboard to set
the antenna spacing in millimeters or restart broadside gain/phase calibration.
The spacing must not exceed half a wavelength; the dashboard shows the maximum
for the selected frequency. These changes apply for the current run. If only
one antenna is connected, packet reception continues, but a reliable bearing
requires both RX channels and antennas.

The dashboard retains the last valid bearing during packet gaps, fades the
beam instead of hiding it, and eases movement toward new estimates. The
displayed distance is only an RSSI/IQ-level estimate based on manually recorded
calibration points; it is not measured by the phase estimator. GY-87 values
come from the payload. Drone tilt and magnetic heading are approximate; there
is no altitude measurement or calibrated absolute compass heading.

## Source layout

| Path | Purpose |
|---|---|
| `direction_finder/receiver.py` | Device setup, packet processing, calibration, CLI, terminal output |
| `direction_finder/decoder.py` | IQ demodulation, direction and phase estimates |
| `direction_finder/stream.py` | Streaming windows, overlap, duplicate suppression |
| `direction_finder/protocol.py` | Packet format, address matching, CRC validation |
| `direction_finder/dashboard.py` | Local HTTP API, spectrum/packet history, calibration persistence |
| `direction_finder/dashboard.html` | Dashboard layout, visualizations, and browser-side smoothing |
| `direction_finder/antenna.py` | Reconnecting BLE controller and servo/telemetry state |
| `firmware/antenna/server.py` | Antenna and sensor BLE firmware |
| `firmware/transmitter/` | Test transmitter and radio driver firmware |
| `data/range_calibration.json` | Local distance-calibration points |
| `scripts/run_receiver.sh` | Launches the receiver with the selected Python interpreter |
| `scripts/configure_pluto_eth.py` | Sets Pluto Ethernet to `192.168.3.3` through its serial console |
| `docs/pluto-hardware.md` | Pluto hardware, firmware, network, and IIO notes |
| `desktop/opener/` | Native frameless desktop launcher source |
| `dist/Direction Finder.app` | Built desktop app bundle |
| `tests/` | Decoder, direction, receiver, dashboard API, and manifest tests |
| `pyproject.toml`, `poetry.lock` | Python constraints and locked dependencies |

The Pluto notes omit the board MAC address, hardware serial number, and
password. Keep device credentials outside Git.

## Install and test with Poetry

Use Python 3.12–3.15 and install the locked dependencies:

```bash
poetry install
poetry run python -m unittest discover -s tests -v
```

The host receiver uses NumPy, PyADI-IIO, and libiio. The separate
`scripts/configure_pluto_eth.py` helper uses pyserial, already included in the Poetry
dependencies. The MicroPython modules `machine`, `micropython`, `utime`, and
`neopixel` are provided by the RP2040 firmware and are not host dependencies.

## Configure Pluto+ Ethernet

Connect the Pluto serial console at 115200 baud. Run the helper and enter the
serial port when prompted:

```bash
poetry run python scripts/configure_pluto_eth.py
```

Alternatively, select a port in the environment:

```bash
PLUTO_SERIAL_PORT=/dev/cu.usbserial-XXXX poetry run python scripts/configure_pluto_eth.py
```

The helper prompts securely for the Pluto root password, then configures
`eth0` as `192.168.3.3/24`. The USB network interface is commonly
`192.168.2.1`; the receiver accepts either address as an IIO URI. See
`docs/pluto-hardware.md` for the board and firmware details. Pluto firmware
must expose both RX channels through libiio.

## Run the receiver

Default USB-network configuration:

```bash
poetry run ./scripts/run_receiver.sh
```

For Ethernet, enable broadside calibration, and use a 60 mm antenna baseline:

```bash
poetry run ./scripts/run_receiver.sh \
  --gui \
  --uri ip:192.168.3.3 \
  --calibrate-broadside \
  --antenna-spacing-mm 60 \
  --camera-stream-url http://192.168.4.1/stream
```

`--camera-stream-url` is optional and displays an MJPEG stream behind
the 3D direction scene. For the camera shown above, use
`http://192.168.4.1/stream`; omit the option to leave the scene unchanged.

Keep the transmitter stationary, approximately one metre in front of the
antenna midpoint and broadside to the pair. The receiver first balances RX1
and RX2 gain, then collects phase samples for calibration. Wait for
`Broadside phase calibration` before moving the transmitter. Calibration is
for the current receiver run; the terminal prints gains that can be supplied
on the next run with `--gain-rx1` and `--gain-rx2`.

The GUI is served locally at `http://127.0.0.1:8765/`. In Safari, use
**File → Add to Dock** once to install it as a standalone Web App. The manifest
requests fullscreen display where supported, with standalone as a fallback.
Safari's macOS Web App window controls (the title and back/forward bar) are
native Safari UI and cannot be hidden by a manifest setting. macOS fullscreen
may hide them, but a manifest cannot guarantee that. For a frameless fullscreen
window, a minimal Tauri opener is included in `desktop/opener/`. Start the
receiver with `./scripts/start.sh`, then double-click
`dist/Direction Finder.app`. To create the app bundle or rebuild it after
changing its source, run `./scripts/build_app.sh` once:

```bash
./scripts/start.sh
./scripts/build_app.sh
```

In Finder, select `dist/Direction Finder.app` and choose **File → Make Alias**,
then move the alias to the Desktop. Launching the app itself does not open a
Terminal or rebuild it. The receiver still needs to be running separately.

The opener expects the dashboard at `http://127.0.0.1:8765/`. Range-calibration
points entered in the dashboard are saved to `data/range_calibration.json`;
that runtime-specific file is intentionally ignored by Git.
If the receiver is not running, the Tauri window shows a styled waiting screen
and retries automatically. It returns to that screen if the local dashboard
stops responding. The camera image is hidden when no new frame arrives
for four seconds.

The receiver tries the selected `--uri` first, then the known Pluto USB-network
address `ip:192.168.2.1` and Ethernet address `ip:192.168.3.3`. If the SDR
disconnects, it retries automatically every three seconds. The dashboard
shows the connection state, active URI, and latest connection error.

Useful receiver options:

| Option | Meaning |
|---|---|
| `--uri` | Pluto IIO URI tried first; known USB/Ethernet addresses are tried as fallback |
| `--frequency` | Center frequency in Hz; default 2446000000 |
| `--sample-rate` | IQ sample rate; default 1.2 MSPS |
| `--bit-rate` | nRF24 bit rate; default 250 kbit/s |
| `--rx-buffer-size` | Samples per IIO read |
| `--decode-window-ms` | Streaming decode window |
| `--gain`, `--gain-rx1`, `--gain-rx2` | Fixed receiver gain |
| `--payload-format` | `auto`, `raw`, `rp2040`, or `gy87` |
| `--antenna-spacing-mm` | RX1/RX2 center spacing |
| `--calibrate-broadside` | Balance gain and calibrate phase |
| `--phase-calibration-deg` | Apply a known phase offset |
| `--gui`, `--gui-port` | Enable dashboard and select its localhost port |

Stop with `Ctrl+C`.

## RP2040-Zero test transmitter

Copy `firmware/transmitter/main.py` and `firmware/transmitter/radio.py` to the
test transmitter as `main.py` and `radio.py`. The transmitter uses SPI1:

| nRF24L01+ | RP2040-Zero |
|---|---:|
| SCK | GPIO 10 |
| MOSI | GPIO 11 |
| MISO | GPIO 12 |
| CSN | GPIO 13 |
| CE | GPIO 8 |

Power the radio from 3.3 V, not 5 V, and connect ground. The transmitter sends
channel 46, 250 kbit/s, address `e1 f0 f0 f0 f0`, a 16-bit radio CRC, and a
22-byte payload every 10 ms. Auto-ACK is disabled.

The payload is encoded with MicroPython's little-endian struct format
`<hhhhhhhhhHH`: nine signed 16-bit values for acceleration, gyro, and
magnetometer, followed by unsigned 16-bit temperature and pressure. The
receiver's `gy87` formatter scales these integers into human-readable units.

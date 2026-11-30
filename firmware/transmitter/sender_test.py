from main import LED_blink

import math
import struct
import time
import utime
from machine import Pin, SPI
from micropython import const
from radio import NRF24L01

EN_AA = const(0x01)
CONFIG = const(0x00)
EN_RXADDR = const(0x02)
RF_CH = const(0x05)
RF_SETUP = const(0x06)
STATUS = const(0x07)
TX_DS = const(0x20)
MAX_RT = const(0x10)
FIFO_STATUS = const(0x17)

PAYLOAD_SIZE = const(22)

spi = SPI(1, sck=Pin(10), mosi=Pin(11), miso=Pin(12))
csn = Pin(13, mode=Pin.OUT, value=1)
ce = Pin(8, mode=Pin.OUT, value=0)

# Канал 46 -> 2446 МГц, payload_size=22 (повний набір GY-87)
nrf = NRF24L01(spi, csn, ce, channel=46, payload_size=PAYLOAD_SIZE)

# Вимикаємо Auto-ACK, щоб передавач безперервно випромінював пакети
# навіть без другого NRF24L01 на прийомі
nrf.reg_write(EN_AA, 0x00)

tx_pipe = b"\xe1\xf0\xf0\xf0\xf0"
nrf.open_tx_pipe(tx_pipe)
print(
    "NRF registers:",
    "CONFIG", hex(nrf.reg_read(CONFIG)),
    "EN_AA", hex(nrf.reg_read(EN_AA)),
    "EN_RXADDR", hex(nrf.reg_read(EN_RXADDR)),
    "RF_CH", hex(nrf.reg_read(RF_CH)),
    "RF_SETUP", hex(nrf.reg_read(RF_SETUP)),
    "FIFO_STATUS", hex(nrf.reg_read(FIFO_STATUS)),
)


def make_gy87_full_sample(step: int):
    """
    Генерує повний набір тестових даних GY-87:
    - ax, ay, az [мг] (int16)
    - gx, gy, gz [0.1 град/с] (int16)
    - mx, my, mz [мГс] (int16)
    - temp_c100 [0.01 °C] (uint16)
    - press_hpa10 [0.1 гПа] (uint16)
    """
    p = step * 0.1

    # Акселерометр (MPU6050) у мг
    ax_mg = int(50.0 * math.sin(p) + 12.0 * math.cos(p * 2.7))
    ay_mg = int(-40.0 * math.cos(p * 0.8) + 10.0 * math.sin(p * 3.1))
    az_mg = int(1000.0 + 25.0 * math.sin(p * 1.5))

    # Гіроскоп (MPU6050) у 0.1 °/с
    gx_dps10 = int(95.0 * math.cos(p * 0.7))
    gy_dps10 = int(-80.0 * math.sin(p * 0.6))
    gz_dps10 = int(180.0 * math.sin(p * 0.5))

    # Магнітометр (HMC5883L) у мГс (міллігаусах)
    mx_mgaus = int(280.0 * math.cos(p * 0.25))
    my_mgaus = int(220.0 * math.sin(p * 0.25))
    mz_mgaus = int(-410.0 + 15.0 * math.sin(p * 0.4))

    # Температура у 0.01 °C (наприклад, 24.35 °C -> 2435)
    temp_c100 = int(2435 + 40 * math.sin(p * 0.05))

    # Атмосферний тиск (BMP180) у 0.1 гПа (наприклад, 1013.2 гПа -> 10132)
    press_hpa10 = int(10132 + 18 * math.cos(p * 0.05))

    return (
        ax_mg, ay_mg, az_mg,
        gx_dps10, gy_dps10, gz_dps10,
        mx_mgaus, my_mgaus, mz_mgaus,
        temp_c100, press_hpa10,
    )


def stream_tx(interval_ms=10, log_every=100):
    """Безперервна передача повних пакетів GY-87. Зупинка — Ctrl+C."""
    attempted = 0
    sent = 0
    failed = 0
    print("Continuous full GY-87 TX started on 2446 MHz (ch 46, 22 bytes)...")

    while True:
        nrf.stop_listening()
        t_ms = utime.ticks_ms()
        attempted += 1

        sample = make_gy87_full_sample(attempted)
        payload = struct.pack("<hhhhhhhhhHH", *sample)
        tx_status = 0

        try:
            nrf.send_start(payload)
            start = utime.ticks_ms()
            while True:
                tx_status = nrf.read_status()
                if tx_status & (TX_DS | MAX_RT):
                    break
                if utime.ticks_diff(utime.ticks_ms(), start) > 20:
                    break
            if not (tx_status & TX_DS) and attempted <= 3:
                print(
                    "TX diagnostic:",
                    "status", hex(tx_status),
                    "CONFIG", hex(nrf.reg_read(CONFIG)),
                    "RF_CH", hex(nrf.reg_read(RF_CH)),
                    "RF_SETUP", hex(nrf.reg_read(RF_SETUP)),
                    "FIFO_STATUS", hex(nrf.reg_read(FIFO_STATUS)),
                    "CE", ce.value(),
                )
            nrf.reg_write(STATUS, 0x70)
            nrf.reg_write(CONFIG, nrf.reg_read(CONFIG) & ~0x02)
        except OSError as exc:
            print("NRF send error:", exc)

        if tx_status & TX_DS:
            sent += 1
        else:
            failed += 1
            if not (tx_status & MAX_RT):
                print("NRF TX timeout, status:", hex(tx_status))

        if log_every and (attempted % log_every == 0):
            LED_blink()
            print(
                "TX attempts:", attempted,
                "confirmed:", sent,
                "failed:", failed,
                "GY87:", sample,
                "ms:", t_ms,
            )

        if interval_ms > 0:
            utime.sleep_ms(interval_ms)


try:
    stream_tx()
except KeyboardInterrupt:
    print("*" * 50, "\nend\n\n")
except Exception as E:
    print(E)
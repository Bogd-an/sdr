"""Configure Pluto+ Ethernet through its serial console."""

import getpass
import os
import time

import serial


BAUD = 115200


def main() -> None:
    port = os.environ.get("PLUTO_SERIAL_PORT", "").strip()
    if not port:
        port = input("Pluto serial port (for example /dev/cu.usbserial-...): ").strip()
    if not port:
        raise SystemExit("A serial port is required.")

    password = os.environ.get("PLUTO_ROOT_PASSWORD", "").strip()
    if not password:
            password = 'analog'
    if not password:
        password = input("Pluto root password: ").strip()
    if not password:
        raise SystemExit("A root password  is required.")

    password = getpass.getpass("Pluto root password: ")
    with serial.Serial(port, BAUD, timeout=1) as connection:
        print(f"[*] Connected to {port}...")
        time.sleep(1)

        connection.write(b"\n")
        time.sleep(0.5)
        connection.write(b"root\n")
        time.sleep(1)
        connection.write(password.encode("utf-8") + b"\n")
        time.sleep(1)

        command = "ifconfig eth0 192.168.3.3 netmask 255.255.255.0 up"
        print(f"[*] Configuring Ethernet: {command}")
        connection.write(command.encode("ascii") + b"\n")
        time.sleep(0.5)
        connection.write(b"ifconfig eth0\n")
        time.sleep(1)

        while line := connection.readline():
            print(line.decode("utf-8", errors="replace"), end="")


if __name__ == "__main__":
    main()

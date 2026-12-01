"""Raw Linux SPI and GPIO access using only the Python standard library.

The PMT Pis have no internet access, so nothing in PMTemp may depend on pip
packages. SPI goes through /dev/spidev*, GPIO through the GPIO character
device (uAPI v2, kernel 5.10+; Ubuntu 24.04 ships 6.8).
"""
import fcntl
import glob
import os
import struct

_IOC_WRITE = 1
_IOC_READ = 2


def _ioc(direction, typ, nr, size):
    return (direction << 30) | (size << 16) | (typ << 8) | nr


# --- SPI -------------------------------------------------------------------

SPI_IOC_WR_MODE = _ioc(_IOC_WRITE, ord("k"), 1, 1)
SPI_IOC_WR_BITS_PER_WORD = _ioc(_IOC_WRITE, ord("k"), 3, 1)
SPI_IOC_WR_MAX_SPEED_HZ = _ioc(_IOC_WRITE, ord("k"), 4, 4)


class SpiDev:
    """Half-duplex SPI: write() clocks bytes out, read() clocks zeros out and
    returns what came back. Chip select is driven separately by GPIO."""

    def __init__(self, path="/dev/spidev0.0", mode=1, speed_hz=2_000_000):
        self.fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        fcntl.ioctl(self.fd, SPI_IOC_WR_MODE, struct.pack("=B", mode))
        fcntl.ioctl(self.fd, SPI_IOC_WR_BITS_PER_WORD, struct.pack("=B", 8))
        fcntl.ioctl(self.fd, SPI_IOC_WR_MAX_SPEED_HZ, struct.pack("=I", speed_hz))

    def write(self, data):
        os.write(self.fd, bytes(data))

    def read(self, n):
        return os.read(self.fd, n)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


# --- GPIO (character device, uAPI v2) --------------------------------------

GPIO_GET_CHIPINFO_IOCTL = _ioc(_IOC_READ, 0xB4, 0x01, 68)

# struct gpio_v2_line_request: offsets[64], consumer[32], config
# (flags, num_attrs, pad[5], attrs[10] x {id, pad, value, mask}),
# num_lines, event_buffer_size, pad[5], fd
_REQ_FMT = "=64I32sQI5I" + "IIQQ" * 10 + "II5Ii"
_REQ_SIZE = struct.calcsize(_REQ_FMT)  # 592
assert _REQ_SIZE == 592, _REQ_SIZE

GPIO_V2_GET_LINE_IOCTL = _ioc(_IOC_READ | _IOC_WRITE, 0xB4, 0x07, _REQ_SIZE)
GPIO_V2_LINE_GET_VALUES_IOCTL = _ioc(_IOC_READ | _IOC_WRITE, 0xB4, 0x0E, 16)
GPIO_V2_LINE_SET_VALUES_IOCTL = _ioc(_IOC_READ | _IOC_WRITE, 0xB4, 0x0F, 16)

LINE_FLAG_INPUT = 1 << 2
LINE_FLAG_OUTPUT = 1 << 3


def find_gpiochip():
    """Return the gpiochip that holds the Pi's 40-pin header lines."""
    for path in sorted(glob.glob("/dev/gpiochip*")):
        try:
            fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            buf = bytearray(68)
            fcntl.ioctl(fd, GPIO_GET_CHIPINFO_IOCTL, buf, True)
            _name, label, _lines = struct.unpack("=32s32sI", buf)
            if b"bcm2711" in label or b"bcm2835" in label:
                return path
        except OSError:
            pass
        finally:
            os.close(fd)
    return "/dev/gpiochip0"


class Lines:
    """A group of GPIO lines (BCM numbers) requested as all-input or all-output."""

    def __init__(self, chip_path, offsets, output, consumer="pmtemp"):
        offsets = list(offsets)
        self.n = len(offsets)
        flags = LINE_FLAG_OUTPUT if output else LINE_FLAG_INPUT
        values = (
            offsets + [0] * (64 - self.n)
            + [consumer.encode()[:31]]
            + [flags, 0] + [0] * 5 + [0] * 40
            + [self.n, 0] + [0] * 5 + [0]
        )
        buf = bytearray(struct.pack(_REQ_FMT, *values))
        chip_fd = os.open(chip_path, os.O_RDWR | os.O_CLOEXEC)
        try:
            fcntl.ioctl(chip_fd, GPIO_V2_GET_LINE_IOCTL, buf, True)
        finally:
            os.close(chip_fd)
        self.fd = struct.unpack_from("=i", buf, _REQ_SIZE - 4)[0]
        self._mask = (1 << self.n) - 1

    def set(self, index, value):
        bit = 1 << index
        fcntl.ioctl(self.fd, GPIO_V2_LINE_SET_VALUES_IOCTL,
                    struct.pack("=QQ", bit if value else 0, bit))

    def get(self, index=0):
        buf = bytearray(struct.pack("=QQ", 0, self._mask))
        fcntl.ioctl(self.fd, GPIO_V2_LINE_GET_VALUES_IOCTL, buf, True)
        bits, _ = struct.unpack("=QQ", buf)
        return (bits >> index) & 1

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

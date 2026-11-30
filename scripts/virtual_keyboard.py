"""Press Enter on a short-lived virtual keyboard (Linux /dev/uinput). Standard library only.

Used to press Start Playing in Steam Link. wtype is no good for that: it sends its keys through a keyboard
layout of its own, and Steam Link reads its Enter as Escape, which closes Steam Link. A uinput keyboard is a
real keyboard to every program. /dev/uinput needs a one-time permission: sudo ./scripts/allow_virtual_keyboard.sh
"""
import fcntl
import os
import struct
import time

UINPUT = "/dev/uinput"
EV_SYN, EV_KEY, SYN_REPORT, KEY_ENTER = 0, 1, 0, 28
# ioctl numbers from <linux/uinput.h> (the same on 32- and 64-bit Linux)
UI_DEV_CREATE, UI_DEV_DESTROY, UI_SET_EVBIT, UI_SET_KEYBIT = 0x5501, 0x5502, 0x40045564, 0x40045565
SETTLE = 1.0  # seconds for the desktop (and Steam Link) to find the new keyboard before the key press


def available() -> bool:
    """This user may create a virtual keyboard."""
    return os.access(UINPUT, os.W_OK)


def press_enter() -> str:
    """Press and release Enter. Returns "" when done, otherwise what went wrong."""
    try:
        fd = os.open(UINPUT, os.O_WRONLY | os.O_NONBLOCK)
    except OSError as error:
        return (f"can't open {UINPUT} ({error.strerror}); "
                "run once on the Pi: sudo ./scripts/allow_virtual_keyboard.sh")
    created = False
    try:
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
        for key in range(1, 128):  # a full set of keys, so the desktop treats it as a keyboard
            fcntl.ioctl(fd, UI_SET_KEYBIT, key)
        # struct uinput_user_dev: name, input_id (bus, vendor, product, version), ff_effects_max, 4 x 64 axis values
        os.write(fd, struct.pack("80s4HI256i", b"Lesson Gate Start Playing", 0x06, 0x1D6B, 0x0104, 1, 0,
                                 *([0] * 256)))
        fcntl.ioctl(fd, UI_DEV_CREATE)
        created = True
        time.sleep(SETTLE)
        for value in (1, 0):  # press, release
            _event(fd, EV_KEY, KEY_ENTER, value)
            _event(fd, EV_SYN, SYN_REPORT, 0)
            time.sleep(0.05)
        time.sleep(0.5)  # let the release arrive before the keyboard goes away
        return ""
    except OSError as error:
        return f"the virtual keyboard failed ({error})"
    finally:
        if created:
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
            except OSError:
                pass
        os.close(fd)


def _event(fd: int, kind: int, code: int, value: int) -> None:
    os.write(fd, struct.pack("llHHi", 0, 0, kind, code, value))  # struct input_event; the kernel sets the time

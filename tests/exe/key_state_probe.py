"""What an ordinary program reads of held keys and mouse buttons, for test_keys_admin_live.py:

    python key_state_probe.py <file> <seconds> <virtual-key code in hex> ...

keys.py reads the real keyboard through GetAsyncKeyState as an ordinary program. Started at the ordinary integrity
level, this reads the same every 10 ms for <seconds> and appends one line per reading to <file>: the codes it saw
held, in hex and separated by spaces, or an empty line. It needs nothing but Windows.
"""
import ctypes
import sys
import time


def main(path, seconds, codes):
    user32 = ctypes.WinDLL("user32")
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    end = time.monotonic() + seconds
    with open(path, "a", encoding="ascii") as out:
        while time.monotonic() < end:
            out.write(" ".join(f"{code:02x}" for code in codes if user32.GetAsyncKeyState(code) & 0x8000) + "\n")
            out.flush()
            time.sleep(0.01)


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]), [int(code, 16) for code in sys.argv[3:]])

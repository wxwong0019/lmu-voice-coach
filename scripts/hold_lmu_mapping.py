"""Create a named LMU_Data mapping and hold it open for the Windows smoke test.

The coach opens this name with OpenFileMapping. It must already exist.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys
import time

from lmu_voice_coach.telemetry import LMU_SIZE, driving_lmu_bytes


def main() -> int:
    if sys.platform != "win32":
        print("hold_lmu_mapping.py is Windows-only", file=sys.stderr)
        return 2
    payload = driving_lmu_bytes()
    if len(payload) != LMU_SIZE:
        print(f"payload is {len(payload)} bytes, expected {LMU_SIZE}", file=sys.stderr)
        return 2
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileMappingW.argtypes = (
        ctypes.wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_wchar_p,
    )
    kernel32.CreateFileMappingW.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_size_t,
    )
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    handle = kernel32.CreateFileMappingW(
        ctypes.wintypes.HANDLE(-1),
        None,
        0x04,
        0,
        LMU_SIZE,
        "LMU_Data",
    )
    if not handle:
        print(f"CreateFileMappingW failed: {ctypes.get_last_error()}", file=sys.stderr)
        return 1
    view = kernel32.MapViewOfFile(handle, 0x0002, 0, 0, LMU_SIZE)
    if not view:
        print(f"MapViewOfFile failed: {ctypes.get_last_error()}", file=sys.stderr)
        kernel32.CloseHandle(handle)
        return 1
    ctypes.memmove(view, payload, LMU_SIZE)
    print("LMU_Data ready", flush=True)
    # The smoke step stops this process. Stay up if it is late.
    time.sleep(120)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

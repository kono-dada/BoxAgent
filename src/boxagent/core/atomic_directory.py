"""Publish prepared directories using the filesystem's atomic exchange operation."""

import ctypes
import os
import sys
from pathlib import Path


def install_directory(prepared: Path, target: Path) -> None:
    """Publish a sibling directory. After an exchange, the old tree is at prepared."""
    if not target.is_dir() or target.is_symlink():
        os.replace(prepared, target)
        return

    libc = ctypes.CDLL(None, use_errno=True)
    source_path, target_path = os.fsencode(prepared), os.fsencode(target)
    if sys.platform == "darwin":
        exchange = libc.renamex_np
        exchange.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = exchange(source_path, target_path, 0x00000002)  # RENAME_SWAP
    elif sys.platform == "linux":
        exchange = libc.renameat2
        exchange.argtypes = [
            ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
        ]
        at_fdcwd = -100
        rename_exchange = 0x00000002
        result = exchange(at_fdcwd, source_path, at_fdcwd, target_path, rename_exchange)
    else:
        raise OSError("Atomic directory exchange is unavailable on this platform")
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)

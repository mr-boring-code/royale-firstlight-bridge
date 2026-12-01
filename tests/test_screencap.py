import struct
import subprocess

import numpy as np
import pytest

from clashroyalebuildabot.emulator import Emulator, decode_screencap


def test_decodes_raw_rgba_screencap():
    pixels = np.array([[[255, 0, 0, 255], [0, 255, 0, 255]]], dtype=np.uint8)
    raw = struct.pack("<III", 2, 1, 1) + pixels.tobytes()

    image = decode_screencap(raw, 2, 1)

    assert image.shape == (1, 2, 3)
    assert image.tolist() == [[[255, 0, 0], [0, 255, 0]]]


def test_accepts_android_colour_space_header():
    pixels = np.zeros((1, 1, 4), dtype=np.uint8)
    raw = struct.pack("<IIII", 1, 1, 1, 0) + pixels.tobytes()

    assert decode_screencap(raw, 1, 1).shape == (1, 1, 3)


def test_rejects_truncated_screencap():
    with pytest.raises(ValueError, match="unexpected screencap size"):
        decode_screencap(b"short", 2, 2)


def test_android_12_screencap_skips_android_14_jpeg_server(monkeypatch):
    monkeypatch.setattr(Emulator, "_check_adb", lambda self: None)
    monkeypatch.setattr(Emulator, "_restart_server", lambda self: None)
    monkeypatch.setattr(
        Emulator, "_get_valid_device_serial", lambda self: self.device_serial
    )
    monkeypatch.setattr(
        Emulator,
        "_run_command",
        lambda self, command: "Physical size: 720x1280",
    )

    def unexpected(self):
        pytest.fail(
            "screencap must not require Android 14 or run the JPEG server"
        )

    monkeypatch.setattr(Emulator, "_check_android_version", unexpected)
    monkeypatch.setattr(Emulator, "_start_jpeg_screen", unexpected)
    pixels = bytes([255, 0, 0, 255]) * (720 * 1280)
    raw = struct.pack("<IIII", 720, 1280, 1, 0) + pixels

    def capture(command, **kwargs):
        assert command[1:] == ["-s", "api-32-device", "exec-out", "screencap"]
        return subprocess.CompletedProcess(command, 0, stdout=raw)

    monkeypatch.setattr(subprocess, "run", capture)
    emulator = Emulator("api-32-device", frame_source="screencap")
    try:
        image = emulator.take_screenshot()
        assert image is not None
        assert image.shape == (652, 368, 3)
        assert image[0, 0].tolist() == [255, 0, 0]
    finally:
        emulator.close()
    assert emulator.take_screenshot() is None

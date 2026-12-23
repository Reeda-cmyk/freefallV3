"""Keys in Windows Credential Manager (keystore.py)."""

import sys

import pytest

from freefall import keystore


def test_no_store_off_windows(monkeypatch):
    monkeypatch.setattr(keystore.sys, "platform", "linux")
    assert not keystore.available() and keystore.read("X") is None and keystore.forget("X") is False
    with pytest.raises(OSError):
        keystore.save("X", "value")


@pytest.mark.skipif(sys.platform != "win32", reason="calls Credential Manager")
def test_a_key_is_saved_read_and_deleted():
    name = "FREEFALL_TEST_KEY_DO_NOT_KEEP"
    try:
        keystore.save(name, "sk-test-0000000000000000")
        assert keystore.read(name) == "sk-test-0000000000000000"
        keystore.save(name, "second")
        assert keystore.read(name) == "second"
    finally:
        assert keystore.forget(name) is True
    assert keystore.read(name) is None and keystore.forget(name) is False

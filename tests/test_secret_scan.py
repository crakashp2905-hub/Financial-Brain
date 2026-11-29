from __future__ import annotations

from pathlib import Path

from scripts.scan_secrets import scan


def test_scanner_reports_location_and_rule_but_never_secret_value(tmp_path: Path) -> None:
    source = tmp_path / ".env.production"
    key_name = "KITE_ACCESS_" + "TOKEN"
    fake_token = "abcdefghijklmnop" + "1234567890"
    source.write_text(f"{key_name}={fake_token}\n", encoding="utf-8")

    result = scan([source], tmp_path)

    assert result == [".env.production:1: KITE_CREDENTIAL"]
    assert fake_token not in str(result)


def test_scanner_detects_extensionless_private_key_file(tmp_path: Path) -> None:
    source = tmp_path / "credentials"
    private_key_header = "-----BEGIN " + "PRIVATE KEY-----"
    source.write_text(private_key_header + "\n", encoding="utf-8")

    assert scan([source], tmp_path) == ["credentials:1: PRIVATE_KEY"]


def test_scanner_ignores_binary_data(tmp_path: Path) -> None:
    source = tmp_path / "image.bin"
    source.write_bytes(b"\0AKIA1234567890ABCDEF")

    assert scan([source], tmp_path) == []

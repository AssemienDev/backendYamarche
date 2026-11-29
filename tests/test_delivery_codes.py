from app.services.delivery_codes import (
    CODE_LENGTH,
    TOKEN_LENGTH,
    new_delivery_code,
    new_pickup_token,
    only_digits,
    parse_scan,
    qr_payload,
    safe_equal,
)


def test_new_pickup_token_shape():
    token = new_pickup_token()
    assert len(token) == TOKEN_LENGTH
    assert all(ch in "ABCDEFGHJKLMNPQRSTUVWXYZ23456789" for ch in token)


def test_new_delivery_code_shape():
    code = new_delivery_code()
    assert len(code) == CODE_LENGTH
    assert code.isdigit()


def test_qr_payload():
    assert qr_payload("abc123", "TOKEN") == "YAM1:abc123:TOKEN"


def test_parse_scan_qr():
    parsed = parse_scan("YAM1:order-1:abcDEF1234")
    assert parsed == {"order_id": "order-1", "token": "ABCDEF1234"}


def test_parse_scan_raw_token():
    assert parse_scan("abcdefghij") == {"order_id": None, "token": "ABCDEFGHIJ"}


def test_parse_scan_invalid():
    assert parse_scan("") is None
    assert parse_scan("123") is None


def test_safe_equal():
    assert safe_equal("abc", "abc") is True
    assert safe_equal("abc", "abd") is False
    assert safe_equal("abc", "abcd") is False


def test_only_digits():
    assert only_digits("a1b2c3") == "123"
    assert only_digits(None) == ""
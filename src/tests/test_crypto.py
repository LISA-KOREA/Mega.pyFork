import pytest

from mega.crypto import (a32_to_base64, base64_to_a32, chunk_mac, decrypt_attr,
                         encrypt_attr, get_chunks, make_id, random_a32,
                         str_to_a32, a32_to_str)


@pytest.mark.parametrize('file_size, exp_result', [
    (10, ((0, 10), )),
    (1000, ((0, 1000), )),
    (1000000, ((0, 131072), (131072, 262144), (393216, 393216),
               (786432, 213568))),
    (10000000, ((0, 131072), (131072, 262144), (393216, 393216),
                (786432, 524288), (1310720, 655360), (1966080, 786432),
                (2752512, 917504), (3670016, 1048576), (4718592, 1048576),
                (5767168, 1048576), (6815744, 1048576), (7864320, 1048576),
                (8912896, 1048576), (9961472, 38528))),
])
def test_get_chunks(file_size, exp_result):
    assert tuple(get_chunks(file_size)) == exp_result


def test_attr_roundtrip_keeps_non_ascii_names():
    key = (1, 2, 3, 4)
    attr = {'n': 'héllo ☃.txt'}
    assert decrypt_attr(encrypt_attr(attr, key), key) == attr


def test_decrypt_attr_wrong_key_returns_false():
    assert decrypt_attr(encrypt_attr({'n': 'x'}, (1, 2, 3, 4)),
                        (9, 9, 9, 9)) is False


def test_a32_helpers_roundtrip():
    assert str_to_a32(a32_to_str((1, 2, 3))) == (1, 2, 3)
    assert base64_to_a32(a32_to_base64((5, 6, 7, 8))) == (5, 6, 7, 8)


def test_random_helpers():
    assert len(make_id(10)) == 10
    # regression: anonymous login used to repeat one word four times
    assert len(set(random_a32(8))) > 1


def test_chunk_mac_empty_chunk_is_none():
    assert chunk_mac(b'k' * 16, b'i' * 16, b'') is None
    assert len(chunk_mac(b'k' * 16, b'i' * 16, b'abc')) == 16

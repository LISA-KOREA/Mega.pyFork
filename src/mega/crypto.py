"""Low level crypto / encoding helpers used by the Mega client."""
import base64
import json
import secrets
import struct

from Crypto.Cipher import AES

_ZERO_IV = b'\0' * 16
_ID_CHARS = ('ABCDEFGHIJKLMNOPQRSTUVWXYZ'
             'abcdefghijklmnopqrstuvwxyz0123456789')


def aes_cbc_encrypt(data, key):
    return AES.new(key, AES.MODE_CBC, _ZERO_IV).encrypt(data)


def aes_cbc_decrypt(data, key):
    return AES.new(key, AES.MODE_CBC, _ZERO_IV).decrypt(data)


def aes_cbc_encrypt_a32(data, key):
    return str_to_a32(aes_cbc_encrypt(a32_to_str(data), a32_to_str(key)))


def aes_cbc_decrypt_a32(data, key):
    return str_to_a32(aes_cbc_decrypt(a32_to_str(data), a32_to_str(key)))


def stringhash(string, aeskey):
    s32 = str_to_a32(string)
    h32 = [0, 0, 0, 0]
    for i in range(len(s32)):
        h32[i % 4] ^= s32[i]
    for _ in range(0x4000):
        h32 = aes_cbc_encrypt_a32(h32, aeskey)
    return a32_to_base64((h32[0], h32[2]))


def prepare_key(arr):
    pkey = [0x93C467E3, 0x7DB0C7A4, 0xD1BE3F81, 0x0152CB56]
    for _ in range(0x10000):
        for j in range(0, len(arr), 4):
            key = [0, 0, 0, 0]
            for i in range(4):
                if i + j < len(arr):
                    key[i] = arr[i + j]
            pkey = aes_cbc_encrypt_a32(pkey, key)
    return pkey


def encrypt_key(a, key):
    return sum((aes_cbc_encrypt_a32(a[i:i + 4], key)
                for i in range(0, len(a), 4)), ())


def decrypt_key(a, key):
    return sum((aes_cbc_decrypt_a32(a[i:i + 4], key)
                for i in range(0, len(a), 4)), ())


def encrypt_attr(attr, key):
    data = ('MEGA' + json.dumps(attr)).encode('utf-8')
    if len(data) % 16:
        data += b'\0' * (16 - len(data) % 16)
    return aes_cbc_encrypt(data, a32_to_str(key))


def decrypt_attr(attr, key):
    """Decrypt node attributes, returns ``False`` if the key is wrong."""
    data = aes_cbc_decrypt(attr, a32_to_str(key)).rstrip(b'\0')
    if not data.startswith(b'MEGA{"'):
        return False
    try:
        # Mega stores names as raw UTF-8 (latin-1 decoding mangled
        # non-ASCII file names in previous versions).
        return json.loads(data[4:].decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return False


def a32_to_str(a):
    return struct.pack('>%dI' % len(a), *a)


def str_to_a32(b):
    if isinstance(b, str):
        b = b.encode('utf-8')
    if len(b) % 4:
        # pad to multiple of 4
        b += b'\0' * (4 - len(b) % 4)
    return struct.unpack('>%dI' % (len(b) // 4), b)


def mpi_to_int(s):
    """
    A Multi-precision integer is encoded as a series of bytes in big-endian
    order. The first two bytes are a header which tell the number of bits in
    the integer. The rest of the bytes are the integer.
    """
    return int.from_bytes(s[2:], 'big')


def extended_gcd(a, b):
    if a == 0:
        return (b, 0, 1)
    g, y, x = extended_gcd(b % a, a)
    return (g, x - (b // a) * y, y)


def modular_inverse(a, m):
    g, x, _ = extended_gcd(a, m)
    if g != 1:
        raise ValueError('modular inverse does not exist')
    return x % m


def base64_url_decode(data):
    data += '=='[(2 - len(data) * 3) % 4:]
    for search, replace in (('-', '+'), ('_', '/'), (',', '')):
        data = data.replace(search, replace)
    return base64.b64decode(data)


def base64_to_a32(s):
    return str_to_a32(base64_url_decode(s))


def base64_url_encode(data):
    data = base64.b64encode(data).decode('ascii')
    for search, replace in (('+', '-'), ('/', '_'), ('=', '')):
        data = data.replace(search, replace)
    return data


def a32_to_base64(a):
    return base64_url_encode(a32_to_str(a))


def get_chunks(size):
    p = 0
    s = 0x20000
    while p + s < size:
        yield (p, s)
        p += s
        if s < 0x100000:
            s += 0x20000
    yield (p, size - p)


def chunk_mac(key, iv_str, chunk):
    """
    CBC-MAC of a single chunk (zero padded to a block boundary), as used by
    Mega's file integrity check. Returns the 16 byte MAC or ``None`` for an
    empty chunk.
    """
    if not chunk:
        return None
    if len(chunk) % 16:
        chunk += b'\0' * (16 - len(chunk) % 16)
    return AES.new(key, AES.MODE_CBC, iv_str).encrypt(chunk)[-16:]


def random_a32(count):
    """Cryptographically secure list of ``count`` random 32 bit words."""
    return [secrets.randbits(32) for _ in range(count)]


def make_id(length):
    return ''.join(secrets.choice(_ID_CHARS) for _ in range(length))

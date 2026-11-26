"""CityHash64 (v1.0.3) — так игра хеширует пути файлов внутри .scs-архивов."""

M = (1 << 64) - 1
K0 = 0xC3A5C85C97CB3127
K1 = 0xB492B66FBE98F273
K2 = 0x9AE16A3B2F90404F
K3 = 0xC949D7C7509E6557
KMUL = 0x9DDFEA08EB382D69


def _f64(s: bytes, i: int) -> int:
    return int.from_bytes(s[i:i + 8], "little")


def _f32(s: bytes, i: int) -> int:
    return int.from_bytes(s[i:i + 4], "little")


def _rot(v: int, sh: int) -> int:
    v &= M
    return v if sh == 0 else ((v >> sh) | (v << (64 - sh))) & M


def _smix(v: int) -> int:
    v &= M
    return v ^ (v >> 47)


def _unused_bswap(v: int) -> int:
    return int.from_bytes((v & M).to_bytes(8, "little"), "big")


def _h16(u: int, v: int, mul: int = KMUL) -> int:
    u &= M
    v &= M
    a = ((u ^ v) * mul) & M
    a ^= a >> 47
    b = ((v ^ a) * mul) & M
    b ^= b >> 47
    return (b * mul) & M


def _len0to16(s: bytes) -> int:
    n = len(s)
    if n > 8:
        a = _f64(s, 0)
        b = _f64(s, n - 8)
        return _h16(a, _rot(b + n, n)) ^ b
    if n >= 4:
        a = _f32(s, 0)
        return _h16(n + (a << 3), _f32(s, n - 4))
    if n > 0:
        a, b, c = s[0], s[n >> 1], s[n - 1]
        y = a + (b << 8)
        z = n + (c << 2)
        return (_smix((y * K2) ^ (z * K3)) * K2) & M
    return K2


def _len17to32(s: bytes) -> int:
    n = len(s)
    a = (_f64(s, 0) * K1) & M
    b = _f64(s, 8)
    c = (_f64(s, n - 8) * K2) & M
    d = (_f64(s, n - 16) * K0) & M
    return _h16(_rot(a - b, 43) + _rot(c, 30) + d, a + _rot(b ^ K3, 20) - c + n)


def _weak(w, x, y, z, a, b):
    a = (a + w) & M
    b = _rot(b + a + z, 21)
    c = a
    a = (a + x + y) & M
    b = (b + _rot(a, 44)) & M
    return (a + z) & M, (b + c) & M


def _weak_s(s: bytes, i: int, a: int, b: int):
    return _weak(_f64(s, i), _f64(s, i + 8), _f64(s, i + 16), _f64(s, i + 24), a, b)


def _len33to64(s: bytes) -> int:
    n = len(s)
    z = _f64(s, 24)
    a = (_f64(s, 0) + (n + _f64(s, n - 16)) * K0) & M
    b = _rot(a + z, 52)
    c = _rot(a, 37)
    a = (a + _f64(s, 8)) & M
    c = (c + _rot(a, 7)) & M
    a = (a + _f64(s, 16)) & M
    vf = (a + z) & M
    vs = (b + _rot(a, 31) + c) & M
    a = (_f64(s, 16) + _f64(s, n - 32)) & M
    z = _f64(s, n - 8)
    b = _rot(a + z, 52)
    c = _rot(a, 37)
    a = (a + _f64(s, n - 24)) & M
    c = (c + _rot(a, 7)) & M
    a = (a + _f64(s, n - 16)) & M
    wf = (a + z) & M
    ws = (b + _rot(a, 31) + c) & M
    r = _smix((vf + ws) * K2 + (wf + vs) * K0)
    return (_smix(r * K0 + vs) * K2) & M


def city64(data: bytes | str) -> int:
    s = data.encode("utf-8") if isinstance(data, str) else data
    n = len(s)
    if n <= 32:
        return _len0to16(s) if n <= 16 else _len17to32(s)
    if n <= 64:
        return _len33to64(s)

    x = _f64(s, n - 40)
    y = (_f64(s, n - 16) + _f64(s, n - 56)) & M
    z = _h16(_f64(s, n - 48) + n, _f64(s, n - 24))
    v = _weak_s(s, n - 64, n, z)
    w = _weak_s(s, n - 32, y + K1, x)
    x = (x * K1 + _f64(s, 0)) & M

    left = (n - 1) & ~63
    pos = 0
    while True:
        x = (_rot(x + y + v[0] + _f64(s, pos + 8), 37) * K1) & M
        y = (_rot(y + v[1] + _f64(s, pos + 48), 42) * K1) & M
        x ^= w[1]
        y = (y + v[0] + _f64(s, pos + 40)) & M
        z = (_rot(z + w[0], 33) * K1) & M
        v = _weak_s(s, pos, (v[1] * K1) & M, (x + w[0]) & M)
        w = _weak_s(s, pos + 32, (z + w[1]) & M, (y + _f64(s, pos + 16)) & M)
        z, x = x, z
        pos += 64
        left -= 64
        if left == 0:
            break

    return _h16(_h16(v[0], w[0]) + _smix(y) * K1 + z, _h16(v[1], w[1]) + x)

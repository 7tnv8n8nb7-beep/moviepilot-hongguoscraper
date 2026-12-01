"""
红果/番茄弹幕接口签名（X-Gorgon / X-Ladon / X-Argus）—— 纯 Python 实现，零外部依赖。

来源：移植自 jackotom/hongguo-drama 的 src/native/danmaku-sign.js，
其源头是 nas-backend/danmaku.py（Go 版 guoapp 的 Python 移植）。
算法无官方文档，靠黄金向量逐字节对齐验证（见本文件底部自检）。

硬性约束（照抄参考实现，勿"修正"）：
  - X-Gorgon 的 RC4 密钥调度是 box[i] = box[j] 赋值而非交换。
  - 所有 64 位运算显式掩码到 uint64，移位语义对齐 JS BigInt.asUintN。
  - AES-128-CBC 要求明文已是 16 的整数倍，绝不追加填充。
仅用标准库：hashlib / base64 / urllib.parse。
"""
import base64
import hashlib
import urllib.parse

M64 = (1 << 64) - 1
M32 = (1 << 32) - 1

ARGUS_KEY = bytes.fromhex(
    "ac1adaae95a7af94a5114ab3b3a97dd80050aa0a39314c40528caec95256c28c")

# ---------------- 摘要 ----------------

def md5(data: bytes) -> bytes:
    return hashlib.md5(data).digest()

def _sm3_pure(data: bytes) -> bytes:
    """SM3 (GB/T 32905) 纯 Python 实现。"""
    source = bytearray(data)
    length = len(source)
    source.append(0x80)
    while len(source) % 64 != 56:
        source.append(0)
    source.extend((length * 8).to_bytes(8, 'big'))
    state = [0x7380166F, 0x4914B2B9, 0x172442D7, 0xDA8A0600,
             0xA96F30BC, 0x163138AA, 0xE38DEE4D, 0xB0FB0E4E]

    def rotl(x, n):
        n &= 31
        return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF

    W = [0] * 68
    for offset in range(0, len(source), 64):
        for i in range(16):
            W[i] = int.from_bytes(source[offset + i * 4: offset + i * 4 + 4], 'big')
        for i in range(16, 68):
            x = W[i - 16] ^ W[i - 9] ^ rotl(W[i - 3], 15)
            W[i] = (x ^ rotl(x, 15) ^ rotl(x, 23) ^ rotl(W[i - 13], 7) ^ W[i - 6]) & 0xFFFFFFFF
        a, b, c, d, e, f, g, h = state
        for i in range(64):
            a12 = rotl(a, 12)
            tj = 0x79CC4519 if i < 16 else 0x7A879D8A
            s1 = rotl((a12 + e + rotl(tj, i)) & 0xFFFFFFFF, 7)
            s2 = s1 ^ a12
            if i < 16:
                ff = a ^ b ^ c
                gg = e ^ f ^ g
            else:
                ff = (a & b) | (a & c) | (b & c)
                gg = (e & f) | ((~e & 0xFFFFFFFF) & g)
            t1 = (ff + d + s2 + (W[i] ^ W[i + 4])) & 0xFFFFFFFF
            t2 = (gg + h + s1 + W[i]) & 0xFFFFFFFF
            d = c
            c = rotl(b, 9)
            b = a
            a = t1
            h = g
            g = rotl(f, 19)
            f = e
            e = (t2 ^ rotl(t2, 9) ^ rotl(t2, 17)) & 0xFFFFFFFF
        nxt = [a, b, c, d, e, f, g, h]
        for i in range(8):
            state[i] ^= nxt[i]
    out = bytearray()
    for v in state:
        out.extend(v.to_bytes(4, 'big'))
    return bytes(out)

def sm3(data: bytes) -> bytes:
    # 优先用系统实现（更快），但结果需与标准一致；hashlib 的 sm3 与国标一致。
    try:
        h = hashlib.new('sm3')
        h.update(data)
        return h.digest()
    except Exception:
        return _sm3_pure(data)

# ---------------- 位运算 ----------------

def rotl32(x, n):
    x &= 0xFFFFFFFF
    s = n & 31
    return ((x << s) | (x >> ((32 - s) & 31))) & 0xFFFFFFFF

def rotl64(x, n):
    x &= M64
    s = n % 64
    return ((x << s) | (x >> ((64 - s) & 63))) & M64

def rotr64(x, n):
    return rotl64(x, -n)

def rotl8(x, n):
    x &= 0xFF
    s = n & 7
    return ((x << s) | (x >> ((8 - s) & 7))) & 0xFF

def reverse8(x):
    x &= 0xFF
    x = ((x & 0xF0) >> 4) | ((x & 0x0F) << 4)
    x = ((x & 0xCC) >> 2) | ((x & 0x33) << 2)
    x = ((x & 0xAA) >> 1) | ((x & 0x55) << 1)
    return x & 0xFF

def pad(data: bytes) -> bytes:
    n = 16 - (len(data) % 16)
    return data + bytes([n]) * n

def u64le(buf, off=0):
    return int.from_bytes(buf[off:off + 8], 'little')

def put_u64le(buf, off, value):
    buf[off:off + 8] = (value & M64).to_bytes(8, 'little')

def uvarint(value):
    v = value & M64
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)

def new_device_id(random_bytes: bytes) -> str:
    raw = int.from_bytes(random_bytes[:8], 'little') & M64
    return str(1000000000000000000 + (raw % 8000000000000000000))

# ---------------- query ----------------

def base_params(device_id, install_id):
    return {
        "aid": "8662", "app_name": "novelread", "version_code": "73532",
        "version_name": "7.3.5.32", "manifest_version_code": "73532",
        "update_version_code": "73532", "channel": "update_64",
        "device_platform": "android", "os": "android", "ssmix": "a",
        "device_type": "25053RT47C", "device_brand": "Redmi", "language": "zh",
        "os_api": "36", "os_version": "16", "resolution": "1280*2772",
        "dpi": "520", "ac": "wifi", "device_id": device_id, "iid": install_id,
    }

def build_query(stamp_ms, device_id, install_id):
    params = base_params(device_id, install_id)
    params["_rticket"] = str(stamp_ms)
    # Python quote_plus 默认行为，键按字典序
    return urllib.parse.urlencode(sorted(params.items()))

# ---------------- AES-128-CBC encrypt (no padding) ----------------

_SBOX = [
0x63,0x7c,0x77,0x7b,0xf2,0x6b,0x6f,0xc5,0x30,0x01,0x67,0x2b,0xfe,0xd7,0xab,0x76,
0xca,0x82,0xc9,0x7d,0xfa,0x59,0x47,0xf0,0xad,0xd4,0xa2,0xaf,0x9c,0xa4,0x72,0xc0,
0xb7,0xfd,0x93,0x26,0x36,0x3f,0xf7,0xcc,0x34,0xa5,0xe5,0xf1,0x71,0xd8,0x31,0x15,
0x04,0xc7,0x23,0xc3,0x18,0x96,0x05,0x9a,0x07,0x12,0x80,0xe2,0xeb,0x27,0xb2,0x75,
0x09,0x83,0x2c,0x1a,0x1b,0x6e,0x5a,0xa0,0x52,0x3b,0xd6,0xb3,0x29,0xe3,0x2f,0x84,
0x53,0xd1,0x00,0xed,0x20,0xfc,0xb1,0x5b,0x6a,0xcb,0xbe,0x39,0x4a,0x4c,0x58,0xcf,
0xd0,0xef,0xaa,0xfb,0x43,0x4d,0x33,0x85,0x45,0xf9,0x02,0x7f,0x50,0x3c,0x9f,0xa8,
0x51,0xa3,0x40,0x8f,0x92,0x9d,0x38,0xf5,0xbc,0xb6,0xda,0x21,0x10,0xff,0xf3,0xd2,
0xcd,0x0c,0x13,0xec,0x5f,0x97,0x44,0x17,0xc4,0xa7,0x7e,0x3d,0x64,0x5d,0x19,0x73,
0x60,0x81,0x4f,0xdc,0x22,0x2a,0x90,0x88,0x46,0xee,0xb8,0x14,0xde,0x5e,0x0b,0xdb,
0xe0,0x32,0x3a,0x0a,0x49,0x06,0x24,0x5c,0xc2,0xd3,0xac,0x62,0x91,0x95,0xe4,0x79,
0xe7,0xc8,0x37,0x6d,0x8d,0xd5,0x4e,0xa9,0x6c,0x56,0xf4,0xea,0x65,0x7a,0xae,0x08,
0xba,0x78,0x25,0x2e,0x1c,0xa6,0xb4,0xc6,0xe8,0xdd,0x74,0x1f,0x4b,0xbd,0x8b,0x8a,
0x70,0x3e,0xb5,0x66,0x48,0x03,0xf6,0x0e,0x61,0x35,0x57,0xb9,0x86,0xc1,0x1d,0x9e,
0xe1,0xf8,0x98,0x11,0x69,0xd9,0x8e,0x94,0x9b,0x1e,0x87,0xe9,0xce,0x55,0x28,0xdf,
0x8c,0xa1,0x89,0x0d,0xbf,0xe6,0x42,0x68,0x41,0x99,0x2d,0x0f,0xb0,0x54,0xbb,0x16]

def _xtime(a):
    a <<= 1
    if a & 0x100:
        a = (a ^ 0x1B) & 0xFF
    return a

def _key_expand(key):
    # AES-128: 44 words
    w = [list(key[i*4:i*4+4]) for i in range(4)]
    rcon = 1
    for i in range(4, 44):
        temp = list(w[i-1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([w[i-4][j] ^ temp[j] for j in range(4)])
    return w

def _add_round_key(state, w, rnd):
    for c in range(4):
        for r in range(4):
            state[r][c] ^= w[rnd*4+c][r]

def _sub_bytes(state):
    for r in range(4):
        for c in range(4):
            state[r][c] = _SBOX[state[r][c]]

def _shift_rows(state):
    for r in range(1, 4):
        state[r] = state[r][r:] + state[r][:r]

def _mix_columns(state):
    for c in range(4):
        a = [state[r][c] for r in range(4)]
        state[0][c] = _xtime(a[0]) ^ (_xtime(a[1]) ^ a[1]) ^ a[2] ^ a[3]
        state[1][c] = a[0] ^ _xtime(a[1]) ^ (_xtime(a[2]) ^ a[2]) ^ a[3]
        state[2][c] = a[0] ^ a[1] ^ _xtime(a[2]) ^ (_xtime(a[3]) ^ a[3])
        state[3][c] = (_xtime(a[0]) ^ a[0]) ^ a[1] ^ a[2] ^ _xtime(a[3])

def aes_encrypt_cbc_nopad(data: bytes, key: bytes, iv: bytes) -> bytes:
    assert len(data) % 16 == 0 and len(key) == 16 and len(iv) == 16
    w = _key_expand(key)
    out = bytearray()
    prev = list(iv)
    for off in range(0, len(data), 16):
        # CBC：先把明文块与前一块密文（首块为 IV）异或，再做 AES 块加密
        raw = data[off:off + 16]
        block = [raw[i] ^ prev[i] for i in range(16)]
        state = [[block[c*4+r] for c in range(4)] for r in range(4)]
        _add_round_key(state, w, 0)
        for rnd in range(1, 10):
            _sub_bytes(state)
            _shift_rows(state)
            _mix_columns(state)
            _add_round_key(state, w, rnd)
        _sub_bytes(state)
        _shift_rows(state)
        _add_round_key(state, w, 10)
        cipher = bytearray(16)
        for r in range(4):
            for c in range(4):
                cipher[c*4+r] = state[r][c]
        out.extend(cipher)
        prev = cipher
    return bytes(out)

# ---------------- X-Gorgon ----------------

def comment_xgorgon(raw_query: str, stamp: int, nonce: bytes) -> str:
    head2 = ((nonce[0] % 7) + 1) << 5
    head3 = 0xE0 | (nonce[1] & 0x0F)
    seed = bytearray(20)
    digest = md5(raw_query.encode('utf-8'))
    seed[0:4] = digest[0:4]
    seed[12:16] = bytes([0, 1, 7, 4])
    seed[16:20] = (stamp & M32).to_bytes(4, 'big')
    key = bytes([0x4A, 0x00, 0x16, head3, 0x47, 0x6C, 0x00, head2 & 0xFF])
    box = list(range(256))
    j = 0
    for i in range(256):
        j = (j + box[i] + key[i & 7]) & 0xFF
        box[i] = box[j]  # 赋值而非交换（参考实现特性）
    j = 0
    for offset in range(20):
        i = (offset + 1) & 0xFF
        j = (j + box[i]) & 0xFF
        box[i] = box[j]
        seed[offset] ^= box[(box[i] + box[j]) & 0xFF]
    for i in range(20):
        seed[i] = (reverse8(rotl8(seed[i], 4) ^ seed[(i + 1) % 20]) ^ 0xEB) & 0xFF
    head = bytes([0x84, 0x04, head2 & 0xFF, head3 & 0xFF, 0x00, 0x00])
    return (head + bytes(seed)).hex()

# ---------------- X-Ladon ----------------

def comment_ladon(aid, timestamp, prefix: bytes) -> str:
    digest = md5(prefix + str(aid).encode('utf-8')).hex().encode('ascii')
    left = u64le(digest, 0)
    right = u64le(digest, 8)
    queue = [u64le(digest, 16), u64le(digest, 24)]
    keys = []
    for i in range(34):
        keys.append(left)
        mixed = (rotr64(right, 8) + left) ^ i & M64
        mixed &= M64
        queue.append(mixed)
        left = (mixed ^ rotl64(left, 3)) & M64
        right = queue.pop(0)
    data = bytearray(pad(f"{int(timestamp)}-1611921764-3019".encode('utf-8')))
    for off in range(0, len(data), 16):
        bl = u64le(data, off)
        br = u64le(data, off + 8)
        for key in keys:
            br = (key ^ ((bl + rotr64(br, 8)) & M64)) & M64
            bl = (br ^ rotl64(bl, 3)) & M64
        put_u64le(data, off, bl)
        put_u64le(data, off + 8, br)
    return base64.b64encode(prefix + bytes(data)).decode('ascii')

# ---------------- X-Argus ----------------

def comment_argus(raw_query: str, timestamp, nonce: bytes) -> str:
    key = ARGUS_KEY
    parts = bytearray()

    def varint(field, value):
        parts.extend(uvarint(field * 8))
        parts.extend(uvarint(value))

    def bytes_field(field, value: bytes):
        parts.extend(uvarint(field * 8 + 2))
        parts.extend(uvarint(len(value)))
        parts.extend(value)

    varint(1, 0x20200929 * 2)
    varint(2, 2)
    varint(3, int.from_bytes(nonce[6:10], 'little'))
    bytes_field(4, b'3019')
    bytes_field(6, b'1611921764')
    bytes_field(7, b'6.8.1.32')
    bytes_field(8, b'v04.07.01-ml-android')
    varint(9, 135135744)
    bytes_field(10, bytes(8))
    varint(12, int(timestamp) * 2)

    body_hash = sm3(bytes(16))
    query_hash = sm3(raw_query.encode('utf-8'))
    bytes_field(13, body_hash[0:6])
    bytes_field(14, query_hash[0:6])

    nested = bytearray([0x08, (2 + (nonce[10] % 49) * 2) & 0xFF])
    for field in (2, 3, 4):
        nested.extend(uvarint(field * 8))
        nested.extend(uvarint(1388734))
    bytes_field(15, bytes(nested))
    bytes_field(20, b'none')
    varint(21, 738)

    data = bytearray(pad(bytes(parts)))
    derived = sm3(key + bytes([0x3C, 0xCC, 0x56, 0x7B]) + key)
    rounds = [0] * 72
    for i in range(4):
        rounds[i] = u64le(derived, i * 8)
    for i in range(4, 72):
        mixed = (rotr64(rounds[i-1], 3) ^ rounds[i-3]) & M64
        mixed ^= rotr64(mixed, 1)
        mixed &= M64
        rounds[i] = ((~rounds[i-4] & M64) ^ mixed
                     ^ (((0x3DC94C3A046D678B >> ((i - 4) % 62)) & 1))
                     ^ 3) & M64
    for off in range(0, len(data), 16):
        left = u64le(data, off)
        right = u64le(data, off + 8)
        for rnd in rounds:
            nxt = (left ^ (rotl64(right, 1) & rotl64(right, 8))
                   ^ rotl64(right, 2) ^ rnd) & M64
            left = right
            right = nxt
        put_u64le(data, off, left)
        put_u64le(data, off + 8, right)
    xor = bytes([0xD0, 0x4F, 0xFD, 0xFF]) * 2
    for i in range(len(data)):
        data[i] ^= xor[i % 8]
    reversed_blob = bytes(reversed(xor + bytes(data)))
    container = pad(bytes([0xA6, 0xE7, 0x83, 0xEE, 0x70, 0x01, 0x10, 0x09, 0x18])
                    + reversed_blob + bytes([0x56, 0x7B]))
    enc = aes_encrypt_cbc_nopad(container, md5(key[0:16]), md5(key[16:]))
    return base64.b64encode(bytes([0x3C, 0xCC]) + enc).decode('ascii')

# ---------------- 头部组装 ----------------

def sign_comment_headers(raw_query, stamp, nonce, aid="8662"):
    return {
        "X-Gorgon": comment_xgorgon(raw_query, stamp, nonce),
        "X-Khronos": str(int(stamp)),
        "X-SS-Req-Ticket": str(int(stamp) * 1000),
        "X-SS-STUB": "",
        "X-Argus": comment_argus(raw_query, stamp, nonce),
        "X-Ladon": comment_ladon(aid, stamp, nonce[2:6]),
    }

def build_sign(stamp_ms, device_id, install_id, nonce):
    """返回 (raw_query, headers)。nonce 必须为 11 字节。"""
    raw_query = build_query(stamp_ms, device_id, install_id)
    stamp = stamp_ms // 1000
    return raw_query, sign_comment_headers(raw_query, stamp, nonce)


# ---------------- 自检：黄金向量 ----------------
if __name__ == "__main__":
    import json, os, sys
    vf = os.path.join(os.path.dirname(__file__), "vectors.json")
    if not os.path.exists(vf):
        vf = "E:/AI/2026-11-15-19-40-11/vectors.json"
    fixture = json.load(open(vf, encoding="utf-8"))
    ok = True
    for v in fixture["vectors"]:
        q = build_query(v["stamp_ms"], v["device_id"], v["install_id"])
        nonce = bytes.fromhex(v["nonce_hex"])
        h = sign_comment_headers(q, v["stamp"], nonce, v["aid"])
        checks = {
            "raw_query": (q, v["raw_query"]),
            "X-Gorgon": (h["X-Gorgon"], v["x_gorgon"]),
            "X-Ladon": (h["X-Ladon"], v["x_ladon"]),
            "X-Argus": (h["X-Argus"], v["x_argus"]),
        }
        for name, (got, want) in checks.items():
            good = got == want
            print(f"stamp={v['stamp']} {name}: {'OK' if good else 'FAIL'}")
            if not good:
                ok = False
                print("  got :", got[:120])
                print("  want:", want[:120])
    # SM3 标准向量
    sm3_cases = [
        (b"abc", "66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0"),
        (b"abcd" * 16, "debe9ff92275b8a138604889c18e5a4d6fdb70e5387e5765293dcba39c0c5732"),
        (b"", "1ab21d8355cfa17f8e61194831e81a8f22bec8c728fefb747ed035eb5082aa2b"),
    ]
    for data, want in sm3_cases:
        got = _sm3_pure(data).hex()
        good = got == want
        print(f"SM3({data[:8]!r}): {'OK' if good else 'FAIL'}")
        if not good:
            ok = False
            print("  got :", got)
            print("  want:", want)
    print("ALL PASS" if ok else "SOME FAILED")
    sys.exit(0 if ok else 1)

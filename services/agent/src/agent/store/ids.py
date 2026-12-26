"""Case ids: `case_` + a 26-char ULID (Crockford base32, uppercase).

48-bit millisecond timestamp + 80 random bits, so ids sort by creation time. Within the same
millisecond (or if the clock steps back) the random part is incremented, so ids from one process
are strictly increasing.
"""

from __future__ import annotations

import secrets
import threading
import time

PREFIX = "case_"
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RAND_BITS = 80
_RAND_MAX = (1 << _RAND_BITS) - 1

_lock = threading.Lock()
_last: tuple[int, int] = (0, 0)  # (ms, random)


def _encode(value: int) -> str:
    out = []
    for _ in range(26):
        out.append(CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(out))


def new_case_id() -> str:
    global _last
    with _lock:
        ms = time.time_ns() // 1_000_000
        last_ms, last_rand = _last
        if ms > last_ms:
            rand = secrets.randbits(_RAND_BITS)
        elif last_rand < _RAND_MAX:
            ms, rand = last_ms, last_rand + 1
        else:  # random part exhausted within one ms: borrow the next millisecond
            ms, rand = last_ms + 1, secrets.randbits(_RAND_BITS)
        _last = (ms, rand)
    return PREFIX + _encode((ms << _RAND_BITS) | rand)

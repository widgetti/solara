"""Framework-independent HTTP body compression helpers (shared by Starlette and Flask)."""

import gzip
import re
from typing import Any, Dict, Optional

try:
    import brotli
except ImportError:  # optional, opt-in with the solara[brotli] or solara-server[brotli] extra
    brotli = None  # type: ignore

# 9 as GZipMiddleware used before, so a client without brotli gets no more bytes than before;
# we compress each asset only once, so the extra CPU does not matter.
GZIP_LEVEL = 9
BROTLI_QUALITY = 5


def _q_value(params: str) -> float:
    """Return the q value of the parameters of one Accept-Encoding entry: 1 when missing, 0 when invalid."""
    for param in params.split(";"):
        key, _, value = param.partition("=")
        if key.strip() == "q":
            value = value.strip()
            # the qvalue grammar of RFC 9110, section 12.4.2 (float() also takes "nan", "1e0", "0_1")
            return float(value) if re.fullmatch(r"0(\.[0-9]{0,3})?|1(\.0{0,3})?", value) else 0.0
    return 1.0


def choose_encoding(
    accept_encoding: str,
    *,
    strict_gzip_q: bool = False,
    brotli_module: Any = ...,
) -> Optional[str]:
    """Return "br", "gzip" or None (identity) for an Accept-Encoding request header.

    When ``strict_gzip_q`` is False (default, matching Starlette's GZipMiddleware),
    any occurrence of ``"gzip"`` in the raw header enables gzip so the middleware
    never re-compresses an identity response on every request. When True (e.g. Flask),
    ``gzip;q=0`` is respected as an explicit refusal. Brotli wins when the client
    gives it a q value above 0 and at least the q value of gzip. ``"*"`` is ignored.
    """
    br_mod = brotli if brotli_module is ... else brotli_module
    weights: Dict[str, float] = {}
    for part in accept_encoding.lower().split(","):
        name, _, params = part.partition(";")
        weights[name.strip()] = _q_value(params)
    if strict_gzip_q:
        gzip_ok = weights.get("gzip", 0.0) > 0.0
    else:
        # the same case-sensitive check as Starlette's GZipMiddleware, so both agree on every header
        gzip_ok = "gzip" in accept_encoding
    br = weights.get("br", 0.0)
    if br_mod is not None and br > 0 and br >= (weights.get("gzip", 0.0) if gzip_ok else 0.0):
        return "br"
    return "gzip" if gzip_ok else None


def compress_bytes(data: bytes, encoding: str, *, brotli_module: Any = ...) -> bytes:
    """Compress ``data`` with ``"br"`` or ``"gzip"``."""
    br_mod = brotli if brotli_module is ... else brotli_module
    if encoding == "br":
        assert br_mod is not None
        return br_mod.compress(data, quality=BROTLI_QUALITY)
    # mtime=0 gives the same bytes for the same content
    return gzip.compress(data, compresslevel=GZIP_LEVEL, mtime=0)

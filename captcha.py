"""Self-hosted raster PNG CAPTCHA generator and verifier (pure Python stdlib).

Produces distorted 192x60 RGB PNG challenges with zero external dependencies and
verifies challenges using HMAC-SHA256 digests, constant-time comparisons, TTL,
single-use consumption, attempt limits, and bounded in-memory stores.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import os
import secrets
import struct
import threading
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass

# Excludes visually ambiguous characters (0, O, 1, I, L)
CAPTCHA_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CAPTCHA_WIDTH = 192
CAPTCHA_HEIGHT = 60
CAPTCHA_LENGTH = 6
MAX_STORED_CHALLENGES = 4096
MAX_STORED_PASSES = 4096

# 5x7 crisp bitmap font for every character in CAPTCHA_ALPHABET
_GLYPHS_5X7: dict[str, tuple[str, ...]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "D": ("11100", "10010", "10001", "10001", "10001", "10010", "11100"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01110"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
}

_INK_PALETTE: tuple[tuple[int, int, int], ...] = (
    (12, 74, 68),
    (15, 62, 118),
    (67, 42, 118),
    (118, 42, 58),
    (22, 68, 42),
    (36, 52, 74),
)

_NOISE_PALETTE: tuple[tuple[int, int, int], ...] = (
    (156, 186, 178),
    (168, 192, 212),
    (194, 182, 206),
    (198, 196, 174),
)


def _rand_int(lo: int, hi: int) -> int:
    return lo + secrets.randbelow(hi - lo + 1)


def _rand_float(lo: float, hi: float) -> float:
    return lo + (secrets.randbelow(10_000) / 10_000.0) * (hi - lo)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + chunk_type + data + struct.pack("!I", crc)


def _encode_rgb_png(width: int, height: int, rgb: bytearray) -> bytes:
    raw = bytearray((width * 3 + 1) * height)
    stride = width * 3
    for y in range(height):
        dst = y * (stride + 1)
        src = y * stride
        raw[dst] = 0  # filter type None
        raw[dst + 1 : dst + 1 + stride] = rgb[src : src + stride]
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _blend_pixel(
    buf: bytearray,
    width: int,
    height: int,
    x: int,
    y: int,
    color: tuple[int, int, int],
    alpha: float = 1.0,
) -> None:
    if not (0 <= x < width and 0 <= y < height):
        return
    idx = (y * width + x) * 3
    if alpha >= 0.999:
        buf[idx] = color[0]
        buf[idx + 1] = color[1]
        buf[idx + 2] = color[2]
    else:
        inv = 1.0 - alpha
        buf[idx] = int(buf[idx] * inv + color[0] * alpha)
        buf[idx + 1] = int(buf[idx + 1] * inv + color[1] * alpha)
        buf[idx + 2] = int(buf[idx + 2] * inv + color[2] * alpha)


def _draw_line(
    buf: bytearray,
    width: int,
    height: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    color: tuple[int, int, int],
    thickness: int = 1,
    alpha: float = 1.0,
) -> None:
    steps = max(1, int(max(abs(x1 - x0), abs(y1 - y0))))
    for i in range(steps + 1):
        t = i / steps
        cx = int(round(x0 + (x1 - x0) * t))
        cy = int(round(y0 + (y1 - y0) * t))
        if thickness <= 1:
            _blend_pixel(buf, width, height, cx, cy, color, alpha)
        else:
            for dy in range(-thickness // 2, thickness // 2 + 1):
                for dx in range(-thickness // 2, thickness // 2 + 1):
                    _blend_pixel(buf, width, height, cx + dx, cy + dy, color, alpha)


def render_captcha_png(code: str, width: int = CAPTCHA_WIDTH, height: int = CAPTCHA_HEIGHT) -> bytes:
    """Render a distorted RGB PNG image for the given uppercase CAPTCHA code."""
    rgb = bytearray(width * height * 3)

    # 1. Soft randomized diagonal gradient background
    r0, g0, b0 = _rand_int(232, 245), _rand_int(238, 248), _rand_int(235, 247)
    r1, g1, b1 = _rand_int(214, 232), _rand_int(224, 240), _rand_int(228, 244)
    for y in range(height):
        ty = y / max(1, height - 1)
        for x in range(width):
            tx = x / max(1, width - 1)
            t = 0.55 * tx + 0.45 * ty
            idx = (y * width + x) * 3
            rgb[idx] = int(r0 + (r1 - r0) * t)
            rgb[idx + 1] = int(g0 + (g1 - g0) * t)
            rgb[idx + 2] = int(b0 + (b1 - b0) * t)

    # 2. Faint skewed grid lines
    grid_color = _NOISE_PALETTE[_rand_int(0, len(_NOISE_PALETTE) - 1)]
    grid_step = _rand_int(18, 24)
    skew = _rand_int(-8, 8)
    for gx in range(-10, width + 16, grid_step):
        _draw_line(rgb, width, height, gx, 0, gx + skew, height - 1, grid_color, 1, 0.35)
    for gy in range(10, height - 6, 16):
        _draw_line(rgb, width, height, 0, gy, width - 1, gy + _rand_int(-3, 3), grid_color, 1, 0.32)

    # 3. Background interference curves (before glyphs)
    for _ in range(4):
        nc = _NOISE_PALETTE[_rand_int(0, len(_NOISE_PALETTE) - 1)]
        amp = _rand_float(4.0, 12.0)
        freq = _rand_float(0.03, 0.075)
        phase = _rand_float(0.0, math.pi * 2)
        base_y = _rand_float(12.0, height - 12.0)
        prev_x, prev_y = 0.0, base_y + math.sin(phase) * amp
        for x in range(4, width, 4):
            ny = base_y + math.sin(x * freq + phase) * amp
            _draw_line(rgb, width, height, prev_x, prev_y, float(x), ny, nc, 1, 0.65)
            prev_x, prev_y = float(x), ny

    # 4. Draw rotated, scaled, jittered glyphs onto separate overlay then sine-warp
    glyph_layer = bytearray(width * height * 3)
    glyph_mask = bytearray(width * height)
    char_count = max(1, len(code))
    slot_w = (width - 24) / char_count

    for idx, ch in enumerate(code.upper()):
        bitmap = _GLYPHS_5X7.get(ch)
        if bitmap is None:
            continue
        color = _INK_PALETTE[_rand_int(0, len(_INK_PALETTE) - 1)]
        angle = math.radians(_rand_float(-15.0, 15.0))
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        scale_x = _rand_float(3.4, 4.1)
        scale_y = _rand_float(3.6, 4.4)
        cx = 12.0 + slot_w * (idx + 0.5) + _rand_float(-2.5, 2.5)
        cy = height * 0.5 + _rand_float(-5.0, 5.0)
        pad = 1

        for row_idx, row_str in enumerate(bitmap):
            for col_idx, bit in enumerate(row_str):
                if bit != "1":
                    continue
                lx = (col_idx - 2.0) * scale_x
                ly = (row_idx - 3.0) * scale_y
                rx = lx * cos_a - ly * sin_a + cx
                ry = lx * sin_a + ly * cos_a + cy
                ix, iy = int(round(rx)), int(round(ry))
                for dy in range(-pad, pad + 1):
                    for dx in range(-pad, pad + 1):
                        if dx * dx + dy * dy > 2:
                            continue
                        px, py = ix + dx, iy + dy
                        if 0 <= px < width and 0 <= py < height:
                            p_i = py * width + px
                            glyph_mask[p_i] = 1
                            p3 = p_i * 3
                            glyph_layer[p3] = color[0]
                            glyph_layer[p3 + 1] = color[1]
                            glyph_layer[p3 + 2] = color[2]

    # Subtle full-image sinusoidal warp while compositing glyphs
    wx_amp = _rand_float(1.1, 2.3)
    wx_freq = _rand_float(0.08, 0.14)
    wx_phase = _rand_float(0.0, math.pi * 2)
    wy_amp = _rand_float(1.2, 2.4)
    wy_freq = _rand_float(0.045, 0.08)
    wy_phase = _rand_float(0.0, math.pi * 2)

    for y in range(height):
        shift_x = math.sin(y * wx_freq + wx_phase) * wx_amp
        for x in range(width):
            shift_y = math.sin(x * wy_freq + wy_phase) * wy_amp
            sx = int(round(x + shift_x))
            sy = int(round(y + shift_y))
            if 0 <= sx < width and 0 <= sy < height:
                si = sy * width + sx
                if glyph_mask[si]:
                    s3 = si * 3
                    d3 = (y * width + x) * 3
                    rgb[d3] = glyph_layer[s3]
                    rgb[d3 + 1] = glyph_layer[s3 + 1]
                    rgb[d3 + 2] = glyph_layer[s3 + 2]

    # 5. Thin foreground interference strokes (lightly cross characters without obscuring them)
    for _ in range(2):
        sc = _INK_PALETTE[_rand_int(0, len(_INK_PALETTE) - 1)]
        _draw_line(
            rgb,
            width,
            height,
            _rand_float(0.0, 28.0),
            _rand_float(10.0, height - 10.0),
            _rand_float(width - 28.0, float(width - 1)),
            _rand_float(10.0, height - 10.0),
            sc,
            1,
            0.28,
        )

    # 6. Light random speckle noise
    speckle_count = (width * height) // 55
    for _ in range(speckle_count):
        px = _rand_int(0, width - 1)
        py = _rand_int(0, height - 1)
        dark = secrets.randbelow(2) == 0
        sc = (
            (_rand_int(100, 145), _rand_int(115, 160), _rand_int(110, 155))
            if dark
            else (_rand_int(238, 252), _rand_int(240, 253), _rand_int(238, 252))
        )
        _blend_pixel(rgb, width, height, px, py, sc, 0.55)

    return _encode_rgb_png(width, height, rgb)


@dataclass
class _ChallengeRecord:
    digest: str
    expires_at: float
    attempts_left: int


@dataclass
class _PassRecord:
    digest: str
    expires_at: float
    uses_remaining: int


def is_captcha_enabled() -> bool:
    """Return True unless CAPTCHA_ENABLED is explicitly disabled in environment."""
    return os.getenv("CAPTCHA_ENABLED", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


class CaptchaManager:
    """Thread-safe CAPTCHA challenge issuer, verifier, and short-lived pass tracker."""

    def __init__(
        self,
        secret: bytes | None = None,
        ttl_seconds: int | None = None,
        pass_ttl_seconds: int | None = None,
        pass_uses: int | None = None,
        max_attempts: int = 3,
        length: int = CAPTCHA_LENGTH,
    ) -> None:
        env_secret = os.getenv("CAPTCHA_SECRET", "").strip()
        self._secret = (
            secret
            if secret is not None
            else (env_secret.encode("utf-8") if env_secret else secrets.token_bytes(32))
        )
        self.ttl_seconds = max(60, ttl_seconds if ttl_seconds is not None else int(os.getenv("CAPTCHA_TTL_SECONDS", "300")))
        self.pass_ttl_seconds = max(
            60,
            pass_ttl_seconds
            if pass_ttl_seconds is not None
            else int(os.getenv("CAPTCHA_PASS_TTL_SECONDS", "600")),
        )
        self.pass_uses = max(
            1,
            pass_uses if pass_uses is not None else int(os.getenv("CAPTCHA_PASS_USES", "5")),
        )
        self.max_attempts = max(1, int(max_attempts))
        self.length = max(4, min(8, int(length)))
        self._lock = threading.Lock()
        self._challenges: OrderedDict[str, _ChallengeRecord] = OrderedDict()
        self._passes: OrderedDict[str, _PassRecord] = OrderedDict()

    def _digest(self, kind: str, token_id: str, value: str) -> str:
        msg = f"{kind}:{token_id}:{value}".encode("utf-8")
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def _prune_locked(self, now: float) -> None:
        expired_ch = [cid for cid, rec in self._challenges.items() if rec.expires_at <= now]
        for cid in expired_ch:
            self._challenges.pop(cid, None)
        while len(self._challenges) > MAX_STORED_CHALLENGES:
            self._challenges.popitem(last=False)

        expired_p = [pid for pid, rec in self._passes.items() if rec.expires_at <= now or rec.uses_remaining <= 0]
        for pid in expired_p:
            self._passes.pop(pid, None)
        while len(self._passes) > MAX_STORED_PASSES:
            self._passes.popitem(last=False)

    def clear(self) -> None:
        """Clear all stored challenges and passes (used by tests)."""
        with self._lock:
            self._challenges.clear()
            self._passes.clear()

    def create_challenge(self) -> dict[str, object]:
        """Generate a new PNG CAPTCHA challenge and store only its HMAC digest."""
        code = "".join(secrets.choice(CAPTCHA_ALPHABET) for _ in range(self.length))
        challenge_id = secrets.token_urlsafe(24)
        digest = self._digest("ch", challenge_id, code)
        png_bytes = render_captcha_png(code)
        now = time.monotonic()

        with self._lock:
            self._prune_locked(now)
            self._challenges[challenge_id] = _ChallengeRecord(
                digest=digest,
                expires_at=now + self.ttl_seconds,
                attempts_left=self.max_attempts,
            )
            self._challenges.move_to_end(challenge_id)

        return {
            "captcha_id": challenge_id,
            "image_base64": base64.b64encode(png_bytes).decode("ascii"),
            "content_type": "image/png",
            "expires_in_seconds": self.ttl_seconds,
            "length": self.length,
            "required": is_captcha_enabled(),
        }

    def verify_challenge(self, captcha_id: str | None, answer: str | None) -> tuple[bool, str]:
        """Atomically verify and consume a single-use CAPTCHA challenge."""
        cid = (captcha_id or "").strip()
        ans = "".join((answer or "").strip().upper().split())
        if not cid or not ans or len(cid) > 128 or len(ans) > 16:
            return (False, "Please complete the CAPTCHA verification.")

        now = time.monotonic()
        with self._lock:
            rec = self._challenges.get(cid)
            if rec is None:
                return (False, "CAPTCHA challenge not found or already used. Please refresh.")
            if rec.expires_at <= now:
                self._challenges.pop(cid, None)
                return (False, "CAPTCHA expired. Please solve the new challenge.")

            expected_digest = self._digest("ch", cid, ans)
            if hmac.compare_digest(expected_digest, rec.digest):
                self._challenges.pop(cid, None)
                return (True, "ok")

            rec.attempts_left -= 1
            if rec.attempts_left <= 0:
                self._challenges.pop(cid, None)
                return (False, "Too many incorrect CAPTCHA attempts. Please solve a new challenge.")
            return (
                False,
                f"Incorrect CAPTCHA code ({rec.attempts_left} attempt{'s' if rec.attempts_left != 1 else ''} remaining).",
            )

    def issue_pass(self) -> dict[str, object]:
        """Issue a short-lived, limited-use pass token after a challenge is solved."""
        raw_id = secrets.token_urlsafe(24)
        sig = self._digest("pass", raw_id, "verified")[:32]
        token = f"{raw_id}.{sig}"
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            self._passes[raw_id] = _PassRecord(
                digest=sig,
                expires_at=now + self.pass_ttl_seconds,
                uses_remaining=self.pass_uses,
            )
            self._passes.move_to_end(raw_id)
        return {
            "verified": True,
            "captcha_token": token,
            "expires_in_seconds": self.pass_ttl_seconds,
            "uses_remaining": self.pass_uses,
        }

    def consume_pass(self, token: str | None) -> tuple[bool, int]:
        """Verify and consume one use of a server-issued X-Captcha-Token."""
        raw = (token or "").strip()
        if not raw or "." not in raw or len(raw) > 128:
            return (False, 0)
        parts = raw.split(".", 1)
        if len(parts) != 2:
            return (False, 0)
        raw_id, sig = parts
        expected = self._digest("pass", raw_id, "verified")[:32]
        if not hmac.compare_digest(sig, expected):
            return (False, 0)

        now = time.monotonic()
        with self._lock:
            rec = self._passes.get(raw_id)
            if rec is None or rec.expires_at <= now or rec.uses_remaining <= 0:
                self._passes.pop(raw_id, None)
                return (False, 0)
            if not hmac.compare_digest(rec.digest, sig):
                return (False, 0)
            rec.uses_remaining -= 1
            remaining = rec.uses_remaining
            if remaining <= 0:
                self._passes.pop(raw_id, None)
            return (True, remaining)


_MANAGER_LOCK = threading.Lock()
_MANAGER_SINGLETON: CaptchaManager | None = None


def get_captcha_manager() -> CaptchaManager:
    """Return the shared CaptchaManager singleton."""
    global _MANAGER_SINGLETON
    if _MANAGER_SINGLETON is None:
        with _MANAGER_LOCK:
            if _MANAGER_SINGLETON is None:
                _MANAGER_SINGLETON = CaptchaManager()
    return _MANAGER_SINGLETON

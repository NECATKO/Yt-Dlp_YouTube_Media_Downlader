"""Pure-Python ISO/IEC 18004 QR Code generator (Byte mode, ECC Level L, Versions 1-6).

Zero external dependencies. Supports UTF-8 payloads up to 134 bytes (plenty for
local/Tailscale URLs with a 6-digit PIN) and renders crisp scalable SVG.
"""

from __future__ import annotations

from typing import Final

# GF(256) exponential and logarithm tables for primitive polynomial 0x11D.
_GF_EXP: list[int] = [0] * 512
_GF_LOG: list[int] = [0] * 256


def _init_gf() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf()

# Version 1..6, Error Correction Level L:
#   (version, max_payload_bytes, data_codewords_per_block, ec_codewords_per_block, num_blocks,
#    alignment_centers)
_VERSION_SPECS: Final[tuple[tuple[int, int, int, int, int, tuple[int, ...]], ...]] = (
    (1, 17, 19, 7, 1, ()),
    (2, 32, 34, 10, 1, (6, 18)),
    (3, 53, 55, 15, 1, (6, 22)),
    (4, 78, 80, 20, 1, (6, 26)),
    (5, 106, 108, 26, 1, (6, 30)),
    (6, 134, 68, 18, 2, (6, 34)),
)


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def rs_encode(data: list[int], ec_count: int) -> list[int]:
    """Compute ``ec_count`` Reed-Solomon error correction bytes for ``data``."""
    gen = _rs_generator(ec_count)
    rem = [0] * ec_count
    for byte in data:
        factor = byte ^ rem[0]
        rem = [*rem[1:], 0]
        if factor:
            for i in range(ec_count):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def format_info_bits(mask: int) -> int:
    """Return the 15-bit format information word for ECC Level L (01) and ``mask`` (0..7)."""
    # ECC Level L = 0b01
    data = (0b01 << 3) | (mask & 0b111)
    rem = data << 10
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= 0x537 << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def _encode_data_codewords(payload: bytes, total_data_bytes: int) -> list[int]:
    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Byte mode indicator (0100) + 8-bit character count (Versions 1-9)
    push(0b0100, 4)
    push(len(payload), 8)
    for b in payload:
        push(b, 8)

    capacity_bits = total_data_bytes * 8
    # Terminator (up to 4 zero bits)
    term = min(4, capacity_bits - len(bits))
    bits.extend([0] * term)
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    out: list[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        out.append(byte)

    pad_cycle = (0xEC, 0x11)
    idx = 0
    while len(out) < total_data_bytes:
        out.append(pad_cycle[idx & 1])
        idx += 1
    return out


def _mask_condition(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _build_base_matrix(
    version: int, align_centers: tuple[int, ...]
) -> tuple[list[list[int]], list[list[bool]]]:
    size = 17 + 4 * version
    grid = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def put(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            func[r][c] = True

    def finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    put(r, c, 0)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    put(r, c, 1)
                else:
                    put(r, c, 0)

    finder(0, 0)
    finder(0, size - 7)
    finder(size - 7, 0)

    # Alignment patterns (skip corners occupied by finders)
    for cr in align_centers:
        for cc in align_centers:
            if func[cr][cc]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if max(abs(dr), abs(dc)) in (0, 2) else 0
                    put(cr + dr, cc + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        if not func[6][i]:
            put(6, i, val)
        if not func[i][6]:
            put(i, 6, val)

    # Dark module
    put(4 * version + 9, 8, 1)

    # Reserve format info strips
    for i in range(9):
        if i != 6:
            func[8][i] = True
            func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
    for i in range(7):
        func[size - 1 - i][8] = True

    return grid, func


def _place_format(grid: list[list[int]], mask: int) -> None:
    size = len(grid)
    bits = format_info_bits(mask)

    # Bit 14 is MSB, placed first per ISO/IEC 18004 Table 25.
    def bit(pos: int) -> int:
        return (bits >> pos) & 1

    # Top-left horizontal & vertical
    coords_a = [
        (8, 0),
        (8, 1),
        (8, 2),
        (8, 3),
        (8, 4),
        (8, 5),
        (8, 7),
        (8, 8),
        (7, 8),
        (5, 8),
        (4, 8),
        (3, 8),
        (2, 8),
        (1, 8),
        (0, 8),
    ]
    # Bottom-left vertical & top-right horizontal
    coords_b = [
        (size - 1, 8),
        (size - 2, 8),
        (size - 3, 8),
        (size - 4, 8),
        (size - 5, 8),
        (size - 6, 8),
        (size - 7, 8),
        (8, size - 8),
        (8, size - 7),
        (8, size - 6),
        (8, size - 5),
        (8, size - 4),
        (8, size - 3),
        (8, size - 2),
        (8, size - 1),
    ]
    for i, (r, c) in enumerate(coords_a):
        grid[r][c] = bit(14 - i)
    for i, (r, c) in enumerate(coords_b):
        grid[r][c] = bit(14 - i)


def _place_codewords(grid: list[list[int]], func: list[list[bool]], codewords: list[int]) -> None:
    size = len(grid)
    bit_stream = [(cw >> shift) & 1 for cw in codewords for shift in range(7, -1, -1)]
    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for c in (col, col - 1):
                if not func[row][c]:
                    grid[row][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2


def _penalty(grid: list[list[int]]) -> int:
    size = len(grid)
    score = 0

    # Rule 1: runs of 5+ same-colored modules in rows and columns
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2

    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2

    # Rule 2: 2x2 blocks of same color
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3

    # Rule 4: dark/light balance
    dark = sum(cell for row in grid for cell in row)
    pct = (dark * 100) // (size * size)
    score += abs(pct - 50) // 5 * 10
    return score


def make_qr_matrix(text: str) -> list[list[bool]]:
    """Encode ``text`` as an ISO/IEC 18004 QR Code boolean matrix (True = dark module)."""
    payload = text.encode("utf-8")
    spec = next((s for s in _VERSION_SPECS if len(payload) <= s[1]), None)
    if spec is None:
        raise ValueError(f"QR payload too long ({len(payload)} bytes; max 134)")

    version, _cap, data_per_block, ec_per_block, num_blocks, align = spec
    raw_data = _encode_data_codewords(payload, data_per_block * num_blocks)

    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    for b in range(num_blocks):
        chunk = raw_data[b * data_per_block : (b + 1) * data_per_block]
        data_blocks.append(chunk)
        ec_blocks.append(rs_encode(chunk, ec_per_block))

    interleaved: list[int] = []
    for i in range(data_per_block):
        for blk in data_blocks:
            interleaved.append(blk[i])
    for i in range(ec_per_block):
        for blk in ec_blocks:
            interleaved.append(blk[i])

    base_grid, func = _build_base_matrix(version, align)
    _place_codewords(base_grid, func, interleaved)

    best_grid: list[list[int]] | None = None
    best_score = 10**9
    size = len(base_grid)
    for mask in range(8):
        cand = [row[:] for row in base_grid]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_condition(mask, r, c):
                    cand[r][c] ^= 1
        _place_format(cand, mask)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    assert best_grid is not None
    return [[bool(cell) for cell in row] for row in best_grid]


def make_qr_svg(text: str, *, border: int = 4) -> str:
    """Render ``text`` as a clean, scannable standalone SVG QR Code."""
    matrix = make_qr_matrix(text)
    size = len(matrix)
    total = size + border * 2
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">',
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>',
    ]
    path_cmds: list[str] = []
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                path_cmds.append(f"M{c + border},{r + border}h1v1h-1z")
    parts.append(f'<path fill="#0b0f17" d="{"".join(path_cmds)}"/>')
    parts.append("</svg>")
    return "".join(parts)


__all__ = ["format_info_bits", "make_qr_matrix", "make_qr_svg", "rs_encode"]

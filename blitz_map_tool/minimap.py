"""WoT Blitz minimap texture decoding and rendering (NumPy + Python stdlib only).

The game terrain colormap is preferred over a synthetic heightmap render. Supported
source files are *_colormap.dx11.dds[.dvpl] and plain DDS files in the map folder.
If no colormap is available, run.py can use the legacy PNG emitted by convert.py.
"""

import os
import struct
import zlib

import numpy as np

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DVPL_MAGIC = b"DVPL"
DDS_MAGIC = b"DDS "

_DIGITS = {
    "0": "111101101101111", "1": "010110010010111", "2": "111001111100111",
    "3": "111001111001111", "4": "101101111001001", "5": "111100111001111",
    "6": "111100111101111", "7": "111001001010010", "8": "111101111101111",
    "9": "111101111001111",
}


def _lz4_decompress_block(data, expected_size):
    """Decode a raw LZ4 block (the form stored inside DVPL type 1/2 files)."""
    src = memoryview(data)
    out = bytearray()
    pos = 0
    while pos < len(src):
        token = src[pos]
        pos += 1

        literal_len = token >> 4
        if literal_len == 15:
            while True:
                if pos >= len(src):
                    raise ValueError("Truncated LZ4 literal length")
                extra = src[pos]
                pos += 1
                literal_len += extra
                if extra != 255:
                    break

        if pos + literal_len > len(src):
            raise ValueError("Truncated LZ4 literal block")
        out.extend(src[pos:pos + literal_len])
        pos += literal_len

        # A final sequence may contain literals only and has no match offset.
        if pos >= len(src):
            break
        if pos + 2 > len(src):
            raise ValueError("Truncated LZ4 match offset")
        offset = src[pos] | (src[pos + 1] << 8)
        pos += 2
        if offset == 0 or offset > len(out):
            raise ValueError("Invalid LZ4 back-reference")

        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while True:
                if pos >= len(src):
                    raise ValueError("Truncated LZ4 match length")
                extra = src[pos]
                pos += 1
                match_len += extra
                if extra != 255:
                    break

        # Byte-wise copy intentionally supports overlapping LZ4 matches.
        for _ in range(match_len):
            out.append(out[-offset])
        if len(out) > expected_size:
            raise ValueError("LZ4 output exceeds declared DVPL size")

    if len(out) != expected_size:
        raise ValueError("DVPL decompressed size mismatch: expected %d, got %d" % (expected_size, len(out)))
    return bytes(out)


def decode_dvpl(data):
    """Return the unwrapped payload. Non-DVPL input is returned unchanged."""
    data = bytes(data)
    if len(data) < 20 or data[-4:] != DVPL_MAGIC:
        return data

    footer = data[-20:]
    original_size, compressed_size, checksum, kind = struct.unpack_from("<IIII", footer, 0)
    payload = data[:-20]
    if len(payload) != compressed_size:
        raise ValueError("DVPL size mismatch: expected %d, got %d" % (compressed_size, len(payload)))
    if (zlib.crc32(payload) & 0xFFFFFFFF) != checksum:
        raise ValueError("DVPL CRC32 mismatch")

    if kind == 0:
        if original_size != compressed_size:
            raise ValueError("DVPL uncompressed size mismatch")
        return payload
    if kind in (1, 2):
        return _lz4_decompress_block(payload, original_size)
    raise ValueError("Unsupported DVPL compression type: %d" % kind)


def _decode_rgb565(values):
    values = values.astype(np.uint32)
    r = ((values >> 11) & 31)
    g = ((values >> 5) & 63)
    b = values & 31
    return np.stack(((r * 255 + 15) // 31,
                     (g * 255 + 31) // 63,
                     (b * 255 + 15) // 31), axis=-1).astype(np.uint8)


def _decode_dxt5(data, width, height):
    blocks_x = (width + 3) // 4
    blocks_y = (height + 3) // 4
    needed = blocks_x * blocks_y * 16
    if len(data) < needed:
        raise ValueError("DDS DXT5 payload is truncated")
    blocks = np.frombuffer(data[:needed], dtype=np.uint8).reshape(blocks_y, blocks_x, 16)

    # Alpha block: two endpoints + sixteen 3-bit palette indices.
    a0 = blocks[..., 0].astype(np.uint16)
    a1 = blocks[..., 1].astype(np.uint16)
    alpha_bits = np.zeros((blocks_y, blocks_x), dtype=np.uint64)
    for i in range(6):
        alpha_bits |= blocks[..., 2 + i].astype(np.uint64) << (8 * i)
    shifts3 = (np.arange(16, dtype=np.uint64) * 3).reshape(1, 1, 16)
    alpha_indices = ((alpha_bits[..., None] >> shifts3) & 7).astype(np.intp)

    alpha_palette = np.empty((blocks_y, blocks_x, 8), dtype=np.uint8)
    alpha_palette[..., 0] = a0
    alpha_palette[..., 1] = a1
    high = a0 > a1
    for i in range(2, 8):
        # The two interpolation rules are selected per compressed block.
        interp_high = ((8 - i) * a0 + (i - 1) * a1 + 3) // 7
        if i <= 5:
            interp_low = ((6 - i) * a0 + (i - 1) * a1 + 2) // 5
        elif i == 6:
            interp_low = np.zeros_like(a0)
        else:
            interp_low = np.full_like(a0, 255)
        alpha_palette[..., i] = np.where(high, interp_high, interp_low).astype(np.uint8)
    alpha = np.take_along_axis(alpha_palette[..., None, :], alpha_indices[..., None], axis=-1)[..., 0]

    # DXT5 color block: two RGB565 endpoints + sixteen 2-bit indices.
    c0 = blocks[..., 8].astype(np.uint16) | (blocks[..., 9].astype(np.uint16) << 8)
    c1 = blocks[..., 10].astype(np.uint16) | (blocks[..., 11].astype(np.uint16) << 8)
    c0_rgb = _decode_rgb565(c0)
    c1_rgb = _decode_rgb565(c1)
    palette = np.empty((blocks_y, blocks_x, 4, 3), dtype=np.uint8)
    palette[..., 0, :] = c0_rgb
    palette[..., 1, :] = c1_rgb
    palette[..., 2, :] = ((2 * c0_rgb.astype(np.uint16) + c1_rgb.astype(np.uint16) + 1) // 3).astype(np.uint8)
    palette[..., 3, :] = ((c0_rgb.astype(np.uint16) + 2 * c1_rgb.astype(np.uint16) + 1) // 3).astype(np.uint8)

    color_bits = (blocks[..., 12].astype(np.uint32) |
                  (blocks[..., 13].astype(np.uint32) << 8) |
                  (blocks[..., 14].astype(np.uint32) << 16) |
                  (blocks[..., 15].astype(np.uint32) << 24))
    shifts2 = (np.arange(16, dtype=np.uint32) * 2).reshape(1, 1, 16)
    color_indices = ((color_bits[..., None] >> shifts2) & 3).astype(np.intp)
    rgb = np.take_along_axis(palette, color_indices[..., None], axis=2)

    rgba_blocks = np.concatenate((rgb, alpha[..., None]), axis=-1)
    rgba = rgba_blocks.reshape(blocks_y, blocks_x, 4, 4, 4).transpose(0, 2, 1, 3, 4)
    return rgba.reshape(blocks_y * 4, blocks_x * 4, 4)[:height, :width]


def _decode_dxt1(data, width, height):
    blocks_x = (width + 3) // 4
    blocks_y = (height + 3) // 4
    needed = blocks_x * blocks_y * 8
    if len(data) < needed:
        raise ValueError("DDS DXT1 payload is truncated")
    blocks = np.frombuffer(data[:needed], dtype=np.uint8).reshape(blocks_y, blocks_x, 8)
    c0 = blocks[..., 0].astype(np.uint16) | (blocks[..., 1].astype(np.uint16) << 8)
    c1 = blocks[..., 2].astype(np.uint16) | (blocks[..., 3].astype(np.uint16) << 8)
    c0_rgb = _decode_rgb565(c0)
    c1_rgb = _decode_rgb565(c1)
    palette = np.empty((blocks_y, blocks_x, 4, 4), dtype=np.uint8)
    palette[..., 0, :3] = c0_rgb
    palette[..., 1, :3] = c1_rgb
    opaque = c0 > c1
    c2 = ((2 * c0_rgb.astype(np.uint16) + c1_rgb.astype(np.uint16) + 1) // 3).astype(np.uint8)
    c3 = ((c0_rgb.astype(np.uint16) + 2 * c1_rgb.astype(np.uint16) + 1) // 3).astype(np.uint8)
    c2_low = ((c0_rgb.astype(np.uint16) + c1_rgb.astype(np.uint16)) // 2).astype(np.uint8)
    palette[..., 2, :3] = np.where(opaque[..., None], c2, c2_low)
    palette[..., 3, :3] = np.where(opaque[..., None], c3, 0)
    palette[..., 0:3, 3] = 255
    palette[..., 3, 3] = np.where(opaque, 255, 0).astype(np.uint8)

    bits = (blocks[..., 4].astype(np.uint32) |
            (blocks[..., 5].astype(np.uint32) << 8) |
            (blocks[..., 6].astype(np.uint32) << 16) |
            (blocks[..., 7].astype(np.uint32) << 24))
    shifts = (np.arange(16, dtype=np.uint32) * 2).reshape(1, 1, 16)
    indices = ((bits[..., None] >> shifts) & 3).astype(np.intp)
    pixels = np.take_along_axis(palette, indices[..., None], axis=2)
    rgba = pixels.reshape(blocks_y, blocks_x, 4, 4, 4).transpose(0, 2, 1, 3, 4)
    return rgba.reshape(blocks_y * 4, blocks_x * 4, 4)[:height, :width]


def decode_dds(data):
    """Decode the DXT5/DXT1 DDS textures used by Blitz map colormaps to RGB."""
    data = bytes(data)
    if len(data) < 128 or data[:4] != DDS_MAGIC:
        raise ValueError("Not a standard DDS file")
    header_size = struct.unpack_from("<I", data, 4)[0]
    if header_size != 124:
        raise ValueError("Unsupported DDS header size: %d" % header_size)
    height, width = struct.unpack_from("<II", data, 12)
    if width <= 0 or height <= 0:
        raise ValueError("Invalid DDS dimensions")
    fourcc = data[84:88]
    payload = data[128:]
    if fourcc == b"DXT5":
        rgba = _decode_dxt5(payload, width, height)
    elif fourcc == b"DXT1":
        rgba = _decode_dxt1(payload, width, height)
    else:
        raise ValueError("Unsupported DDS format %r (supported: DXT5, DXT1)" % fourcc)
    return np.ascontiguousarray(rgba[..., :3])


def load_colormap(path):
    with open(path, "rb") as f:
        raw = f.read()
    return decode_dds(decode_dvpl(raw))


def find_colormap(scene_folder, scene_stem):
    """Find the map's own landscape colormap, preferring exact scene-name matches."""
    exact_suffixes = ("_colormap.dx11.dds.dvpl", "_colormap.dx11.dds")
    fallback_suffixes = ("_colormap.dds.dvpl", "_colormap.dds")
    candidates = []
    scene_stem_l = scene_stem.lower()
    for root, dirs, files in os.walk(scene_folder):
        dirs[:] = [d for d in dirs if d.lower() not in ("__pycache__", ".git")]
        for filename in files:
            low = filename.lower()
            suffix = next((s for s in exact_suffixes if low.endswith(s)), None)
            priority = 100 if suffix else 0
            if not suffix:
                suffix = next((s for s in fallback_suffixes if low.endswith(s)), None)
                priority = 40 if suffix else 0
            if not suffix:
                continue
            score = priority
            if scene_stem_l and scene_stem_l in low:
                score += 30
            if os.path.basename(root).lower() == "landscape":
                score += 10
            path = os.path.join(root, filename)
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            candidates.append((score, size, path))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    best_score = candidates[0][0]
    best = [c for c in candidates if c[0] == best_score]
    if len(best) > 1:
        # A folder with multiple unrelated maps is unusual; only accept an unambiguous exact match.
        named = [c for c in best if scene_stem_l in os.path.basename(c[2]).lower()]
        if len(named) == 1:
            return named[0][2]
    return candidates[0][2]


def read_rgb_png(path):
    """Read the simple filter-0 RGB PNG format written by dava_map_tool.convert.write_png."""
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("Not a PNG file: %s" % path)
    pos = 8
    width = height = bit_depth = color_type = None
    idat = []
    while pos + 8 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        start = pos + 8
        end = start + length
        if end + 4 > len(data):
            raise ValueError("Truncated PNG chunk")
        chunk = data[start:end]
        if kind == b"IHDR":
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunk)
            if bit_depth != 8 or color_type != 2 or compression or filtering or interlace:
                raise ValueError("Only non-interlaced 8-bit RGB PNG is supported")
        elif kind == b"IDAT":
            idat.append(chunk)
        elif kind == b"IEND":
            break
        pos = end + 4

    if width is None or height is None:
        raise ValueError("PNG has no IHDR chunk")
    raw = zlib.decompress(b"".join(idat))
    stride = width * 3
    if len(raw) != height * (stride + 1):
        raise ValueError("Unexpected PNG decoded size")
    rows = np.frombuffer(raw, dtype=np.uint8).reshape(height, stride + 1)
    if np.any(rows[:, 0] != 0):
        raise ValueError("PNG fallback contains filters other than filter 0")
    return rows[:, 1:].reshape(height, width, 3).copy()


def write_png(path, rgb):
    """Write RGB uint8 (H,W,3) PNG without Pillow or other image dependencies."""
    rgb = np.asarray(rgb, dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("PNG image must have shape (height, width, 3)")
    height, width, _ = rgb.shape
    raw = np.empty((height, width * 3 + 1), dtype=np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgb.reshape(height, width * 3)

    def chunk(kind, payload):
        body = kind + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(PNG_SIGNATURE)
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw.tobytes(), 6)))
        f.write(chunk(b"IEND", b""))


def _resize_rgb(image, width, height):
    if image.shape[1] == width and image.shape[0] == height:
        return image.copy()
    src_h, src_w = image.shape[:2]
    xs = np.linspace(0, max(0, src_w - 1), width, dtype=np.float64)
    ys = np.linspace(0, max(0, src_h - 1), height, dtype=np.float64)
    x0 = np.floor(xs).astype(np.intp)
    y0 = np.floor(ys).astype(np.intp)
    x1 = np.minimum(x0 + 1, src_w - 1)
    y1 = np.minimum(y0 + 1, src_h - 1)
    tx = xs - x0
    ty = ys - y0
    top = image[y0[:, None], x0[None, :]].astype(np.float32) * (1 - tx[None, :, None])
    top += image[y0[:, None], x1[None, :]].astype(np.float32) * tx[None, :, None]
    bottom = image[y1[:, None], x0[None, :]].astype(np.float32) * (1 - tx[None, :, None])
    bottom += image[y1[:, None], x1[None, :]].astype(np.float32) * tx[None, :, None]
    out = top * (1 - ty[:, None, None]) + bottom * ty[:, None, None]
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def _crop_world(image, landscape_bbox, crop_bounds):
    """Crop a north-up image (top = +Y) using world-space XY bounds."""
    bx0, by0, bx1, by1 = map(float, landscape_bbox)
    x0, y0, x1, y1 = map(float, crop_bounds)
    src_h, src_w = image.shape[:2]
    if bx1 <= bx0 or by1 <= by0:
        raise ValueError("Invalid landscape bounds")
    x0 = max(x0, bx0)
    x1 = min(x1, bx1)
    y0 = max(y0, by0)
    y1 = min(y1, by1)
    if x1 <= x0 or y1 <= y0:
        raise ValueError("Playzone does not intersect the landscape bounds")

    left = int(np.floor((x0 - bx0) / (bx1 - bx0) * src_w))
    right = int(np.ceil((x1 - bx0) / (bx1 - bx0) * src_w))
    top = int(np.floor((by1 - y1) / (by1 - by0) * src_h))
    bottom = int(np.ceil((by1 - y0) / (by1 - by0) * src_h))
    left = int(np.clip(left, 0, src_w - 1))
    right = int(np.clip(right, left + 1, src_w))
    top = int(np.clip(top, 0, src_h - 1))
    bottom = int(np.clip(bottom, top + 1, src_h))
    return image[top:bottom, left:right].copy(), (x0, y0, x1, y1)


def _blend_diamond(image, cx, cy, radius, color, outline=(35, 38, 40)):
    h, w = image.shape[:2]
    cx = int(round(cx))
    cy = int(round(cy))
    radius = max(3, int(radius))
    y0, y1 = max(0, cy - radius - 1), min(h, cy + radius + 2)
    x0, x1 = max(0, cx - radius - 1), min(w, cx + radius + 2)
    if y1 <= y0 or x1 <= x0:
        return
    yy, xx = np.mgrid[y0 - cy:y1 - cy, x0 - cx:x1 - cx]
    distance = np.abs(xx) + np.abs(yy)
    patch = image[y0:y1, x0:x1]
    patch[distance <= radius + 1] = outline
    patch[distance <= radius - 1] = color
    if radius >= 5:
        patch[(np.abs(xx) <= 1) & (np.abs(yy) <= 1)] = (235, 237, 239)


def _draw_text(image, cx, cy, text, scale=1, color=(255, 255, 255)):
    text = str(text)
    scale = max(1, int(scale))
    width = len(text) * 4 * scale - scale
    x_start = int(round(cx - width / 2))
    y_start = int(round(cy - 2.5 * scale))
    h, w = image.shape[:2]
    for pos, char in enumerate(text):
        bits = _DIGITS.get(char)
        if bits is None:
            continue
        for y in range(5):
            for x in range(3):
                if bits[y * 3 + x] != "1":
                    continue
                xa = x_start + (pos * 4 + x) * scale
                ya = y_start + y * scale
                x0, x1 = max(0, xa), min(w, xa + scale)
                y0, y1 = max(0, ya), min(h, ya + scale)
                if x1 > x0 and y1 > y0:
                    image[y0:y1, x0:x1] = color


def _draw_control(image, cx, cy, radius, label):
    h, w = image.shape[:2]
    cx, cy = int(round(cx)), int(round(cy))
    r = max(5, int(radius))
    y0, y1 = max(0, cy - r - 1), min(h, cy + r + 2)
    x0, x1 = max(0, cx - r - 1), min(w, cx + r + 2)
    if y1 <= y0 or x1 <= x0:
        return
    yy, xx = np.mgrid[y0 - cy:y1 - cy, x0 - cx:x1 - cx]
    d2 = xx * xx + yy * yy
    patch = image[y0:y1, x0:x1]
    patch[d2 <= (r + 1) ** 2] = (25, 28, 31)
    patch[(d2 <= r * r) & (d2 >= (r - 2) ** 2)] = (245, 245, 240)
    patch[d2 < (r - 2) ** 2] = (45, 50, 54)
    _draw_text(image, cx, cy, label, max(1, r // 5), (255, 255, 255))


def render_minimap(base_rgb, landscape_bbox, playzone_bbox, points, pixels_per_meter=1.0, margin=0.015):
    """Crop a real map texture to the playzone and overlay grey spawn markers.

    landscape_bbox/playzone_bbox are [minX, minY, maxX, maxY] in world metres.
    points is the selected mode's point list from *_dimensions.json.
    """
    if base_rgb is None:
        raise ValueError("A source map image is required")
    bx0, by0, bx1, by1 = map(float, landscape_bbox)
    if playzone_bbox:
        zx0, zy0, zx1, zy1 = map(float, playzone_bbox)
    else:
        zx0, zy0, zx1, zy1 = bx0, by0, bx1, by1
    pad_x = max(0.0, zx1 - zx0) * float(margin)
    pad_y = max(0.0, zy1 - zy0) * float(margin)
    area = (max(bx0, zx0 - pad_x), max(by0, zy0 - pad_y),
            min(bx1, zx1 + pad_x), min(by1, zy1 + pad_y))

    cropped, area = _crop_world(np.asarray(base_rgb, dtype=np.uint8), landscape_bbox, area)
    ppm = max(0.1, float(pixels_per_meter))
    out_w = max(32, int(round((area[2] - area[0]) * ppm)))
    out_h = max(32, int(round((area[3] - area[1]) * ppm)))
    # Avoid accidental multi-gigabyte outputs if a malformed map supplies huge bounds.
    max_side = 4096
    factor = min(1.0, max_side / float(max(out_w, out_h)))
    out_w = max(32, int(round(out_w * factor)))
    out_h = max(32, int(round(out_h * factor)))
    image = _resize_rgb(cropped, out_w, out_h)

    px_per_m_x = out_w / (area[2] - area[0])
    px_per_m_y = out_h / (area[3] - area[1])
    spawn_radius = max(4, min(14, int(round(min(out_w, out_h) * 0.0045))))
    control_radius = max(7, min(22, int(round(min(out_w, out_h) * 0.009))))

    for point in points:
        kind = point.get("kind")
        position = point.get("position") or point.get("pos")
        if not position or len(position) < 2:
            continue
        x, y = float(position[0]), float(position[1])
        if x < area[0] or x > area[2] or y < area[1] or y > area[3]:
            continue
        cx = (x - area[0]) * px_per_m_x
        cy = (area[3] - y) * px_per_m_y
        if kind == "spawn":
            # All respawn locations are deliberately neutral grey, independent of team.
            _blend_diamond(image, cx, cy, spawn_radius, (174, 180, 185))
        elif kind == "control":
            digits = "".join(ch for ch in str(point.get("name", "")) if ch.isdigit())
            label = digits[-1:] if digits else "1"
            _draw_control(image, cx, cy, control_radius, label)

    return image, {"size_px": [int(out_w), int(out_h)], "pixels_per_meter": round(min(px_per_m_x, px_per_m_y), 4),
                   "world_bounds": [round(v, 3) for v in area]}

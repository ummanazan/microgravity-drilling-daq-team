"""Draw the Orbital DAQ app icon from code and save it as tools/app/orbital_daq.ico.

The picture is original and drawn here, pixel by pixel, with the standard library only: a dark round
"space" disc with a faint nebula glow and a few stars, a glowing planet, a tilted orbit ring that
passes behind and in front of the planet, and a small amber satellite on the ring.

How it works:
  - color_at(x, y) answers "what colour is the icon at this point?" for x and y from -1 to 1
    (the centre of the icon is 0, 0). Shapes are painted back to front, each one over the last.
  - Every pixel averages several sample points inside it (anti-aliasing), so edges are smooth.
  - Each size is stored as a PNG image (written with zlib) and the PNGs are packed into one .ico
    file, which Windows supports since Vista. PyInstaller puts it into OrbitalDAQ.exe.

Run:  .venv\\Scripts\\python.exe tools\\app\\make_icon.py   (takes about half a minute)
"""
import math
import struct
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ICON_PATH = HERE / 'orbital_daq.ico'
SIZES = (16, 24, 32, 48, 64, 128, 256)

# Colours as (red, green, blue) from 0 to 1.
SPACE_CENTRE = (0.11, 0.17, 0.36)
SPACE_EDGE = (0.03, 0.05, 0.12)
NEBULA = (0.45, 0.30, 0.75)
TEAL = (0.35, 0.85, 0.73)          # the app's accent colour (#59d9bb)
PLANET_LIGHT = (0.80, 1.00, 0.95)
PLANET_DARK = (0.06, 0.33, 0.36)
AMBER = (0.96, 0.81, 0.54)
STARS = [(-0.55, -0.50, 0.035), (0.48, -0.62, 0.028), (0.62, 0.42, 0.030), (-0.30, 0.66, 0.025),
         (-0.72, 0.15, 0.022), (0.15, -0.80, 0.020), (0.78, -0.12, 0.020)]

ORBIT_TILT = math.radians(-24)     # the ring leans up to the right
ORBIT_A, ORBIT_B = 0.80, 0.21      # half-width and half-height of the ring (B < planet radius, so it crosses it)
RING_HALF_WIDTH = 0.045
PLANET_R = 0.27
SATELLITE_ANGLE = math.radians(35) # where the satellite sits on the ring (front half)
SATELLITE_R = 0.075


def over(base, color, alpha):
    """Paint `color` with opacity `alpha` over `base` (both plain RGB)."""
    return tuple(b * (1 - alpha) + c * alpha for b, c in zip(base, color))


def clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def to_orbit_frame(x, y):
    """Rotate a point into the ring's own frame, where the ring is a level ellipse."""
    c, s = math.cos(-ORBIT_TILT), math.sin(-ORBIT_TILT)
    return x * c - y * s, x * s + y * c


def ring_alpha(x, y):
    """Opacity of the orbit ring at a point, and whether that point is on the far (back) half."""
    u, v = to_orbit_frame(x, y)
    q = math.sqrt((u / ORBIT_A) ** 2 + (v / ORBIT_B) ** 2)
    if q == 0:
        return 0.0, True
    grad = math.hypot(u / ORBIT_A ** 2, v / ORBIT_B ** 2) / q
    distance = abs(q - 1) / grad                  # approximate distance to the ellipse line
    alpha = clamp(1 - distance / RING_HALF_WIDTH)
    return alpha * alpha * (3 - 2 * alpha), v < 0   # smooth edge; v < 0 is the half behind the planet


def color_at(x, y):
    """RGBA colour of the icon at (x, y), with x, y from -1 to 1 and y pointing down."""
    r = math.hypot(x, y)
    if r > 0.97:
        return (0.0, 0.0, 0.0, 0.0)               # transparent outside the round disc
    # 1. Space: a radial gradient, brighter in the middle.
    color = over(SPACE_EDGE, SPACE_CENTRE, clamp(1 - r / 0.97) ** 1.4)
    # 2. A faint purple nebula stretched along the ring.
    u, v = to_orbit_frame(x, y)
    color = over(color, NEBULA, 0.35 * math.exp(-((u / 0.85) ** 2 + (v / 0.42) ** 2) * 2.2))
    # 3. Stars: small soft white dots.
    for sx, sy, size in STARS:
        color = over(color, (1, 1, 1), clamp(1 - math.hypot(x - sx, y - sy) / size) ** 1.5)
    # 4. Back half of the ring (behind the planet).
    ring, behind = ring_alpha(x, y)
    if behind:
        color = over(color, TEAL, 0.75 * ring)
    # 5. Planet glow, then the planet, lit from the upper left.
    color = over(color, TEAL, 0.45 * math.exp(-((r / (PLANET_R * 1.7)) ** 2) * 3))
    if r <= PLANET_R:
        light = clamp(1 - math.hypot(x + 0.09, y + 0.09) / (PLANET_R * 1.55))
        color = over(PLANET_DARK, PLANET_LIGHT, light ** 1.2)
    # 6. Front half of the ring (over the planet).
    if not behind:
        color = over(color, TEAL, ring)
    # 7. The satellite on the front of the ring.
    c, s = math.cos(ORBIT_TILT), math.sin(ORBIT_TILT)
    su, sv = ORBIT_A * math.cos(SATELLITE_ANGLE), ORBIT_B * math.sin(SATELLITE_ANGLE)
    sx, sy = su * c - sv * s, su * s + sv * c
    if math.hypot(x - sx, y - sy) <= SATELLITE_R:
        color = AMBER
    return (*color, 1.0)


def render(size):
    """Return the icon as rows of RGBA bytes, averaging n x n sample points per pixel."""
    n = 3 if size >= 128 else 4
    rows = []
    for py in range(size):
        row = bytearray()
        for px in range(size):
            total = [0.0, 0.0, 0.0, 0.0]
            for j in range(n):
                for i in range(n):
                    x = ((px + (i + 0.5) / n) / size) * 2 - 1
                    y = ((py + (j + 0.5) / n) / size) * 2 - 1
                    red, green, blue, alpha = color_at(x, y)
                    total[0] += red * alpha
                    total[1] += green * alpha
                    total[2] += blue * alpha
                    total[3] += alpha
            alpha = total[3] / (n * n)
            if alpha > 0:
                rgb = [round(clamp(t / total[3]) * 255) for t in total[:3]]
            else:
                rgb = [0, 0, 0]
            row += bytes(rgb + [round(alpha * 255)])
        rows.append(bytes(row))
    return rows


def png_bytes(size, rows):
    """Encode RGBA rows as a PNG file (signature, IHDR, IDAT, IEND chunks)."""
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)
    header = struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)   # 8 bits per channel, colour type 6 = RGBA
    raw = b''.join(b'\x00' + row for row in rows)                  # filter type 0 (none) for every row
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


def ico_bytes(images):
    """Pack {size: png_bytes} into one .ico file: a 6-byte header, a 16-byte entry per image, the PNGs."""
    sizes = sorted(images)
    out = struct.pack('<HHH', 0, 1, len(sizes))                    # reserved, type 1 = icon, image count
    offset = 6 + 16 * len(sizes)
    for size in sizes:
        data = images[size]
        side = 0 if size >= 256 else size                           # 0 means 256 in the .ico format
        out += struct.pack('<BBBBHHII', side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b''.join(images[size] for size in sizes)


def main():
    images = {size: png_bytes(size, render(size)) for size in SIZES}
    ICON_PATH.write_bytes(ico_bytes(images))
    print(f'Wrote {ICON_PATH} ({ICON_PATH.stat().st_size} bytes, sizes {", ".join(map(str, SIZES))})')


if __name__ == '__main__':
    main()

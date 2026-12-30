#!/usr/bin/env python3
"""Doom-style ASCII fire, half-block renderer (2x vertical pixels per cell).

Stdlib only. kitty/truecolor recommended.
q / Esc - quit, c - toggle chars/blocks, +/- - fps, Left/Right - wind lean.
"""
import argparse
import contextlib
import fcntl
import os
import random
import select
import shutil
import struct
import sys
import termios
import time
import tty

MAX = 24  # max intensity at the fuel line

# RGB gradient: dark ember -> red -> orange -> gold (no white-hot tip)
STOPS = [(0, 0, 0), (70, 0, 0), (140, 8, 0), (205, 40, 0),
         (255, 80, 0), (255, 140, 0), (255, 190, 30)]

RAMP = " .:-=+~*#%@"


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _build_lut():
    lut = []
    n = len(STOPS) - 1
    for v in range(MAX + 1):
        t = v / MAX * n
        i = min(int(t), n - 1)
        lut.append(_lerp(STOPS[i], STOPS[i + 1], t - i))
    return lut


LUT = _build_lut()

# terminal background, refined at startup via an OSC 11 query (kitty answers it)
BG = (0, 0, 0)


class Fire:
    def __init__(self, w, h, wind=0.0):
        self.w, self.h, self.wind = w, h, wind
        self.g = [[0] * w for _ in range(h)]
        # per-column fuel 0..1: slowly evolving, spiky -> separate tongues
        self.fuel = [random.random() * 0.3 for _ in range(w)]

    def evolve_fuel(self):
        f, w = self.fuel, self.w
        new = [0.0] * w
        for x in range(w):
            # slow fade + mild diffusion: tongues persist, then die and get replaced
            new[x] = f[x] * 0.93 + 0.035 * (f[max(x - 1, 0)] + f[min(x + 1, w - 1)])
        # light a few narrow torches each tick (sparse -> distinct tongues)
        for _ in range(max(2, w // 60)):
            cx = random.randrange(w)
            amp = 0.85 + 0.15 * random.random()
            r = random.randint(1, 3)  # tongue width in cells
            for x in range(max(0, cx - r), min(w, cx + r + 1)):
                v = amp * (1.0 - abs(x - cx) / (r + 1.0))
                if v > new[x]:
                    new[x] = v
        self.fuel = new
        return new

    def disp(self, y):
        """Sideways displacement (cells) of a flame particle at row y under wind."""
        v = self.wind * (self.h - 1 - y) * 0.18
        v = max(-10.0, min(10.0, v))
        return int(v + 0.5) if v >= 0 else -int(-v + 0.5)

    def tick(self):
        g, w, h = self.g, self.w, self.h
        # fuel line: bottom row fed by the per-column fuel map
        fuel = self.evolve_fuel()
        bot = g[h - 1]
        for x in range(w):
            v = int(MAX * (0.2 + 0.8 * fuel[x]))
            bot[x] = v if random.random() > 0.1 else v // 2
        # every cell pulls heat from the row below (previous frame), decays, drifts sideways
        for y in range(h - 1):
            nxt = g[y + 1]
            row = g[y]
            # Deterministic lean: D(y) is the absolute sideways displacement of row y,
            # so a tongue at base column x0 appears at x0 - D(y): wind>0 leans left.
            # Per-row delta is D(y)-D(y+1) (0 or ±1), which carries the fraction without state.
            delta = self.disp(y) - self.disp(y + 1)
            for x in range(w):
                src = x + delta
                if src < 0:
                    src = 0
                elif src >= w:
                    src = w - 1
                r = random.random()
                # low sideways drift (20% total) so tongues stay narrow and climb higher
                if r < 0.1:
                    src = src - 1 if src > 0 else src
                elif r < 0.2:
                    src = src + 1 if src < w - 1 else src
                # mean decay ~0.47 per half-cell row: flames reach roughly half the screen
                d = random.random()
                v = nxt[src] - (0 if d < 0.6 else 1 if d < 0.93 else 2)
                row[x] = v if v > 0 else 0


def winsize(fd):
    try:
        d = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
        rows, cols = struct.unpack("HH", d[:4])
        if rows and cols:
            return cols, rows
    except OSError:
        pass
    s = shutil.get_terminal_size((80, 24))
    return s.columns, s.lines


def sgr(col):
    return f"\x1b[38;2;{col[0]};{col[1]};{col[2]}m"


def sgr_bg(col):
    return f"\x1b[48;2;{col[0]};{col[1]};{col[2]}m"


def color_of(v):
    # intensity 0 fades into the terminal background instead of a black box
    return BG if v == 0 else LUT[v]


def query_bg(timeout=0.5):
    """Ask the terminal for its background color (OSC 11); fall back to black."""
    import re
    fd = sys.stdin.fileno()
    buf = b""
    try:
        sys.stdout.write("\x1b]11;?\x1b\\")
        sys.stdout.flush()
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([sys.stdin], [], [], max(0.0, end - time.time()))
            if not r:
                break
            buf += os.read(fd, 64)
            if b"\x1b\\" in buf or b"\x07" in buf:
                break
    except OSError:
        return None
    m = re.search(rb"rgb:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})", buf)
    if not m:
        return None
    comp = []
    for g in m.groups():
        n = len(g)
        comp.append(int(round(int(g, 16) / (16 ** n - 1) * 255)))
    return tuple(comp)


def render_half(fire, half):
    """Two simulation rows per terminal row using '▀' fg=top/bg=bottom."""
    g, w = fire.g, fire.w
    out = ["\x1b[H"]
    last_fg = last_bg = None
    for y in range(0, len(g) - 1, 2):
        top_row, bot_row = g[y], g[y + 1]
        parts = []
        for x in range(w - 1):  # last column left unwritten to avoid autowrap scroll
            fg = color_of(top_row[x])
            bg = color_of(bot_row[x])
            if fg != last_fg:
                parts.append(sgr(fg))
                last_fg = fg
            if bg != last_bg:
                parts.append(sgr_bg(bg))
                last_bg = bg
            parts.append("▀")
        parts.append("\x1b[0m\x1b[K\r\n")
        last_fg = last_bg = None
        out.append("".join(parts))
    return "".join(out)


def render_chars(fire, half):
    g, w = fire.g[::2], fire.w  # every other sim row: one glyph per terminal cell
    out = ["\x1b[H"]
    for row in g:
        last_fg = None
        parts = []
        for x in range(w - 1):
            v = row[x]
            col = color_of(v)
            if col != last_fg:
                parts.append(sgr(col))
                last_fg = col
            idx = min(int(v * len(RAMP) / (MAX + 1)), len(RAMP) - 1)
            parts.append(RAMP[idx])
        parts.append("\x1b[0m\x1b[K\r\n")
        out.append("".join(parts))
    return "".join(out)


def pick_render(chars, half):
    if chars:
        return render_chars
    return render_half if half else render_coarse


def run(fps, chars, wind, half):
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    render = pick_render(chars, half)
    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        bg = query_bg()
        if bg:
            global BG  # noqa: PLW0603
            BG = bg
        cols, rows = winsize(fd)
        sim_rows = rows * 2  # simulation always runs at double vertical resolution,
        fire = Fire(cols - 1, sim_rows, wind)  # so flame height is the same in all render modes
        last = time.time()
        acc = 0.0
        while True:
            now = time.time()
            timeout = max(0.0, 1.0 / fps - (now - last))
            if select.select([fd], [], [], timeout)[0]:
                key = os.read(fd, 1).decode("utf-8", "ignore")
                if key == "\x1b":
                    # bare Esc quits; ESC [ <letter> is an arrow sequence
                    seq = ""
                    if select.select([fd], [], [], 0.05)[0]:
                        seq = os.read(fd, 1).decode("utf-8", "ignore")
                    if seq != "[":
                        return  # bare Esc (or stray escape): quit
                    rest = os.read(fd, 1).decode("utf-8", "ignore") if select.select([fd], [], [], 0.05)[0] else ""
                    if rest == "D":  # left arrow: lean flames to the left
                        wind = min(1.0, round(wind + 0.1, 2))
                        fire.wind = wind
                    elif rest == "C":  # right arrow: lean to the right
                        wind = max(-1.0, round(wind - 0.1, 2))
                        fire.wind = wind
                elif key in ("q", "Q"):
                    return
                elif key == "c":
                    chars = not chars
                    render = pick_render(chars, half)
                    fire.__init__(cols - 1, sim_rows, wind)
                elif key in "+=":
                    fps = min(fps + 5, 120)
                elif key in "-_":
                    fps = max(fps - 5, 5)
            now = time.time()
            acc += now - last
            last = now
            if acc < 1.0 / fps:
                continue
            acc = 0.0
            ncols, nrows = winsize(fd)
            if (ncols, nrows) != (cols, rows):
                cols, rows = ncols, nrows
                sim_rows = rows * 2
                sys.stdout.write("\x1b[2J")
                fire = Fire(cols - 1, sim_rows, wind)
            fire.tick()
            sys.stdout.write(render(fire, half))
            sys.stdout.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\x1b[?25h\x1b[0m\x1b[?1049l")
        sys.stdout.flush()


def render_coarse(fire, half):
    """Solid color blocks, one pixel per terminal cell; sampled from the 2x sim grid."""
    g, w = fire.g[::2], fire.w
    out = ["\x1b[H"]
    for row in g:
        last_fg = last_bg = None
        parts = []
        for x in range(w - 1):
            col = color_of(row[x])
            if col != last_fg:
                parts.append(sgr(col))
                last_fg = col
            if col != last_bg:
                parts.append(sgr_bg(col))
                last_bg = col
            parts.append(" ")
        parts.append("\x1b[0m\x1b[K\r\n")
        out.append("".join(parts))
    return "".join(out)


def main():
    ap = argparse.ArgumentParser(description="ASCII fire for your terminal")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--chars", action="store_true", help="draw with symbols instead of color blocks")
    ap.add_argument("--wind", type=float, default=0.0, help="-1..1, lean of the flames (positive leans left)")
    ap.add_argument("--coarse", action="store_true", help="one pixel per terminal cell (no half-blocks)")
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()

    if a.selftest:
        f = Fire(80, 48, a.wind)
        for _ in range(120):
            f.tick()
        hot = sum(1 for row in f.g for v in row if v > 0)
        assert hot > 500, "fire died out"
        # smoke-render both modes into a string (no tty needed)
        s1 = render_half(f, True)
        s2 = render_chars(f, False)
        assert "▀" in s1 and "\x1b[38;2;" in s1 and len(s2) > 100
        print("selftest OK, lit cells:", hot)
        return

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        ap.error("needs a terminal (tty)")
    # Ctrl+C (SIGINT) must exit quietly: run()'s finally restores the terminal
    with contextlib.suppress(KeyboardInterrupt):
        run(a.fps, a.chars, a.wind, not a.coarse)


if __name__ == "__main__":
    main()

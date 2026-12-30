# ASCII fire for the terminal

![demo](demo.gif)

Doom-style fire rendered with half-block pixels and truecolor. Pure python3 stdlib
(curses-free): no dependencies, nothing to install.

## Install & run

```sh
git clone https://github.com/psqlmaster/fire.git
cd fire
python3 fire.py
```

## Options

| Flag | What it does |
|---|---|
| `--fps 45` | frame rate (default 30, kitty handles 60+ fine) |
| `--chars` | draw with symbols ` .:-=+~*#%@` instead of color blocks |
| `--coarse` | one pixel per terminal cell (no half-blocks), bigger and chunkier |
| `--wind 0.6` | flame lean, from -1 to 1 (positive leans left) |

Pixels are half a cell tall by default (half-block `U+2580`, truecolor).
To make them even smaller, shrink the kitty font: `kitty -o font_size=8 python3 fire.py`.

Examples:

```sh
python3 fire.py --chars                 # "true" ASCII look
python3 fire.py --fps 60 --wind -0.5    # fast flames leaning right
```

## Controls

- `q`, `Esc` or `Ctrl+C` - quit (terminal state is always restored)
- `c` - toggle symbols/blocks on the fly
- `+` / `-` - fps
- `Left` / `Right` - wind lean, live (left arrow leans flames left, right arrow right)

## How it works

At the base there is a per-column fuel map: each tick lights narrow "torches"
(1..4 columns wide) that fade slowly and diffuse - this produces separate tongues.
Every cell pulls heat from the row below, loses ~1.5 units on average and rarely
drifts sideways, so the flames stay in the bottom quarter of the window. Intensity 0..24 maps to a truecolor
gradient: dark red -> scarlet -> orange -> gold. The background of empty cells is
queried from the terminal (OSC 11), so the fire fades into your theme instead of a
black rectangle.

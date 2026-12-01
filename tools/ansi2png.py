#!/usr/bin/env python3
"""Render tmux capture-pane -e ANSI output into a PNG screenshot using Pillow."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

REGULAR_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
BOLD_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
DEFAULT_FONT_SIZE = 15
LINE_HEIGHT_PADDING = 5
IMAGE_PADDING = 10
BACKGROUND_RGB = (30, 30, 30)
FOREGROUND_RGB = (212, 212, 212)

ANSI_16_PALETTE: list[tuple[int, int, int]] = [
    (0, 0, 0),
    (205, 49, 49),
    (13, 188, 121),
    (229, 229, 16),
    (36, 114, 200),
    (188, 63, 188),
    (17, 168, 205),
    (229, 229, 229),
    (102, 102, 102),
    (241, 76, 76),
    (35, 209, 139),
    (245, 245, 67),
    (59, 142, 234),
    (214, 112, 214),
    (41, 184, 219),
    (255, 255, 255),
]

SGR_PATTERN = re.compile(r"(\x1b\[[0-9;]*m)")
SGR_PARAMS_PATTERN = re.compile(r"\x1b\[([0-9;]*)m")


def color_from_256_index(index: int) -> tuple[int, int, int]:
    if index < 16:
        return ANSI_16_PALETTE[index]
    if index >= 232:
        shade = 8 + (index - 232) * 10
        return (shade, shade, shade)
    cube_index = index - 16
    channel = lambda step: 0 if step == 0 else 55 + 40 * step
    return (channel(cube_index // 36), channel(cube_index // 6 % 6), channel(cube_index % 6))


def render_ansi_to_png(ansi_text: str, output_path: str, font_size: int = DEFAULT_FONT_SIZE) -> None:
    regular_font = ImageFont.truetype(REGULAR_FONT_PATH, font_size)
    bold_font = ImageFont.truetype(BOLD_FONT_PATH, font_size)
    cell_width = int(regular_font.getlength("M"))
    cell_height = font_size + LINE_HEIGHT_PADDING

    lines = ansi_text.rstrip("\n").split("\n")
    max_columns = max(len(SGR_PATTERN.sub("", line)) for line in lines)
    canvas = Image.new(
        "RGB",
        (max_columns * cell_width + IMAGE_PADDING * 2, len(lines) * cell_height + IMAGE_PADDING * 2),
        BACKGROUND_RGB,
    )
    draw = ImageDraw.Draw(canvas)

    for row_index, line in enumerate(lines):
        fg_color: tuple[int, int, int] = FOREGROUND_RGB
        bg_color: tuple[int, int, int] | None = None
        is_bold = False
        is_reversed = False
        col_index = 0

        for token in SGR_PATTERN.split(line):
            match = SGR_PARAMS_PATTERN.fullmatch(token)
            if match is not None:
                params = [int(value or 0) for value in match.group(1).split(";")]
                param_idx = 0
                while param_idx < len(params):
                    code = params[param_idx]
                    if code == 0:
                        fg_color, bg_color, is_bold, is_reversed = FOREGROUND_RGB, None, False, False
                    elif code == 1:
                        is_bold = True
                    elif code == 7:
                        is_reversed = True
                    elif 30 <= code <= 37:
                        fg_color = ANSI_16_PALETTE[code - 30]
                    elif 90 <= code <= 97:
                        fg_color = ANSI_16_PALETTE[code - 82]
                    elif 40 <= code <= 47:
                        bg_color = ANSI_16_PALETTE[code - 40]
                    elif 100 <= code <= 107:
                        bg_color = ANSI_16_PALETTE[code - 92]
                    elif code == 39:
                        fg_color = FOREGROUND_RGB
                    elif code == 49:
                        bg_color = None
                    elif code in (38, 48):
                        if params[param_idx + 1] == 5:
                            resolved_color = color_from_256_index(params[param_idx + 2])
                            param_idx += 2
                        else:
                            resolved_color = (params[param_idx + 2], params[param_idx + 3], params[param_idx + 4])
                            param_idx += 4
                        if code == 38:
                            fg_color = resolved_color
                        else:
                            bg_color = resolved_color
                    param_idx += 1
                continue

            for char in token:
                eff_fg, eff_bg = (bg_color, fg_color) if is_reversed else (fg_color, bg_color)
                if is_reversed and eff_fg is None:
                    eff_fg = BACKGROUND_RGB
                if is_reversed and eff_bg is None:
                    eff_bg = FOREGROUND_RGB
                pixel_x = IMAGE_PADDING + col_index * cell_width
                pixel_y = IMAGE_PADDING + row_index * cell_height
                if eff_bg is not None:
                    draw.rectangle([pixel_x, pixel_y, pixel_x + cell_width, pixel_y + cell_height], fill=eff_bg)
                draw.text((pixel_x, pixel_y), char, font=bold_font if is_bold else regular_font, fill=eff_fg or FOREGROUND_RGB)
                col_index += 1

    canvas.save(output_path)


if __name__ == "__main__":
    render_ansi_to_png(Path(sys.argv[1]).read_text(), sys.argv[2])

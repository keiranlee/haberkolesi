"""Compose the Turkish social preview without touching the article cover."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from image_service import CATEGORY_TITLES

ASSETS = Path(__file__).resolve().parent / "assets"
SIZE = (1200, 630)
PADDING = 64


def _font(size):
    return ImageFont.truetype(str(ASSETS / "LiberationSans-Bold.ttf"), size)


def _headline(text):
    """Keep four lines or fewer, including titles with long product names."""
    width = SIZE[0] - 2 * PADDING
    for size in range(68, 35, -2):
        font = _font(size)
        lines = []
        current = ""
        for word in text.split():
            candidate = f"{current} {word}".strip()
            if font.getlength(candidate) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            if font.getlength(word) <= width:
                current = word
                continue
            current = ""
            for char in word:
                if font.getlength(current + char) > width:
                    lines.append(current)
                    current = ""
                current += char
        if current:
            lines.append(current)
        if len(lines) <= 4 and len(lines) * size * 1.12 <= 260:
            return lines, font
    tail = lines[3]
    while font.getlength(tail + "…") > width:
        tail = tail[:-1]
    return lines[:3] + [tail.rstrip() + "…"], font


def social_card(cover_path, target, title, category):
    with Image.open(cover_path) as cover:
        canvas = ImageOps.fit(cover.convert("RGB"), SIZE, Image.Resampling.LANCZOS)
    # The original local Gemini renderer already printed text on <id>.png.
    # Use its palette as a backdrop instead of overlaying a second headline.
    if Path(cover_path).stem.isdecimal():
        canvas = canvas.filter(ImageFilter.GaussianBlur(48))

    lines, font = _headline(title)
    spacing = round(font.size * 1.12)
    first_line = SIZE[1] - PADDING - round(font.size * 0.85) - spacing * (len(lines) - 1)
    category_y = first_line - 48

    # Preserve the focal point. Concentrate the shade where the text sits.
    shade = Image.new("L", (1, SIZE[1]))
    shade.putdata([
        round(255 * max(0.90 - y / 350, min(0.94, 0.08 + (y - category_y + 185) / 330)))
        for y in range(SIZE[1])
    ])
    canvas.paste((8, 13, 26), (0, 0, *SIZE), shade.resize(SIZE))
    with Image.open(ASSETS / "devosuit-light.png") as logo:
        logo.thumbnail((172, 88), Image.Resampling.LANCZOS)
        canvas.paste(logo, (PADDING, 40), logo)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((PADDING, category_y + 8, PADDING + 42, category_y + 13),
                           radius=2, fill="#FF8208")
    draw.text((PADDING + 56, category_y), CATEGORY_TITLES[category],
              font=_font(24), anchor="lt", fill="white")
    for index, line in enumerate(lines):
        draw.text((PADDING, first_line + index * spacing), line,
                  font=font, anchor="lt", fill="white")
    canvas.save(target, "JPEG", quality=93, subsampling=0, optimize=True)

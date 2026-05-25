import os
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

THEMES = {
    "default": {
        "G": "#538D4E", "Y": "#B59F3B", "X": "#3A3A3C",
        "empty": "#121213", "bg": "#121213", "border": "#3A3A3C",
        "text": "white", "title": "#818384",
    },
    "light": {
        "G": "#6AAA64", "Y": "#C9B458", "X": "#787C7E",
        "empty": "#FFFFFF", "bg": "#F9F9F9", "border": "#D3D6DA",
        "text": "white", "title": "#787C7E",
    },
    "ocean": {
        "G": "#1B6CA8", "Y": "#1E8BC3", "X": "#1A2C42",
        "empty": "#0D1F2D", "bg": "#0D1F2D", "border": "#1A2C42",
        "text": "white", "title": "#1E8BC3",
    },
    "colorblind": {
        "G": "#E69F00", "Y": "#56B4E9", "X": "#3A3A3C",
        "empty": "#121213", "bg": "#121213", "border": "#3A3A3C",
        "text": "white", "title": "#818384",
    },
    "kfupm": {
        "G": "#00573F", "Y": "#003E51", "X": "#373938",
        "empty": "#D9DAE4", "bg": "#1C1C1C", "border": "#D9DAE4",
        "text": "white", "title": "#D9DAE4",
    },
    "pink": {
        "G": "#D63384", "Y": "#C2185B", "X": "#4A2040",
        "empty": "#2D1021", "bg": "#2D1021", "border": "#7B3060",
        "text": "white", "title": "#F48FB1",
    },
}

# Keep legacy COLORS pointing at default for any external references
COLORS = THEMES["default"]

CELL_SIZE = 70
PADDING = 10
MARGIN = 30

_LOCAL_FONTS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")
_THMANYAH_BOLD = os.path.join(_LOCAL_FONTS, "thmanyahsans-Bold.otf")

def rtl(text: str) -> str:
    """Reorder Arabic text for RTL visual display in Pillow (no reshaping — keeps base Unicode codepoints)."""
    return get_display(text)

def get_font(size, bold=False):
    candidates = [
        _THMANYAH_BOLD,
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()

def render_grid(attempts, word_length, max_tries=6, language="EN", theme="default"):
    colors = THEMES.get(theme, THEMES["default"])
    cols = word_length
    rows = max_tries

    img_w = MARGIN * 2 + cols * CELL_SIZE + (cols - 1) * PADDING
    img_h = MARGIN * 2 + rows * CELL_SIZE + (rows - 1) * PADDING + 50

    img = Image.new("RGB", (img_w, img_h), colors["bg"])
    draw = ImageDraw.Draw(img)

    font_letter = get_font(32, bold=True)
    font_info   = get_font(18)

    for row in range(rows):
        for col in range(cols):
            x = MARGIN + col * (CELL_SIZE + PADDING)
            y = MARGIN + 50 + row * (CELL_SIZE + PADDING)

            if row < len(attempts):
                attempt = attempts[row]
                actual_col = (cols - 1 - col) if language == "AR" else col
                if actual_col < len(attempt["result"]):
                    color = colors[attempt["result"][actual_col]]
                else:
                    color = colors["empty"]
            else:
                color = colors["empty"]

            draw.rounded_rectangle(
                [x, y, x + CELL_SIZE, y + CELL_SIZE],
                radius=6,
                fill=color,
                outline=colors["border"],
                width=2
            )

            if row < len(attempts):
                attempt = attempts[row]
                actual_col = (cols - 1 - col) if language == "AR" else col
                if actual_col < len(attempt["guess"]):
                    letter = attempt["guess"][actual_col]
                    bbox = draw.textbbox((0, 0), letter, font=font_letter)
                    tw = bbox[2] - bbox[0]
                    th = bbox[3] - bbox[1]
                    draw.text(
                        (x + (CELL_SIZE - tw) // 2, y + (CELL_SIZE - th) // 2),
                        letter,
                        font=font_letter,
                        fill=colors["text"]
                    )

    if language == "AR":
        title = rtl("وردل")
        draw.text((img_w - MARGIN, 10), title, font=font_info, fill=colors["title"], anchor="ra")
    else:
        title = "Wordle - English"
        draw.text((MARGIN, 10), title, font=font_info, fill=colors["title"])

    return img

def save_grid(attempts, word_length, max_tries=6, language="EN", path="grid.png", theme="default"):
    img = render_grid(attempts, word_length, max_tries, language, theme)
    img.save(path)
    return path

if __name__ == "__main__":
    # Fake attempts to test rendering
    test_attempts = [
        {"guess": "BRAIN", "result": ["X", "X", "X", "X", "X"]},
        {"guess": "CLOUD", "result": ["X", "X", "X", "G", "X"]},
        {"guess": "EAGLE", "result": ["G", "G", "G", "G", "G"]},
    ]
    save_grid(test_attempts, word_length=5, language="EN", path="test_grid.png")
    print("Grid saved as test_grid.png")
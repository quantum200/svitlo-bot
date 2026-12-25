import io
import os
from PIL import Image, ImageDraw, ImageFont
from config import DTEK_GROUP

UK_MONTHS = {
    1: "січня",
    2: "лютого",
    3: "березня",
    4: "квітня",
    5: "травня",
    6: "червня",
    7: "липня",
    8: "серпня",
    9: "вересня",
    10: "жовтня",
    11: "листопада",
    12: "грудня",
}

RU_MONTHS = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}


def format_uk_date(date_str: str) -> str:
    try:
        y, m, d = map(int, date_str[:10].split("-"))
        return f"{d} {UK_MONTHS[m]} {y}"
    except Exception:
        return date_str


def format_ru_date(date_str: str) -> str:
    try:
        y, m, d = map(int, date_str[:10].split("-"))
        return f"{d} {RU_MONTHS[m]} {y}"
    except Exception:
        return date_str


def _hhmm_to_mins(t_str: str, is_end: bool = False) -> int:
    h, m = map(int, t_str.strip().split(":"))
    if is_end and h == 0 and m == 0:
        return 24 * 60
    return h * 60 + m


def _get_font(size: int, bold: bool = False):
    paths = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
        ]
    )
    for path in paths:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _draw_lightning(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    scale: float = 1.0,
) -> None:
    pts = [
        (cx + 2 * scale, cy - 11 * scale),
        (cx - 7 * scale, cy + 1 * scale),
        (cx - 1 * scale, cy + 1 * scale),
        (cx - 3 * scale, cy + 11 * scale),
        (cx + 7 * scale, cy - 1 * scale),
        (cx + 1 * scale, cy - 1 * scale),
    ]
    draw.polygon(pts, fill="#374151")


def generate_schedule_image(
    date_str: str,
    slots: list[str],
    title: str,
    lang: str = "uk",
) -> bytes:
    half_hours = [False] * 48
    for slot in slots:
        if "-" not in slot:
            continue
        s_str, e_str = slot.split("-", 1)
        s_idx = max(0, min(48, _hhmm_to_mins(s_str, is_end=False) // 30))
        e_idx = max(0, min(48, _hhmm_to_mins(e_str, is_end=True) // 30))
        for idx in range(s_idx, e_idx):
            half_hours[idx] = True

    is_ru = lang == "ru"
    display_date = format_ru_date(date_str) if is_ru else format_uk_date(date_str)
    group_word = "Группа" if is_ru else "Група"
    power_on_label = "Свет есть" if is_ru else "Світло є"
    power_off_label = "Отключение" if is_ru else "Відключення"

    cell_w = 48
    header_row_h = 38
    status_row_h = 56
    pad_x = 30
    pad_top = 75
    pad_bottom = 55

    width = pad_x * 2 + cell_w * 24
    height = pad_top + header_row_h + status_row_h + pad_bottom

    img = Image.new("RGB", (width, height), "#F8FAFC")
    draw = ImageDraw.Draw(img)

    font_title = _get_font(22, bold=True)
    font_hour = _get_font(16, bold=True)
    font_legend = _get_font(15, bold=False)

    header_text = f"{title}  •  {display_date}  •  {group_word} {DTEK_GROUP}"
    draw.text((pad_x, 26), header_text, fill="#0F172A", font=font_title)

    grid_top = pad_top
    status_top = grid_top + header_row_h

    for hour in range(24):
        x0 = pad_x + hour * cell_w
        x1 = x0 + cell_w

        draw.rectangle(
            [x0, grid_top, x1, status_top],
            fill="#E2E8F0",
            outline="#CBD5E1",
            width=1,
        )
        label = f"{hour:02d}"
        bbox = draw.textbbox((0, 0), label, font=font_hour)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.text(
            (x0 + (cell_w - tw) / 2, grid_top + (header_row_h - th) / 2 - 2),
            label,
            fill="#1E293B",
            font=font_hour,
        )

        off_left = half_hours[hour * 2]
        off_right = half_hours[hour * 2 + 1]
        xm = x0 + cell_w // 2

        draw.rectangle(
            [x0, status_top, xm, status_top + status_row_h],
            fill="#CBD5E1" if off_left else "#FFFFFF",
        )
        draw.rectangle(
            [xm, status_top, x1, status_top + status_row_h],
            fill="#CBD5E1" if off_right else "#FFFFFF",
        )
        draw.rectangle(
            [x0, status_top, x1, status_top + status_row_h],
            outline="#94A3B8",
            width=1,
        )

        cy = status_top + status_row_h / 2
        if off_left and off_right:
            _draw_lightning(draw, x0 + cell_w / 2, cy, scale=1.0)
        elif off_left:
            _draw_lightning(draw, x0 + cell_w / 4, cy, scale=0.75)
        elif off_right:
            _draw_lightning(draw, xm + cell_w / 4, cy, scale=0.75)

    ly = status_top + status_row_h + 18
    draw.rectangle([pad_x, ly, pad_x + 20, ly + 20], fill="#FFFFFF", outline="#94A3B8")
    draw.text((pad_x + 28, ly + 1), power_on_label, fill="#334155", font=font_legend)

    ox = pad_x + 150
    draw.rectangle([ox, ly, ox + 20, ly + 20], fill="#CBD5E1", outline="#94A3B8")
    draw.text((ox + 28, ly + 1), power_off_label, fill="#334155", font=font_legend)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

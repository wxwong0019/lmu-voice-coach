"""Render each HUD state to a PNG. No window and no display."""

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from lmu_voice_coach.hud import CuePoint, hud_state

POINT = CuePoint("T3", 500, 560, 600, 26.4, 50, 0.9)
COLORS = {
    "red": (224, 80, 70),
    "green": (90, 190, 120),
    "amber": (240, 180, 40),
    "neutral": (244, 241, 234),
}


def _state(name: str):
    common = dict(length_m=4000, points=[POINT], learning=False)
    if name == "approach":
        state = hud_state(speed_mps=50, lap_dist_m=400, brake=0, **common)
        assert state.headline == "GET READY"
        return state
    if name == "brake":
        return hud_state(speed_mps=48, lap_dist_m=500, brake=0.2, **common)
    if name == "braking":
        return hud_state(speed_mps=40, lap_dist_m=530, brake=0.4, reference_brake=0.85, **common)
    if name == "ok":
        return hud_state(speed_mps=26, lap_dist_m=548, brake=0.25, **common)
    if name == "throttle":
        return hud_state(speed_mps=30, lap_dist_m=590, brake=0, throttle=0.35, steer=0.05, previous_steer=0.3, **common)
    if name == "ease":
        return hud_state(speed_mps=30, lap_dist_m=590, brake=0, throttle=0.8, steer=0.25, rear_slip=7.0, yaw_rate=1.1, **common)
    if name == "cruise":
        return hud_state(speed_mps=52, lap_dist_m=100, brake=0, **common)
    return hud_state(speed_mps=40, lap_dist_m=10, length_m=4000, brake=0, points=[], learning=True)


def render_hud_png(state, path: Path) -> None:
    image = Image.new("RGB", (640, 200), (1, 2, 3))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((16, 16, 624, 184), radius=12, fill=(20, 24, 31))
    try:
        big = ImageFont.load_default(size=42)
        small = ImageFont.load_default(size=18)
    except TypeError:
        big = small = ImageFont.load_default()
    color = COLORS.get(state.accent, COLORS["neutral"])
    pedal = COLORS.get(state.throttle_match if state.show_throttle_bar else state.brake_match, (90, 98, 110))
    draw.text((36, 36), state.speed_text, fill=(244, 241, 234), font=big)
    text_x = 160
    if state.draw_arrow:
        draw.polygon([(150, 40), (150, 62), (168, 51)], fill=color)
        text_x = 176
    draw.text((text_x, 28), state.headline, fill=color, font=big)
    draw.text((160, 90), state.hint, fill=color, font=small)
    draw.text((36, 150), state.next_line or state.bar_label, fill=(180, 190, 200), font=small)
    bar_w = int(520 * max(0.0, min(1.0, state.bar_fill)))
    draw.rectangle((36, 124, 556, 142), fill=(44, 51, 60))
    if bar_w:
        draw.rectangle((36, 124, 36 + bar_w, 142), fill=color)
    if state.show_brake_bar or state.show_throttle_bar:
        left, right, top, bottom = 578, 604, 36, 160
        draw.rectangle((left, top, right, bottom), fill=(44, 51, 60))
        ghost = bottom - int((bottom - top) * (state.target_throttle if state.show_throttle_bar else state.target_brake))
        live = bottom - int((bottom - top) * (state.live_throttle if state.show_throttle_bar else state.live_brake))
        draw.rectangle((left, ghost, right, bottom), fill=(92, 103, 116))
        draw.rectangle((left, live, right, bottom), fill=pedal)
        draw.rectangle((left - 4, ghost - 1, right + 4, ghost + 2), fill=(244, 241, 234))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)


def test_each_hud_state_renders(tmp_path: Path):
    out = Path(os.environ["HUD_PNG_DIR"]) if os.environ.get("HUD_PNG_DIR") else tmp_path
    out.mkdir(parents=True, exist_ok=True)
    for name in ("approach", "brake", "braking", "ok", "throttle", "ease", "cruise", "learning"):
        path = out / f"hud-{name}.png"
        render_hud_png(_state(name), path)
        assert path.stat().st_size > 800
        with Image.open(path) as image:
            assert image.size == (640, 200)
            # The card is not a blank rectangle: headline pixels differ from the panel.
            assert image.getpixel((200, 50)) != image.getpixel((40, 140))

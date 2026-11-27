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
        assert state.headline == "READY"
        return state
    if name == "brake":
        return hud_state(speed_mps=48, lap_dist_m=500, brake=0.2, **common)
    if name == "braking":
        return hud_state(speed_mps=40, lap_dist_m=530, brake=0.4, reference_brake=0.85, **common)
    if name == "ok":
        return hud_state(speed_mps=26, lap_dist_m=548, brake=0.25, **common)
    if name == "throttle":
        return hud_state(speed_mps=30, lap_dist_m=590, brake=0, throttle=0.35, steer=0.05, previous_steer=0.3, **common)
    if name == "gentle":
        return hud_state(speed_mps=30, lap_dist_m=590, brake=0, throttle=0.28, steer=0.16, previous_steer=0.4, **common)
    if name == "full":
        return hud_state(speed_mps=40, lap_dist_m=620, brake=0, throttle=0.95, steer=0.02, previous_steer=0.2, **common)
    if name == "coming":
        state = hud_state(speed_mps=42, lap_dist_m=530, brake=0.55, throttle=0.0, **common)
        return _pedal(state, live_brake=0.55, target_brake=0.50, ahead_throttle=0.30, ahead_brake=0.0, pedal_match="good", headline="BRAKE", hint="95")
    if name == "coast":
        state = hud_state(speed_mps=32, lap_dist_m=548, brake=0.2, throttle=0.0, **common)
        return _pedal(state, live_brake=0.18, target_brake=0.0, ahead_throttle=0.0, pedal_match="good", headline="STEADY", hint="too fast", reason="too fast")
    if name == "amber":
        state = hud_state(speed_mps=30, lap_dist_m=590, brake=0, throttle=0.85, steer=0.16, previous_steer=0.4, **common)
        return _pedal(state, live_throttle=0.85, target_throttle=0.30, pedal_match="amber", headline="GENTLE", hint="30")
    if name == "ease":
        return hud_state(speed_mps=30, lap_dist_m=590, brake=0, throttle=0.8, steer=0.25, rear_slip=7.0, yaw_rate=1.1, **common)
    if name == "cruise":
        return hud_state(speed_mps=52, lap_dist_m=100, brake=0, steer=0.02, **common)
    if name == "straight":
        return hud_state(speed_mps=50, lap_dist_m=100, brake=0, throttle=1.0, steer=0.02, **common)
    if name == "steady":
        state = hud_state(
            speed_mps=24, lap_dist_m=575, brake=0, throttle=0.4, steer=0.30,
            lat_g=1.45, rear_slip=2.0, **common,
        )
        assert state.headline == "STEADY"
        assert state.reason == "grip"
        return state
    return hud_state(speed_mps=40, lap_dist_m=10, length_m=4000, brake=0, points=[], learning=True)


def _pedal(state, **overrides):
    values = {name: getattr(state, name) for name in state.__dataclass_fields__}
    values.update(overrides)
    values["show_pedal"] = True
    from lmu_voice_coach.hud import HudState

    return HudState(**values)


def _blend(fg, bg, alpha: float) -> tuple[int, int, int]:
    return tuple(int(round(alpha * f + (1 - alpha) * b)) for f, b in zip(fg, bg))


def _draw_pedal(draw, state) -> None:
    left, right, top, bottom = 36, 600, 108, 166
    mid = (left + right) / 2
    half = (right - left) / 2
    track = (44, 51, 60)
    draw.rectangle((left, top, right, bottom), fill=track)
    zone = _blend((255, 255, 255), track, 0.40)
    if state.target_brake >= state.target_throttle:
        mark = mid - half * state.target_brake
        if mid - mark > 1:
            draw.rectangle((mark, top, mid, bottom), fill=zone)
    else:
        mark = mid + half * state.target_throttle
        if mark - mid > 1:
            draw.rectangle((mid, top, mark, bottom), fill=zone)
    match = state.pedal_match
    brake_color = (255, 109, 92) if match == "good" else (224, 138, 58)
    gas_color = (141, 255, 180) if match == "good" else (224, 138, 58)
    inset = 6
    if state.live_brake > 0:
        color = brake_color if state.live_brake >= state.live_throttle else (224, 122, 95)
        draw.rectangle((mid - half * state.live_brake, top + inset, mid, bottom - inset), fill=color)
    if state.live_throttle > 0:
        color = gas_color if state.live_throttle > state.live_brake else (125, 206, 160)
        draw.rectangle((mid, top + inset, mid + half * state.live_throttle, bottom - inset), fill=color)
    draw.rectangle((mark - 5, top - 16, mark + 5, bottom + 16), fill=(255, 255, 255))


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
    draw.text((36, 36), state.speed_text, fill=(244, 241, 234), font=big)
    text_x = 160
    if state.draw_arrow:
        draw.polygon([(150, 40), (150, 62), (168, 51)], fill=color)
        text_x = 176
    draw.text((text_x, 28), state.headline, fill=color, font=big)
    draw.text((160, 90), state.hint, fill=color, font=small)
    if state.show_pedal:
        _draw_pedal(draw, state)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)


def test_each_hud_state_renders(tmp_path: Path):
    out = Path(os.environ["HUD_PNG_DIR"]) if os.environ.get("HUD_PNG_DIR") else tmp_path
    out.mkdir(parents=True, exist_ok=True)
    for name in ("approach", "brake", "braking", "ok", "coast", "coming", "gentle", "throttle", "full", "straight", "steady", "amber", "ease", "cruise", "learning"):
        path = out / f"hud-{name}.png"
        render_hud_png(_state(name), path)
        assert path.stat().st_size > 800
        with Image.open(path) as image:
            assert image.size == (640, 200)
            # The card is not a blank rectangle: headline pixels differ from the panel.
            assert image.getpixel((200, 50)) != image.getpixel((40, 140))

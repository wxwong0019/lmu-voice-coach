"""Render each HUD state to a PNG. No window and no display."""

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from lmu_voice_coach.hud import CuePoint, hud_state
from lmu_voice_coach.overlay_window import fit_subreason_size, is_subreason, subreason_origin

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
        state = hud_state(speed_mps=50, lap_dist_m=490, brake=0, **common)
        assert state.headline in ("READY", "BRAKE")
        assert state.target_brake > 0
        assert state.target_throttle == 0.0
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
        return _pedal(
            state, live_brake=0.18, target_brake=0.0, ahead_throttle=0.0, pedal_match="good",
            headline="STEADY", hint="too fast", reason="too fast", accent="green",
        )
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
    if name == "steady-fast":
        return hud_state(speed_mps=36, lap_dist_m=450, brake=0, throttle=0, steer=0.05, lat_g=0.2, rear_slip=0.3, **common)
    if name == "steady-slide":
        # A loose rear is EASE, the only slide word, with the mark in the centre.
        state = hud_state(speed_mps=30, lap_dist_m=200, brake=0, throttle=0.2, steer=0.05, rear_slip=4.2, lat_g=0.3, **common)
        assert state.headline == "EASE"
        assert state.reason == "slide"
        assert state.target_brake == 0.0 and state.target_throttle == 0.0
        return state
    return hud_state(speed_mps=40, lap_dist_m=200, length_m=4000, brake=0, points=[POINT], learning=True)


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


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_box(font, text: str) -> tuple[int, int]:
    if not text:
        return 0, 0
    if hasattr(font, "getbbox"):
        left, top, right, bottom = font.getbbox(text)
        return right - left, bottom - top
    width, height = font.getsize(text)
    return width, height


def render_hud_png(state, path: Path) -> None:
    card_right = 624
    width = 640
    hint = state.hint or ""
    reason = getattr(state, "reason", "") or ""
    big = _font(42)
    head_w, head_h = _text_box(big, state.headline)
    text_x = 176 if state.draw_arrow else 160
    headline_top = 28
    if is_subreason(hint, reason):
        gap = 14

        def measure(size: int, text: str) -> int:
            return _text_box(_font(size), text)[0]

        room = card_right - (text_x + head_w + gap)
        size = fit_subreason_size(measure, hint, max(0, room), 18)
        reason_w, reason_h = _text_box(_font(size), hint)
        if text_x + head_w + gap + reason_w > card_right:
            width = text_x + head_w + gap + reason_w + 24
            card_right = width - 16
    image = Image.new("RGB", (width, 200), (1, 2, 3))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((16, 16, card_right, 184), radius=12, fill=(20, 24, 31))
    color = COLORS.get(state.accent, COLORS["neutral"])
    draw.text((36, 36), state.speed_text, fill=(244, 241, 234), font=big)
    if state.draw_arrow:
        draw.polygon([(150, 40), (150, 62), (168, 51)], fill=color)
    draw.text((text_x, headline_top), state.headline, fill=color, font=big)
    if is_subreason(hint, reason):
        gap = 14

        def measure(size: int, text: str) -> int:
            return _text_box(_font(size), text)[0]

        room = card_right - (text_x + head_w + gap)
        size = fit_subreason_size(measure, hint, max(0, room), 18)
        small = _font(size)
        _reason_w, reason_h = _text_box(small, hint)
        left, top = subreason_origin(text_x, headline_top, head_w, head_h, reason_h, gap)
        draw.text((left, top), hint, fill=color, font=small)
    elif hint:
        draw.text((text_x, 90), hint, fill=color, font=_font(18))
    if state.show_pedal:
        _draw_pedal(draw, state)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)


def test_each_hud_state_renders(tmp_path: Path):
    out = Path(os.environ["HUD_PNG_DIR"]) if os.environ.get("HUD_PNG_DIR") else tmp_path
    out.mkdir(parents=True, exist_ok=True)
    names = (
        "approach", "brake", "braking", "ok", "coast", "coming", "gentle", "throttle", "full",
        "straight", "steady", "steady-fast", "steady-slide", "amber", "ease", "cruise", "learning",
    )
    for name in names:
        path = out / f"hud-{name}.png"
        render_hud_png(_state(name), path)
        assert path.stat().st_size > 800
        with Image.open(path) as image:
            assert image.size[1] == 200
            assert image.size[0] >= 640
            # The card is not a blank rectangle. A quiet word still draws the speed.
            panel = (20, 24, 31)
            ink = [image.getpixel((x, y)) for x in range(36, 220) for y in range(30, 80)]
            assert any(pixel != panel for pixel in ink)


def _green_pixels(image: Image.Image) -> list[tuple[int, int]]:
    found = []
    for y in range(image.size[1]):
        for x in range(image.size[0]):
            red, green, blue = image.getpixel((x, y))[:3]
            if green > 140 and green > red + 30 and green > blue + 20:
                found.append((x, y))
    return found


def test_subreason_sits_on_the_cue_line(tmp_path: Path):
    """grip, too fast, and slide are beside STEADY, not under it where the bar is."""
    assert subreason_origin(160, 28, 150, 42, 18, 14) == (324, 40)
    assert fit_subreason_size(lambda size, _text: size * 20, "too fast", room=80, start=18, minimum=9) == 9
    for name in ("steady", "coast"):
        path = tmp_path / f"hud-{name}.png"
        state = _state(name)
        render_hud_png(state, path)
        with Image.open(path) as image:
            green = _green_pixels(image)
        assert green, name
        assert max(y for _x, y in green) < 100, name
        assert max(x for x, _y in green) < image.size[0] - 12
        # The reason continues to the right of the cue word.
        assert any(x > 280 and y < 90 for x, y in green), name

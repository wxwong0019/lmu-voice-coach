"""Show the real overlay over a colored window and check the screenshot.

The margins use the color key, so the background color must show through.
The HUD must contain the BRAKE headline, not an empty rectangle.
"""

from __future__ import annotations

import sys
from pathlib import Path

MAGENTA = "#ff00aa"


def main() -> int:
    root_dir = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root_dir))
    import tkinter as tk

    from PIL import ImageGrab

    from lmu_voice_coach.models import Settings
    from lmu_voice_coach.overlay import OverlayInputs
    from lmu_voice_coach.overlay_window import OverlayWindow

    path = Path(sys.argv[1] if len(sys.argv) > 1 else "overlay-shot.png")
    root = tk.Tk()
    root.title("overlay backdrop")
    root.geometry("1200x700+0+0")
    root.configure(bg=MAGENTA)
    root.attributes("-topmost", True)
    backdrop = tk.Frame(root, bg=MAGENTA, width=1200, height=700)
    backdrop.pack(fill="both", expand=True)
    root.update()
    settings = Settings(overlay_enabled=True, overlay_opacity=1.0, overlay_scale=1.0, overlay_placed=True)
    settings.overlay_x = backdrop.winfo_rootx() + 80
    settings.overlay_y = backdrop.winfo_rooty() + 80
    inputs = OverlayInputs(
        speed_mps=50,
        speed_unit="km/h",
        phase="brake",
        headline="BRAKE",
        hint="→ 95",
        next_line="",
        bar_fill=1.0,
        bar_label="BRAKE",
        brake_guide=0.8,
        accent="red",
        corner_name="T3",
    )
    window = OverlayWindow(
        root,
        get_settings=lambda: settings,
        get_inputs=lambda: inputs,
        get_adjust=lambda: False,
        on_move=lambda _x, _y: None,
        on_scale=lambda _s: None,
    )
    window.set_visible(True)
    window.win.attributes("-topmost", True)
    root.update()
    window.win.update()
    root.after(500, root.quit)
    root.mainloop()
    x, y = window.win.winfo_rootx(), window.win.winfo_rooty()
    width, height = window.win.winfo_width(), window.win.winfo_height()
    image = ImageGrab.grab(bbox=(x, y, x + width, y + height))
    image.save(path)
    pixels = list(image.getdata())
    background = ImageGrab.grab(bbox=(backdrop.winfo_rootx() + 8, backdrop.winfo_rooty() + 8, backdrop.winfo_rootx() + 9, backdrop.winfo_rooty() + 9)).getpixel((0, 0))
    corner = pixels[0]
    red = sum(1 for r, g, b in pixels if r > 160 and r > g + 30 and r > b + 30)

    def close(a, b) -> bool:
        return all(abs(int(a[i]) - int(b[i])) < 40 for i in range(3))

    print(
        f"overlay shot {path} size={image.size} red={red} corner={corner} background={background} "
        f"pos={x},{y} {width}x{height}"
    )
    window.close()
    root.destroy()
    if not close(corner, background):
        print("color key did not show the background through the overlay margin", file=sys.stderr)
        return 1
    if red < 20:
        print("HUD content was not drawn (no BRAKE-colored pixels)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

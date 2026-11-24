"""Tiny top-down corner drawing for the session summary."""

from __future__ import annotations

from pathlib import Path


def _bounds(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in points]
    zs = [p[1] for p in points]
    return min(xs), min(zs), max(xs), max(zs)


def normalise(
    ref: list[tuple[float, float]],
    current: list[tuple[float, float]],
    width: float = 320,
    height: float = 180,
    pad: float = 16,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    pool = list(ref) + list(current)
    if len(pool) < 2:
        return [], []
    min_x, min_z, max_x, max_z = _bounds(pool)
    span_x = max(max_x - min_x, 1e-3)
    span_z = max(max_z - min_z, 1e-3)
    inner_w = width - 2 * pad
    inner_h = height - 2 * pad
    scale = min(inner_w / span_x, inner_h / span_z)

    def convert(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        out = []
        for x, z in points:
            px = pad + (x - min_x) * scale
            # Screen y grows downward; track z grows "up" on the page.
            py = height - pad - (z - min_z) * scale
            out.append((px, py))
        return out

    return convert(ref), convert(current)


def corner_svg(
    ref: list[tuple[float, float]],
    current: list[tuple[float, float]],
    title: str,
) -> str:
    ref_n, cur_n = normalise(ref, current)
    def poly(points: list[tuple[float, float]]) -> str:
        if len(points) < 2:
            return ""
        body = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
        return body

    ref_pts = poly(ref_n)
    cur_pts = poly(cur_n)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200" viewBox="0 0 320 200">\n'
        '<rect width="320" height="200" fill="#121418"/>\n'
        f'<text x="12" y="18" fill="#f2efe6" font-family="Segoe UI, sans-serif" font-size="13">{_xml(title)}</text>\n'
        f'<polyline fill="none" stroke="#f0b429" stroke-width="3" points="{ref_pts}"/>\n'
        f'<polyline fill="none" stroke="#7dcea0" stroke-width="2" points="{cur_pts}"/>\n'
        '<text x="12" y="190" fill="#9aa3ad" font-family="Segoe UI, sans-serif" font-size="11">'
        "amber reference, green this lap</text>\n"
        "</svg>\n"
    )


def write_corner_svg(
    path: Path,
    ref: list[tuple[float, float]],
    current: list[tuple[float, float]],
    title: str,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(corner_svg(ref, current, title), encoding="utf-8")
    return path


def _xml(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )

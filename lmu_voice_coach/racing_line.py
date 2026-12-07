"""Saved corner shapes and the braking-distance color for the look-ahead.

Each turn is the fastest clean pass of that window: from the corner's entry
(the speed maximum before the minimum) to the next corner's entry. A worse
pass, an incomplete lap, an off, a stall, or a spin does not replace it.
Turns from different laps are blended over a short stretch so the drawn line
does not step.

The color is the deceleration the live speed still needs before the binding
apex, divided by the braking he has actually shown. It is the same apex and
the same braking strength the card uses. It is not the saved lap's minimum
speed, and it is not a generic class table.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .plan import STALL_MPS, Bind, _lap_apexes

BLEND_M = 20.0
STEP_M = 4.0
LOOK_M = 170.0
# A lap has to cover the circuit. A short outing is not a shape to keep.
MIN_LAP_S = 80.0
MAX_LAP_S = 200.0
MIN_COVER = 0.85
# One scale, for every section, whether or not the brake word is already up.
# Red is still a real brake (the bar's high BRAKE mark). Yellow is the short
# trail after that mark has fallen. Green is at the apex speed. The edge
# slides with speed; it does not jump when the word appears.
# The nose keeps its color until the ratio clears the other edge.
# Red is the bite: a_req has reached most of the braking this stop held,
# which is when the bar's BRAKE call arrives. It stays red through that
# stop until the ratio has fallen, so a high BRAKE mark is not painted
# yellow. Yellow is the trail after that, and the early pedal before the
# point. Green is the apex speed.
RED_ON = 0.70
RED_OFF = 0.30
YELLOW_ON = 0.12
YELLOW_OFF = 0.07
# The coloured line comes on this long before the brake point, then stays
# until the corner's exit. The yellow edge (YELLOW_ON) is crossed much
# earlier on a fast straight, so it colours the sections once the line is
# up; it does not by itself light the straight.
LINE_LEAD_S = 3.0
# The line must not drop at the apex. A saved exit closer than this is pushed
# forward. An unmatched corner is not given this as its exit: the exit is
# where the bend actually finishes.
EXIT_MARGIN_M = 40.0
# How far past an unmatched apex the line may stay up while the bend is
# still turning. Past this the corner is over even if the heading never
# settled.
_EXIT_CAP_M = 240.0


@dataclass
class LinePoint:
    dist: float
    x: float
    z: float
    lat: float
    edge: float


@dataclass
class TurnPass:
    entry_m: float
    apex_m: float
    end_m: float
    time_s: float
    lap: int
    points: tuple[LinePoint, ...]


@dataclass
class LineBook:
    length_m: float = 0.0
    turns: list[TurnPass] = field(default_factory=list)
    buf: list = field(default_factory=list)
    seen: int = 0

    def same(self, dist_a: float, dist_b: float, span: float = 40.0) -> bool:
        length = self.length_m
        if length <= 100:
            return abs(dist_a - dist_b) < span
        delta = abs((dist_a - dist_b + length * 0.5) % length - length * 0.5)
        return delta < span


def learn_line(book: LineBook | None, samples) -> LineBook:
    """Fold newly arrived samples. A finished lap may replace a slower clean pass."""
    if book is None:
        book = LineBook()
    if not samples:
        return book
    if book.seen > len(samples):
        _finish(book, book.buf)
        book.buf = []
        book.seen = 0
    cursor = book.seen
    while cursor < len(samples):
        item = samples[cursor]
        if book.buf and item.lap_dist_m < book.buf[-1].lap_dist_m - 400.0:
            _finish(book, book.buf)
            book.buf = []
        if item.track_length_m > 100 and not item.in_pits:
            book.buf.append(item)
            book.length_m = item.track_length_m or book.length_m
        cursor += 1
    book.seen = len(samples)
    return book


def finish_open_line(book: LineBook | None) -> None:
    """Close the lap still in the buffer, the way a session end does."""
    if book is None or len(book.buf) < 40:
        return
    _finish(book, book.buf)
    book.buf = []
    book.seen = 0


def _finish(book: LineBook, lap) -> None:
    if len(lap) < 40 or book.length_m <= 100:
        return
    duration = lap[-1].t - lap[0].t
    if not (MIN_LAP_S < duration < MAX_LAP_S):
        return
    if _coverage(lap, book.length_m) < MIN_COVER:
        return
    turns = _turns_of(lap, book.length_m)
    for turn in turns:
        if turn is None:
            continue
        _keep(book, turn)


def _coverage(lap, length: float) -> float:
    driven = 0.0
    for index in range(1, len(lap)):
        step = lap[index].lap_dist_m - lap[index - 1].lap_dist_m
        if 0.0 < step < 80.0:
            driven += step
    return driven / length


def _turns_of(lap, length: float) -> list[TurnPass | None]:
    apexes = _lap_apexes(lap)
    if len(apexes) < 1:
        return []
    # _lap_apexes returns (dist, speed, entry_speed, decel). Recover the entry
    # distance from the same walk _stop_of uses, by finding the sample.
    found = []
    for row in apexes:
        index = _index_at(lap, row[0])
        if index is None:
            continue
        entry_dist, entry_t = _entry_of(lap, index)
        found.append((entry_dist, entry_t, row[0], index, int(lap[index].lap_number)))
    found.sort(key=lambda item: item[0])
    turns: list[TurnPass | None] = []
    for index, item in enumerate(found):
        entry_m, entry_t, apex_m, _apex_i, lap_no = item
        nxt = found[(index + 1) % len(found)]
        end_m = nxt[0]
        end_t = nxt[1]
        if index + 1 == len(found):
            # Around the line: the time runs through the start/finish.
            end_t = nxt[1] + (lap[-1].t - lap[0].t)
        window = _between(lap, entry_m, end_m)
        if len(window) < 4 or _dirty(window):
            turns.append(None)
            continue
        span = (end_m - entry_m) % length
        if span < 30.0 or span > length * 0.6:
            turns.append(None)
            continue
        time_s = end_t - entry_t
        if time_s <= 0.4:
            turns.append(None)
            continue
        points = _resample(window, length)
        if len(points) < 3:
            turns.append(None)
            continue
        turns.append(TurnPass(entry_m, apex_m, end_m, time_s, lap_no, tuple(points)))
    return turns


def _index_at(lap, dist: float) -> int | None:
    best = None
    best_gap = 1e9
    for index, sample in enumerate(lap):
        gap = abs(sample.lap_dist_m - dist)
        if gap < best_gap:
            best_gap = gap
            best = index
    if best is None or best_gap > 8.0:
        return None
    return best


def _entry_of(lap, index: int) -> tuple[float, float]:
    """Distance and time of the speed maximum before this minimum."""
    peak_i = index
    for cursor in range(index - 1, max(0, index - 400), -1):
        if lap[cursor].lap_dist_m > lap[cursor + 1].lap_dist_m + 200.0:
            break
        if lap[cursor].speed_mps >= lap[peak_i].speed_mps:
            peak_i = cursor
        elif lap[peak_i].speed_mps - lap[cursor].speed_mps > 4.0 and index - cursor > 20:
            break
    return lap[peak_i].lap_dist_m, lap[peak_i].t


def _between(lap, start: float, end: float) -> list:
    if end >= start:
        return [sample for sample in lap if start - 1.0 <= sample.lap_dist_m <= end + 1.0]
    late = [sample for sample in lap if sample.lap_dist_m >= start - 1.0]
    early = [sample for sample in lap if sample.lap_dist_m <= end + 1.0]
    return late + early


def _dirty(window) -> bool:
    """Off the edge, a stall, a spin, pits, or an invalid lap. Not a saved shape."""
    for sample in window:
        if sample.in_pits or getattr(sample, "lap_invalid", False):
            return True
        if _past_edge(sample):
            return True
        if 1.0 < sample.speed_mps < STALL_MPS:
            return True
        if abs(getattr(sample, "rear_slip", 0.0) or 0.0) > 6.0:
            return True
    return False


def _past_edge(sample) -> bool:
    """Off when |lat| is past the nearest edge. No extra margin."""
    edge = abs(float(getattr(sample, "track_edge_m", 0.0) or 0.0))
    if edge < 0.5:
        return False
    return abs(float(getattr(sample, "lateral_m", 0.0) or 0.0)) > edge


def _resample(window, length: float) -> list[LinePoint]:
    ordered = list(window)
    points: list[LinePoint] = []
    last = None
    for sample in ordered:
        if last is not None:
            step = (sample.lap_dist_m - last) % (length if length > 100 else 1e9)
            if step < STEP_M:
                continue
        points.append(LinePoint(
            float(sample.lap_dist_m),
            float(sample.x),
            float(sample.z),
            float(sample.lateral_m),
            float(sample.track_edge_m),
        ))
        last = sample.lap_dist_m
    return points


def _keep(book: LineBook, turn: TurnPass) -> None:
    for index, old in enumerate(book.turns):
        if book.same(old.apex_m, turn.apex_m, 50.0):
            # A slower or equal pass does not replace the one we have.
            if turn.time_s < old.time_s - 0.02:
                book.turns[index] = turn
            return
    book.turns.append(turn)
    book.turns.sort(key=lambda item: item.entry_m)


def line_to_json(book: LineBook) -> dict:
    turns = []
    for turn in book.turns:
        turns.append({
            "entry": round(turn.entry_m, 1),
            "apex": round(turn.apex_m, 1),
            "end": round(turn.end_m, 1),
            "time": round(turn.time_s, 3),
            "lap": int(turn.lap),
            "points": [
                [round(point.dist, 1), round(point.x, 2), round(point.z, 2), round(point.lat, 2), round(point.edge, 2)]
                for point in turn.points
            ],
        })
    return {"version": 1, "length_m": round(float(book.length_m), 1), "turns": turns}


def line_from_json(raw: dict) -> LineBook | None:
    if not isinstance(raw, dict):
        return None
    try:
        length = float(raw.get("length_m") or 0.0)
    except (TypeError, ValueError):
        return None
    if length <= 100:
        return None
    book = LineBook(length_m=length)
    for row in raw.get("turns") or []:
        if not isinstance(row, dict):
            continue
        points = []
        for item in row.get("points") or []:
            if not isinstance(item, (list, tuple)) or len(item) < 5:
                continue
            try:
                points.append(LinePoint(float(item[0]), float(item[1]), float(item[2]), float(item[3]), float(item[4])))
            except (TypeError, ValueError):
                continue
        if len(points) < 3:
            continue
        try:
            book.turns.append(TurnPass(
                float(row["entry"]), float(row["apex"]), float(row["end"]),
                float(row["time"]), int(row.get("lap") or 0), tuple(points),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return book or None


def stitched_points(book: LineBook) -> list[LinePoint]:
    """Turns in lap order, with a short blend where two passes meet."""
    if not book.turns:
        return []
    ordered = sorted(book.turns, key=lambda turn: turn.entry_m)
    out: list[LinePoint] = []
    for index, turn in enumerate(ordered):
        points = list(turn.points)
        nxt = ordered[(index + 1) % len(ordered)] if len(ordered) > 1 else None
        if nxt is not None and nxt is not turn and not book.same(turn.end_m, nxt.entry_m, 8.0):
            points = _blend_tail(points, list(nxt.points))
        if out and points and _near(out[-1], points[0]):
            points = points[1:]
        out.extend(points)
    return out


def _near(a: LinePoint, b: LinePoint) -> bool:
    return math.hypot(a.x - b.x, a.z - b.z) < 2.0


def _blend_tail(left: list[LinePoint], right: list[LinePoint]) -> list[LinePoint]:
    """Fade the last BLEND_M of this pass toward the next pass's opening."""
    if len(left) < 4 or len(right) < 2:
        return left
    tail = left[-1].dist
    blended = []
    for point in left:
        gap = (tail - point.dist) % 10000.0
        if gap > BLEND_M:
            blended.append(point)
            continue
        share = 1.0 - gap / BLEND_M
        other = min(right, key=lambda item: abs(item.dist - point.dist) if abs(item.dist - point.dist) < 500 else 1e9)
        blended.append(LinePoint(
            point.dist,
            point.x * (1.0 - share) + other.x * share,
            point.z * (1.0 - share) + other.z * share,
            point.lat * (1.0 - share) + other.lat * share,
            point.edge * (1.0 - share) + other.edge * share,
        ))
    return blended


def travel_heading(x0: float, z0: float, x1: float, z1: float) -> tuple[float, float] | None:
    """Unit direction of travel in the ground plane. Recorded yaw is a rate, not this."""
    dx = x1 - x0
    dz = z1 - z0
    mag = math.hypot(dx, dz)
    if mag < 0.3:
        return None
    return dx / mag, dz / mag


def heading_from_ori(ori) -> float | None:
    """Heading from LMU ``mOri``.

    The three rows are the car's local axes in world coordinates. Local +Z is
    forward. Recorded ``yaw`` is ``mLocalRot.y``, a rate of about ±0.8 rad/s,
    and is not a heading. Callers that have moved use :func:`travel_heading`,
    which is the direction of the polyline itself.
    """
    try:
        forward = ori[2]
        fx = float(forward.x)
        fz = float(forward.z)
    except (AttributeError, IndexError, TypeError, ValueError):
        return None
    if fx * fx + fz * fz < 1e-8:
        return None
    return math.atan2(fx, fz)


def car_axes(heading: tuple[float, float]) -> tuple[tuple[float, float], tuple[float, float]]:
    """Forward and left unit vectors. Y is up, so left is (-fz, fx)."""
    fx, fz = heading
    return (fx, fz), (-fz, fx)


def project_point(x: float, z: float, origin: tuple[float, float], heading: tuple[float, float]) -> tuple[float, float]:
    """Metres forward and metres left of the car."""
    dx = x - origin[0]
    dz = z - origin[1]
    (fx, fz), (lx, lz) = car_axes(heading)
    return dx * fx + dz * fz, dx * lx + dz * lz


@dataclass(frozen=True)
class DrawPoint:
    forward: float
    lateral: float
    color: str
    half_width: float
    # Lateral of the lane centre, in the same frame as ``lateral``.
    centre: float
    # Lap distance of the saved point. The window is the next LOOK_M of this.
    dist: float = 0.0


def nose_from_mark(signed: float, word: str, previous: str) -> str:
    """Color at the car from the word and mark the card is already showing.

    ``signed`` and ``word`` are that frame's latched pedal, not a second
    calculation. BRAKE is red, LIFT is yellow, and a throttle word is green
    even when the path ahead is already red.
    """
    del signed, previous
    if word == "BRAKE":
        return "red"
    if word == "LIFT":
        return "yellow"
    return "green"


def nose_color(ratio: float, previous: str, *, in_stop: bool = False) -> str:
    """Red, yellow, or green, held until the ratio clears the other edge.

    ``in_stop`` is accepted so older callers still run. It does not change
    the scale: the edge is the same before and after the brake word.
    """
    del in_stop
    if previous == "red":
        if ratio >= RED_OFF:
            return "red"
        if ratio >= YELLOW_OFF:
            return "yellow"
        return "green"
    if previous == "yellow":
        if ratio >= RED_ON:
            return "red"
        if ratio >= YELLOW_OFF:
            return "yellow"
        return "green"
    if ratio >= RED_ON:
        return "red"
    if ratio >= YELLOW_ON:
        return "yellow"
    return "green"


def section_color(ratio: float, *, in_stop: bool = False) -> str:
    """Color of a point on the path. The same edges as the nose, with no memory."""
    del in_stop
    if ratio >= RED_ON:
        return "red"
    if ratio >= YELLOW_ON:
        return "yellow"
    return "green"


def required_ratio(speed: float, target: float, remaining: float, decel: float) -> float:
    """a_req / a_max. Zero when the speed is already off or the apex is here."""
    if decel < 0.5 or remaining < 2.0 or speed <= target + 1.0:
        return 0.0
    a_req = (speed * speed - target * target) / (2.0 * remaining)
    if a_req <= 0.0:
        return 0.0
    return a_req / decel


def _along_lap(dist: float, origin: float, length: float) -> float:
    """Metres from the car to this lap distance, wrapping once at the start line."""
    delta = float(dist) - float(origin)
    if length > 100.0:
        return delta % length
    return delta


def _path_ahead(book: LineBook, dist_m: float, length_m: float, x: float | None = None, z: float | None = None) -> list[LinePoint]:
    """The next LOOK_M of the saved line, in the order the car will drive it.

    Membership is lap distance, not a slab in front of the bumper. A parallel
    straight on the other side of the circuit can sit in that slab and is not
    this path. The order is along the lap, not the projected forward, so the
    stroke does not jump across the window.
    """
    length = length_m if length_m > 100.0 else book.length_m
    chosen: list[tuple[float, LinePoint]] = []
    for point in stitched_points(book):
        along = _along_lap(point.dist, dist_m, length)
        if 0.0 <= along <= LOOK_M:
            chosen.append((along, point))
    chosen.sort(key=lambda item: item[0])
    # Lap distance can label a point that is not on the continuation, where
    # two passes were blended across a gap. A point farther from the car than
    # the lap distance, or a step that leaps across the circuit, is not this
    # path. The stroke stops there instead of crossing the window.
    kept: list[tuple[float, LinePoint]] = []
    for along, point in chosen:
        if x is not None and z is not None:
            world = math.hypot(point.x - x, point.z - z)
            if world > along + 30.0:
                continue
        if kept:
            previous_along, previous = kept[-1]
            step = math.hypot(point.x - previous.x, point.z - previous.z)
            along_step = max(0.0, along - previous_along)
            if step > max(25.0, along_step * 3.0):
                break
        kept.append((along, point))
    return [point for _along, point in kept]


def lookahead_points(
    book: LineBook | None,
    *,
    x: float,
    z: float,
    heading: tuple[float, float] | None,
    speed: float,
    bind: Bind | None,
    previous: str = "",
    dist_m: float = 0.0,
    length_m: float = 0.0,
) -> tuple[list[DrawPoint], str]:
    """Lane ahead of the car, colored by the live braking distance.

    The apex is ``bind``, the same corner the bar is using. The points are
    the lane. The coloured stroke is a separate decision: it is not drawn
    on a straight. An empty book (the learning lap) draws nothing. Past
    the apex the points are green: the exit is not colored for a distance
    that has just hit zero.
    """
    if book is None or heading is None or not book.turns:
        return [], "green"
    path = _path_ahead(book, dist_m, length_m, x, z)
    if not path:
        return [], "green"
    # A stop the bar can color: a measured apex, or a learning stop whose
    # phase is already brake. Anything else is the straight, drawn green.
    coloring = bind is not None and bind.decel >= 0.5 and (bind.target_mps > 1.0 or bind.phase == "brake")
    unknown = bool(coloring and bind is not None and bind.target_mps <= 1.0 and bind.phase == "brake")
    origin = (x, z)
    drawn: list[DrawPoint] = []
    for point in path:
        forward, lateral = project_point(point.x, point.z, origin, heading)
        # Lane centre is the driven point shifted by the path-lateral back
        # toward the centre line. Half width is the nearest edge. The far
        # curb is not in the telemetry, so the other side is the same
        # distance and is only an approximate lane, not a curb.
        half = abs(point.edge) if abs(point.edge) > 0.5 else 0.0
        centre = -point.lat
        if not coloring or bind is None:
            ratio = 0.0
        else:
            remaining = bind.distance_m - forward
            if unknown:
                # No apex speed yet. Red until this stop is over. Do not invent one.
                ratio = 1.0
            elif remaining < 2.0:
                # At the apex the target has to become the next corner. Until
                # this frame's bind switches, the exit stays green.
                ratio = 0.0
            else:
                ratio = required_ratio(speed, bind.target_mps, remaining, bind.decel)
        drawn.append(DrawPoint(forward, lateral, section_color(ratio), half, centre, point.dist))
    if unknown:
        nose_ratio = 1.0
    elif coloring and bind is not None:
        nose_ratio = required_ratio(speed, bind.target_mps, max(bind.distance_m, 0.0), bind.decel)
    else:
        return drawn, "green"
    # The nose is the car, not the first stored point a few metres ahead.
    color = nose_color(nose_ratio, previous if previous in ("red", "yellow", "green") else "")
    return drawn, color


@dataclass(frozen=True)
class LineView:
    """What the look-ahead window draws. No words.

    ``points`` are the lane. ``show_line`` is the coloured stroke, on only
    for a stop. ``car_lateral`` is how far the car sits left of the saved
    line, in metres. Positive is left.
    """

    points: tuple = ()
    nose: str = "green"
    off: bool = False
    show_line: bool = False
    car_lateral: float = 0.0
    hold_apex: float = -1.0
    closed_apex: float = -1.0


def _time_to_brake_point(bind: Bind, speed: float) -> float | None:
    """Seconds until the brake point of this bind, at the current speed.

    The brake point is the apex distance minus the stopping distance at
    the bind's a_max. Negative means that point is already behind the car.
    """
    if bind.decel < 0.5 or bind.target_mps <= 1.0 or speed < 8.0:
        return None
    stopping = (speed * speed - bind.target_mps * bind.target_mps) / (2.0 * bind.decel)
    return (bind.distance_m - max(0.0, stopping)) / speed


def _turn_for_apex(book: LineBook, apex_m: float) -> TurnPass | None:
    best = None
    best_gap = 1e9
    length = book.length_m
    for turn in book.turns:
        gap = abs(turn.apex_m - apex_m)
        if length > 100.0:
            gap = min(gap, _along_lap(turn.apex_m, apex_m, length), _along_lap(apex_m, turn.apex_m, length))
        if gap < best_gap:
            best_gap = gap
            best = turn
    if best is None or best_gap > 40.0:
        return None
    return best


def _ang_delta(a: float, b: float) -> float:
    return (a - b + math.pi) % (2.0 * math.pi) - math.pi


def _bend_at(rows: list[tuple[float, float, float]], index: int) -> float:
    """Heading change per metre at one sample of (along, x, z)."""
    a, b, c = rows[index - 1], rows[index], rows[index + 1]
    h0 = math.atan2(b[1] - a[1], b[2] - a[2])
    h1 = math.atan2(c[1] - b[1], c[2] - b[2])
    step = max(c[0] - a[0], 1.0)
    return abs(_ang_delta(h1, h0)) / step


def _calm_along(rows: list[tuple[float, float, float]], not_before: float) -> float | None:
    """Metres past the apex where the heading has settled.

    ``not_before`` is the speed minimum after the apex, or the margin.
    The exit is that calm point. It is never the apex, and a bend that is
    still turning does not count.
    """
    calm = 0.0
    for index in range(1, len(rows) - 1):
        along = rows[index][0]
        if _bend_at(rows, index) >= 0.004:
            calm = 0.0
            continue
        if along < not_before:
            continue
        calm += along - rows[index - 1][0]
        if calm >= 18.0:
            return along
    return None


def _stitched_rows(book: LineBook, apex_m: float, length: float) -> list[tuple[float, float, float]]:
    """Saved path after the apex, stopping at the first gap.

    A neighbouring turn on the other side of a missing corner is not this
    bend. The rows are (metres past the apex, x, z).
    """
    raw: list[tuple[float, float, float]] = []
    for point in stitched_points(book):
        along = _along_lap(point.dist, apex_m, length)
        if 0.0 <= along <= 320.0:
            raw.append((along, point.x, point.z))
    raw.sort(key=lambda row: row[0])
    rows: list[tuple[float, float, float]] = []
    for row in raw:
        if rows and row[0] - rows[-1][0] < 6.0:
            continue
        if rows and row[0] - rows[-1][0] > 30.0:
            break
        rows.append(row)
    return rows


def _driven_rows(book: LineBook, apex_m: float, length: float) -> tuple[list[tuple[float, float, float]], float]:
    """This lap, after the apex, and how far along the speed is slowest.

    The buffer is the lap being driven. It is the geometry a saved turn
    does not have yet. The speed minimum is where the stop bottoms out;
    the exit has to be after that, where the speed is coming back.
    """
    rows: list[tuple[float, float, float]] = []
    last = -1.0
    slow_at = 0.0
    slow = None
    for sample in book.buf:
        along = _along_lap(sample.lap_dist_m, apex_m, length)
        if length > 100.0 and along > length * 0.5:
            continue
        if along > 320.0:
            break
        if along < 0.0:
            continue
        if slow is None or sample.speed_mps < slow:
            slow = sample.speed_mps
            slow_at = along
        if along - last < 6.0:
            continue
        rows.append((along, sample.x, sample.z))
        last = along
    return rows, slow_at


_EXIT_CACHE: dict[tuple, float | None] = {}


def _unmatched_exit(book: LineBook, apex_m: float, length: float) -> float | None:
    """Lap distance of the exit, or None while the car is still in the bend."""
    token = (id(book), round(apex_m), len(book.buf) // 12, len(book.turns))
    if token in _EXIT_CACHE:
        return _EXIT_CACHE[token]
    found = _calm_along(_stitched_rows(book, apex_m, length), EXIT_MARGIN_M)
    if found is None:
        rows, slow_at = _driven_rows(book, apex_m, length)
        found = _calm_along(rows, max(EXIT_MARGIN_M, slow_at))
    lap_dist = None
    if found is not None:
        lap_dist = (apex_m + found) % length if length > 100.0 else apex_m + found
    if len(_EXIT_CACHE) > 48:
        _EXIT_CACHE.clear()
    _EXIT_CACHE[token] = lap_dist
    return lap_dist


def _at_least_margin(end_m: float, apex_m: float, length: float) -> float:
    """Push a stored exit that sits on the apex itself out past the margin."""
    if length > 100.0:
        if _along_lap(end_m, apex_m, length) < EXIT_MARGIN_M:
            return (apex_m + EXIT_MARGIN_M) % length
        return end_m
    if end_m < apex_m + EXIT_MARGIN_M:
        return apex_m + EXIT_MARGIN_M
    return end_m


def _exit_of(book: LineBook, apex_m: float, length: float, dist_m: float) -> float:
    """Lap distance where this stop's line may hide. Never the apex itself.

    A saved turn uses its own end. With no turn within range, the exit is
    where the stitched path or this lap straightens after the speed has
    bottomed out. Until that shows up, the exit stays ahead of the car.
    """
    turn = _turn_for_apex(book, apex_m)
    if turn is not None:
        return _at_least_margin(turn.end_m, apex_m, length)
    found = _unmatched_exit(book, apex_m, length)
    if found is not None:
        return found
    passed = _along_lap(dist_m, apex_m, length) if length > 100.0 else dist_m - apex_m
    if length > 100.0 and _EXIT_CAP_M <= passed < length * 0.5:
        return (apex_m + _EXIT_CAP_M) % length
    if length > 100.0:
        return (dist_m + 40.0) % length
    return dist_m + 40.0


def _exit_is_behind(dist_m: float, end_m: float, length: float) -> bool:
    """True once the car has passed the turn's end and not wrapped the lap."""
    if length <= 100.0:
        return dist_m > end_m + 5.0
    to_end = _along_lap(end_m, dist_m, length)
    if to_end <= length * 0.5:
        return False
    return length - to_end < 80.0


def line_show_state(bind: Bind, speed: float, book: LineBook | None, dist_m: float, length_m: float, hold_apex: float, closed_apex: float = -1.0) -> tuple[bool, float, float]:
    """Whether the coloured line is up, and which apex it is held for.

    It turns on 3.0 s before the brake point of the binding stop (the same
    apex, a_max and distance the bar uses). A holdable sweeper has no stop,
    so it stays off.     Once on, it stays until the car passes that turn's
    exit, the next entry. A stop with no saved turn stays up past the
    apex until the bend straightens. It does not flip off when the ratio dips, and it
    does not turn straight back on for the apex it just finished, so the
    threshold cannot chatter.
    """
    length = length_m if length_m > 100.0 else (book.length_m if book is not None else 0.0)
    held = hold_apex
    closed = closed_apex
    if held >= 0.0 and book is not None and book.turns and length > 100.0:
        end = _exit_of(book, held, length, dist_m)
        if _exit_is_behind(dist_m, end, length):
            closed = held
            held = -1.0
    elif held >= 0.0 and (book is None or not book.turns):
        held = -1.0
    if held >= 0.0:
        return True, held, closed
    arrival = _time_to_brake_point(bind, speed)
    same = closed >= 0.0 and abs(bind.apex_m - closed) < 40.0
    if arrival is not None and arrival <= LINE_LEAD_S and bind.apex_m > 0.0 and not same:
        return True, float(bind.apex_m), closed
    return False, -1.0, closed


def _line_at_car(book: LineBook, dist_m: float, length: float, x: float, z: float, heading: tuple[float, float]) -> tuple[float, float, float] | None:
    """Project the saved line at the car's lap distance.

    Returns forward, lateral and the lap distance. Lateral is metres left
    of the car.
    """
    behind = None
    ahead = None
    for point in stitched_points(book):
        along = _along_lap(point.dist, dist_m, length)
        if along <= 25.0:
            if ahead is None or along < ahead[0]:
                ahead = (along, point)
        elif length > 100.0 and length - along <= 20.0:
            back = length - along
            if behind is None or back < behind[0]:
                behind = (back, point)
    if ahead is None and behind is None:
        return None
    if ahead is not None and behind is not None:
        back, a = behind
        fore, b = ahead
        span = back + fore
        share = 0.0 if span <= 1e-3 else back / span
        world_x = a.x + (b.x - a.x) * share
        world_z = a.z + (b.z - a.z) * share
        lat = a.lat + (b.lat - a.lat) * share
        edge = a.edge + (b.edge - a.edge) * share
        dist = dist_m
    else:
        _along, chosen = ahead if ahead is not None else behind
        world_x, world_z, lat, edge = chosen.x, chosen.z, chosen.lat, chosen.edge
        dist = chosen.dist
    forward, lateral = project_point(world_x, world_z, (x, z), heading)
    return forward, lateral, dist


def build_line_view(sample, previous, book, curve, aggression: float, lat_limit_g: float, decel_g: float, previous_color: str, closed_dist=None, committed_m=None, accel_g=None, shown_word: str | None = None, shown_signed: float | None = None, hold_apex: float = -1.0, closed_apex: float = -1.0) -> tuple[LineView, str]:
    """One frame. The corner is the card's corner.

    ``shown_word`` and ``shown_signed`` are the pedal the card is already
    painting this frame. The nose uses those. It does not calculate another.
    """
    from .plan import _not_a_stop, look_bind

    heading = None
    if previous is not None:
        heading = travel_heading(previous.x, previous.z, sample.x, sample.z)
    if heading is None and getattr(sample, "heading", None) is not None:
        angle = float(sample.heading)
        heading = (math.sin(angle), math.cos(angle))
    bind = look_bind(
        speed_mps=sample.speed_mps,
        dist_m=sample.lap_dist_m,
        length_m=sample.track_length_m,
        curve=curve,
        brake=sample.brake,
        aggression=aggression,
        lat_limit_g=lat_limit_g,
        decel_g=decel_g,
        yaw_rate=sample.yaw_rate,
        steer=sample.steering,
        lat_g=sample.lat_g,
        slip=sample.rear_slip,
        closed_dist=closed_dist,
        committed_m=committed_m,
        accel_g=accel_g,
    )
    if bind.target_mps > 1.0 and _not_a_stop(
        sample.speed_mps, bind.target_mps, sample.steering, sample.brake, accel_g, sample.lat_g,
    ):
        # The card has already decided this bend is holdable. The line follows.
        bind = Bind("none", 0.0, 0.0, 0.0)
    length = sample.track_length_m
    if book is None or not getattr(book, "turns", None):
        # Learning lap: arrow only, until a clean shape is stored.
        show, held, closed = False, -1.0, closed_apex
    else:
        show, held, closed = line_show_state(
            bind, sample.speed_mps, book, sample.lap_dist_m, length, hold_apex, closed_apex,
        )
        # The bar is already in the stop. The line stays with that word even
        # if the exit test has let the hold go.
        if shown_word in ("BRAKE", "LIFT") and bind.apex_m > 0.0:
            show = True
            if held < 0.0:
                held = float(bind.apex_m)
    points, ratio_nose = lookahead_points(
        book,
        x=sample.x,
        z=sample.z,
        heading=heading,
        speed=sample.speed_mps,
        bind=bind,
        previous=previous_color,
        dist_m=sample.lap_dist_m,
        length_m=length,
    )
    if shown_word is None:
        nose = ratio_nose if ratio_nose in ("red", "yellow", "green") else "green"
    else:
        nose = nose_from_mark(0.0 if shown_signed is None else shown_signed, shown_word, previous_color)
    car_lateral = 0.0
    if heading is not None and book is not None and book.turns:
        placed = _line_at_car(book, sample.lap_dist_m, length if length > 100 else book.length_m, sample.x, sample.z, heading)
        if placed is not None:
            _forward, line_left, at_dist = placed
            # The line at the car moves to the centre. The chevron keeps the
            # car's offset: positive when the car is left of that line.
            car_lateral = -line_left
            shifted = []
            for point in points:
                shifted.append(DrawPoint(
                    point.forward, point.lateral - line_left, point.color,
                    point.half_width, point.centre, point.dist,
                ))
            start = DrawPoint(2.0, 0.0, nose, 0.0, 0.0, sample.lap_dist_m)
            points = [start] + shifted
    kept = []
    for point in points:
        # Near-plane cut. A point behind the bumper is not drawn; a point
        # beside the window is left for the clipper, not thrown away.
        if point.forward < 1.2:
            continue
        if point.forward < 6.0:
            point = DrawPoint(point.forward, point.lateral, nose, point.half_width, point.centre, point.dist)
        kept.append(point)
    if kept:
        # The segment that leaves the car is the bar's colour, even when the
        # next stored point is already another section.
        first = kept[0]
        kept[0] = DrawPoint(max(first.forward, 2.0), first.lateral, nose, first.half_width, first.centre, first.dist)
    off = chevron_off(sample.lateral_m, sample.track_edge_m)
    return LineView(tuple(kept), nose, off, show, car_lateral, held, closed), nose


def chevron_off(lat: float, edge: float) -> bool:
    """True when the live car is outside the approximate lane."""
    width = abs(edge)
    if width < 0.5:
        return False
    return abs(lat) > width


def _project_screen(forward: float, lateral: float, width: int, height: int, horizon_m: float = LOOK_M) -> tuple[float, float]:
    """Unclipped perspective. Metres-left is screen-left.

    ``horizon_m`` is how far the window looks. A shorter corner uses a
    shorter horizon so the bend fills the glass, and the bumper stays at
    the bottom. Depth is never clamped near zero: that sent a point a few
    metres ahead and a hundred metres aside thousands of pixels off.
    """
    depth = max(float(forward), 1.5)
    span = max(100.0, min(LOOK_M, float(horizon_m) if horizon_m else LOOK_M))
    horizon = height * 0.36
    bottom = height * 0.88
    t = depth / (depth + span * 0.22)
    sy = bottom - (bottom - horizon) * min(t, 1.0)
    pinch = 64.0 / (depth + 14.0)
    sx = width * 0.5 - float(lateral) * pinch * 7.2
    return sx, sy


def screen_point(forward: float, lateral: float, width: int, height: int, horizon_m: float = LOOK_M) -> tuple[float, float]:
    """Unclamped perspective. The car's left is the screen's left.

    Vertices are not pinned to the border here. The window clips the lane
    polygon and the coloured segments to the rectangle.
    """
    return _project_screen(forward, lateral, width, height, horizon_m)

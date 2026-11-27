# Cue logic review

This is why the card has been wrong in a different way every release from v0.2.2 through v0.3.2, and what replaces that pile. It is not a hotfix for one F9 mark.

## What the card is supposed to answer

One question: can the car get down to a safe speed before the bend, using the braking grip we are willing to spend?

If yes, and the wheel is unwinding with grip left, the card is a throttle target. If the car is already using the lateral grip we allowed, the card is STEADY (no more throttle) and says why: `grip` or `slide`. If the car is already sliding, the card is EASE. Nothing else gets a vote.

## How a cue is chosen today

Several mechanisms all run on every frame, and the last one to write the headline wins.

1. **Corners are discovered after the fact.** `estimate_cues` looks at the x/z line already driven. A bend becomes a corner when the chord is tight enough. The saved target speed is `min(speed he was doing, sqrt(lateral limit / curvature))`. The first time the chord is only slightly bent, that target is basically the speed he was carrying, including a speed that already ended in a slide. `merge_cues` used to keep that first target forever.

2. **Nothing mapped.** `reactive_point` invents a corner from steering, from yaw, from "the tires are loaded and he is fast", or from "the brake pedal is down". `_cover_unmapped` throws that away if any saved corner looks like it is still nearby, even when that saved corner's target is the crashing speed.

3. **The zone machine.** Distance to the saved apex versus stopping distance picks cruise, READY, BRAKE, or the throttle phase. Aggression then multiplies the target speed by `sqrt(share)`, so the same corner moves between those zones when the slider moves.

4. **The word lock.** `_present` holds a word for 0.7 s. For a long time FULL was not allowed to become READY or BRAKE, so a straight that had latched FULL drove into the corner still saying FULL. LIFT was not allowed to become BRAKE either.

5. **The rewrite.** `_ensure_target` then paints a throttle word or STEADY on top, unless the headline is on a short protected list. LIFT was not on it. "A bit too fast for a corner 150 m away" became STEADY coast, which is a green "don't brake" on the way into the stop.

6. **Coast, throttle, and ease** each have their own thresholds (steer 0.08 / 0.18 / 0.32, slip 2 / 3.2 / 4 / 4.5, lateral g 0.85 / 1.2 / class limit, yaw 0.45). They are not derived from the same acceleration.

## Root causes, and the laps that show them

**The saved corner speed is the speed he was already in trouble at.** Garage 59 on Fuji, `Fuji_v032_slides.lmurec` / the first half of `Fuji_v032_marks.lmurec`. At 833 m he brakes from 165 km/h with the card on STEADY, turns in at 0.6 lock, and the rear steps out. The corner is stored at about 137 km/h, which is the speed at the apex, not a speed the rest of the corner can hold. At 1378 m READY appears and he brakes, then the card goes STEADY at half lock because the stored target is 154 km/h. At 2027 m the stored target is 142 km/h, the card says STEADY at 1.7 g, and he spins.

**"Tires loaded" is not "too fast".** The second half of `Fuji_v032_marks.lmurec`, mark at 2537 m. v0.3.2's fast-load fallback called BRAKE three times while he held 65–85% throttle, brake at zero, speed climbing through 160–180 km/h. Lateral g was about 1 g. The yaw radius still had margin (the same bend supports well over that speed). He was right to stay on throttle. The same rule is what lit up early, wrong BRAKEs near 2500–2700 m on `Fuji_v029.lmurec` and `Fuji_ELMS23_v025.lmurec`.

**A latched throttle word swallowed the brake.** v0.3.0 made FULL stick on a straight. `_can_cut` did not let FULL become READY or BRAKE, and `_ensure_target` turned LIFT into GENTLE or MORE. `Fuji_v031_garage59.lmurec` (the v0.3.2 "it didn't tell me to brake" lap) shows the card on FULL and STEADY through a 158 km/h stop. The brake zone was computed. The word on the card was not the brake.

**First sight of a corner has no lookahead.** There is no track map. Until the bend is in the driven line, or the car is yawing, the envelope has nothing to brake for. A driver who can see the corner will touch the pedal before we can. Echoing that pedal (`hard_stop`) made the tests look early and also fired in the wrong places. A previous lap, or a reference lap, is the only honest lookahead. This session's Garage 59 car had neither for the corners he crashed in.

## The model

One safe speed at each metre:

```
kappa = curvature of the driven line, or |yaw| / speed if that is tighter
v_safe = sqrt(a_lat_allowed / kappa)
```

`a_lat_allowed` is the class lateral limit times the aggression share. If he was already slower than `v_safe` through that bend, keep the slower speed. If a later pass shows a tighter bend at the same apex, that slower `v_safe` replaces the one we stored. We do not keep the first, too-fast guess.

Whether to brake is the same sum, looking ahead along `v_safe` and, right now, along the live yaw radius:

```
a_required = (v^2 - v_safe^2) / (2 * distance)
```

If the best `a_required` needs the brakes before the reaction lead runs out, the word is READY, then BRAKE, or LIFT when the gap is small. The live radius is not a second policy. It is `v_safe` at distance zero. It fires only when speed is at least 3 m/s over that limit. A sweeper that is loaded but still under the limit is not a brake.

Priority, and only this order:

1. Off track, or rear slip past the slide threshold: EASE.
2. Speed over `v_safe` now or ahead: READY, BRAKE, or LIFT. A throttle word and STEADY cannot cover this. LIFT may become BRAKE immediately.
3. The brake pedal is already down and speed is still above 30 m/s: stay on the stop. Do not show a throttle target over an in-progress stop.
4. Lateral g at the allowed limit, and not over `v_safe`: STEADY, reason `grip`. A slide that is not yet a spin: reason `slide`.
5. Otherwise a throttle target from how far the wheel has unwound and how much lateral grip is left. FULL only when the road ahead does not require a stop and the wheel is straight.

There is no separate "fast and loaded" brake, and no "too fast so coast" on the way into a corner. Needing less speed is a brake. Coast is only "no grip left to add".

## What the code does now

`grip_speed` is the one formula. Path curvature and yaw both feed it. `estimate_cues` stores that speed, and `merge_cues` lets a slower later estimate replace a faster one at the same apex. `speed_over_radius` is the same formula at distance zero and forces BRAKE when it trips, unless the car is already off the road or the rear has let go (that stays EASE). The fast-load trigger and the "too fast → STEADY" coast are gone. The 0.7 s hold still stops the card flickering, but FULL may become READY or BRAKE at once, and LIFT may become BRAKE at once.

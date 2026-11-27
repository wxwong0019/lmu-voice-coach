# Why the v0.3.3 card disagrees with itself

This is the code tagged v0.3.3, read against Anson's Fuji session in the Garage 59 car (`j7g1hh`, aggression 85%). Nothing here is a fix. The six symptoms are not six faults. They are one card drawn from three different decisions.

## How a frame becomes a card

```
telemetry
   │
   ▼
estimate_cues ── one apex, one safe speed, from the tightest chord in that bend
   │
   ▼
zone machine (hud_state)
   distance to that apex, compared with stopping distance
   plus a clock: READY_S = 1.8 s, capped by READY_MAX_S = 3 s
   plus a second brake: live yaw radius, +3 m/s, forces the brake zone
   │
   ├─ zone: cruise | ready | brake | braking | throttle     ← decision A
   │
   ▼
target_brake_pressure
   only if the zone is ready, brake, or braking
   required decel / available decel
   │
   ▼
_ensure_target rewrites the word                              ← decision B
   brake pedal, but only above 30 m/s
   else a hard lateral-g gate (1.32 g at 85%) → STEADY
   else a steer / g / slip ramp → GENTLE, MORE, FULL
   │
   ▼
_attach_pedal smooths the white mark (35% of the gap per frame)  ← decision C
   │
   ▼
_present may keep the previous word for 0.7 s
   and, while it does, put back that word's old mark
```

The word, the zone, and the mark are not views of one number. Each has its own threshold, and the last step can show a word from one frame with a mark from another.

## The questions

**Is there one target pedal?** No. The zone decides READY from distance and a clock. The brake pressure is computed only after that, and only for some zones. The word is then replaced by `_ensure_target`, which does not read that pressure when it is choosing a throttle word. The mark is a smoothed copy, and the 0.7 s hold can freeze an older copy. They disagree because nothing forces them to be the same number.

**Is the decision a state machine with hard edges?** Yes. The edges that matter are:

- 1 m/s under the apex speed: "already slow", so the brake point distance becomes zero
- 2 m/s and 8 m/s: STEADY, LIFT, or BRAKE (`_slow_word`)
- 3 m/s over the live yaw radius: force the brake zone
- 1.32 g: coast, or throttle (`max(0.8, 1.55) * 0.85`)
- 1.8 s: the READY window (`speed * READY_S`)
- 0.7 s: hold the previous word, unless `_can_cut` allows the flip

`_can_cut` lets a throttle word become READY immediately, lets READY become BRAKE immediately, and lets FULL become GENTLE, STEADY, or EASE immediately. The hold does not damp the flips the driver sees. It does the other damage: it keeps a word on screen after the quantity that produced it has already gone back across the line, and it keeps the mark that belonged to the first frame of that word.

**Is braking distance what opens READY?** Only half of it. The brake point is real: stopping distance to the apex speed, plus `0.5 * speed` of lead. READY is then "that point is inside the next 1.8 seconds," with an 8 m floor and a 3 s cap. The 1.8 s does not shrink when the speed gap is tiny. A 1 m/s gap and a 40 m/s gap both open a window of about two seconds, because most of the distance is the lead and the clock, not the slowing he still has to do.

**Is the throttle target the traction circle?** No. `_throttle_ramp` is steer unwind, with a linear fade from lateral g and rear slip. It never reads the brake pedal. The pedal is consulted in one other place: if it is above 25% and speed is above 30 m/s, the word is forced back to a stop. Below 30 m/s that gate is shut, so a car still on the brakes at the hairpin is free to be given MORE. Available longitudinal grip after the cornering g is not computed. The brake he is already using is not subtracted.

**Is 169 km/h at the 2230 m kink a bad radius?** The radius is in the right band, and that is the problem. On lap 1 the path radius through 2302–2337 m is about 130–170 m, which is roughly 159–181 km/h at the full GT3 lateral limit. The stored apex speed is 169 km/h, from the single tightest chord that passed the filters, then multiplied by `sqrt(0.85)` to 156 km/h. He drives the kink at 150–166 km/h. One noisy chord, then the beginner scale, puts the threshold in the middle of the speed he actually uses. A fast kink is where a few metres of chord error is a few km/h, which is the whole margin. A hairpin whose safe speed is 43 km/h does not have this problem.

READY does not check "is this gap worth a warning?" It checks "am I inside the 1.8 s window of whatever brake point that threshold just created?" At 2271 m on lap 1 he is at 159 km/h, the scaled target is 156, the zone machine already considers him slow, and both the recording and a replay of this code still say READY. The mark on that frame is 62% throttle.

## Three flaws

### 1. The card is three decisions, and the last one can show an old one

The zone picks a word. `_ensure_target` may replace it. `_attach_pedal` then eases the mark toward whatever survived, and `_present` may put the previous word back together with the mark from the frame that word started on.

The mark moves 35% of the remaining gap each frame. The word is allowed to jump on the same frame. So the first frames of a new word still wear the previous mark. When the hold keeps that word, it also keeps that first mark.

This is symptom 1. At 3273 m on lap 1 the word is READY while he is on 74% throttle and the mark is still at 43% throttle. At 1150 m on lap 3, just after the mark at 1072 m, READY comes up and the mark is still at 25% throttle, then it jumps to about 40% brake. At 2271 m the word is READY and the mark is at 62% throttle. On a long, real stop (517 m, 2595 m, the 258 km/h approach) the mark does get to the brake side and stays there. The throttle mark is the transition and the hold, not a separate READY design.

The same split is why a word can flip while the mark lags, and why a held READY can outlive the condition that opened it (symptoms 2 and 4, at the moments above).

### 2. READY is a clock in front of a threshold, not "you still need the brakes"

The geometry is one speed per apex, not a speed at every metre. The decision is then a pile of cuts around that one speed, plus a clock.

Being 1 m/s under the apex speed deletes the brake point. Being 2 m/s over it is STEADY, 8 m/s over it is LIFT, beyond that is BRAKE. Independently, the live yaw radius plus 3 m/s forces BRAKE. Independently, the 1.8 s clock opens READY whenever the brake point, including its 0.5 s lead, is inside that window. `_slow_word` and the clock do not share a definition of "a stop is required," so READY is not a promise that BRAKE comes next.

This is symptoms 2, 3, and 4.

- Symptom 2. READY at 1889 m on lap 1 lasts 3.0 s and ends in STEADY, with only a 22% brake mark. READY at 2230 m ends in STEADY. READY at 3044 m and 3254 m ends in LIFT. READY at 1922 m on lap 3 ends in GENTLE. The clock opened. The speed gap at the end of the window was a lift, a coast, or nothing.
- Symptom 3. At the 2230 m kink the 169 km/h figure is a plausible radius, scaled to 156 by the beginner setting, and his speed is the same number. The warning is the clock and the 1 m/s edge, not a corner that was measured wildly tight. At 2271 m he is already classed as slow and the word is still READY.
- Symptom 4. Around 2257–2340 m the same kink is READY, LIFT, STEADY, BRAKE, FULL within about two seconds, on the out lap and again on lap 2. Each word is a different edge (the clock, the 2 m/s gap, the 8 m/s gap, the live radius, the throttle ramp). `_can_cut` lets those edges through. The 0.7 s hold does not require the new word to stay true; it only delays some of the returns.

### 3. Throttle is a separate rule, and it cannot see the brake pedal or the circle

`_throttle_ramp` does not know how much longitudinal grip is left after the lateral g, and it does not know that the brake is already using the tyre. The only time the brake pedal can cancel a throttle word is above 30 m/s. Coast is not "no grip left on the circle." It is `abs(lat g) >= 1.32` or a slip threshold, evaluated again every frame, with no band around it.

This is symptoms 5 and 6.

- Symptom 5. At 2851 m on lap 3, 60 km/h, the brake is still at 72% and lateral g has spiked. 60 km/h is under 30 m/s, so the stop gate is shut and the apex is behind him, so the zone is throttle. The ramp says MORE. He applies about 75%. Slip goes from 5 to past 10, and the card then says EASE. That is the mark at 2870 m. MORE was not a traction-circle answer. It was the throttle rule running because the brake rule had a speed floor.
- Symptom 6. Every lap, around 2830–2876 m, g wanders through 1.32 with the wheel still turned. One side of the line is STEADY. The other side is GENTLE, MORE, or FULL. EASE joins in when yaw or slip crosses its own line. `_can_cut` allows FULL to become any of those at once, so the hold never settles it. The chatter is the hard edge, not a noisy sensor alone.

## What a single plan would be

One signed pedal at every metre, from two inputs that already exist: the curvature of the driven line, and the traction circle at the aggression he chose.

The safe speed is a curve along the lap, smoothed, not the tightest chord kept as one apex speed. At the car, look ahead and take the strongest acceleration that curve still requires, `(v² − v_safe²) / (2 · distance)`. If that number is a deceleration, the target pedal is a brake, clipped by the longitudinal grip left after the current lateral g. If it is nothing, the target pedal is the throttle that same leftover grip will take, and no more. The brake pedal he is already pressing is part of the grip in use, so the target cannot sit on the throttle side while the tyre is still asked to brake.

The white mark is that pedal. Nothing else computes a second one, and nothing eases the mark toward a different word.

The word is only a label for that pedal, with one hysteresis: the pedal has to cross a band and stay there before the label changes. READY means the place where that pedal becomes a brake is still ahead, by a distance, and the pedal there is actually a brake. If he is already under the envelope, the pedal is throttle or coast and the label cannot be READY. There is no 1.8 s window and no 3 s cap.

What that deletes, rather than adds another case beside:

- the zone names, `READY_S`, `READY_MAX_S`, and `_settle_ready`
- `_slow_word`'s private 2 m/s and 8 m/s gaps
- `_ensure_target` rewriting the word after the zone
- `_gas_label` and the 1.32 g coast gate as a second decision
- `speed_over_radius` as a second brake beside the envelope
- the 30 m/s floor on whether the brake pedal counts
- `_attach_pedal` smoothing a mark that the word does not share
- `_present` putting an old mark back under a held word
- one apex speed as the only description of a bend

The curvature measurement, the aggression scale on the circle, and the single pedal bar stay. They are the plan. The rest is the three decisions that let the six symptoms happen at once.

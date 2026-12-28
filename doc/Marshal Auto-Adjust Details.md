# RotorHazard Auto-Adjust Calibration

This is a technical description of the automatic calibration behind the _Auto Adjust_ button on the Marshal page: how EnterAt/ExitAt levels are suggested from a run's RSSI trace (steps 1–10), how Auto Adjust applies and undoes a suggestion, and the separate adaptive calibration. The constants named below are the entries in the `AUTO_CAL` table at the top of `src/server/calibration_analysis.py`.

## What it does

The _Auto Adjust_ button suggests EnterAt and ExitAt levels for one seat's run. It's on the Marshal page, for a saved run, and in the post-race marshal popup on the Run page, for the current race. It works from the RSSI trace of that run: `suggest_for_pilotrun` covers a saved run, and `suggest_for_seat` covers the current race, stopped or still running.

The suggestion comes from replaying the trace through `compute_laps` with many trial threshold pairs and keeping the pair whose laps look like real gate passes. `compute_laps` is the same crossing algorithm the Marshal page uses (`computeLaps` in `marshal.js`). The guiding rule is that leaving out a little good data is better than letting bad data into the analysis.

These inputs come from the race and the server settings:

- race start time
- race time, and whether it's unlimited
- MinLapSec and MinLapBehavior
- MinFirstCrossingSec
- for individual first-to-X races, the lap limit (winning lap count, plus the holeshot unless the format starts on the first lap)

## 1. Early exits

The function returns a reason code instead of a suggestion in these cases:

| Code | When |
|---|---|
| `not_found` | No such run or seat. |
| `pass_peak_only` | The node records only pass peaks, not a full trace. |
| `no_history` | No trace, mismatched data, or fewer than 3 readings inside the race window. |
| `weak_signal` | The trace spans less than `MIN_SPAN` (15) from its lowest to its highest reading. |
| `no_gate_passes` | No steady band was found and the clean-peak fallback (step 8) couldn't help, or no valid pass is left (step 9). |
| `no_clean_exit` | No ExitAt gives a usable set of laps. |

Applying a suggestion (see "Applying a suggestion") adds three more:

| Code | When |
|---|---|
| `not_racing` | The current race is neither running nor stopped. |
| `no_missed_lap` | In a running race, the seat already has a lap for every suggested pass. |
| `nothing_to_undo` | There is no auto adjustment to undo. |

## 2. Race window

Only readings from the race start to the end of the race time are used. For unlimited races, readings run to the end of the recording. Everything before the start, and anything after the race time ends, is discarded before any analysis. The laps after the race time are added once EnterAt/ExitAt are chosen.

## 3. How each trial's laps are cleaned up (`laps_for`)

Every trial EnterAt/ExitAt pair goes through `compute_laps`. Its usual rules apply:

- Passes before MinFirstCrossing are deleted as noise.
- With MinLapBehavior 1 (discard), passes inside the minimum lap time of the last counted pass are deleted as noise.
- With MinLapBehavior 2 (ignore lower peaks), the pass with the higher peak is kept and the other is deleted as noise. The earlier pass is kept when the peaks are equal, or when there was already a crossing after the race time.
- Laps after the race time are marked late.

Then these extra marks are added:

- **Lap limit:** in individual first-to-X races, every crossing after the pilot's last counted lap is marked late.
- **Trailing noise:** crossings after the last real pass, within the last `TRAILING_NOISE_WINDOW_S` (5 s) of the recording, are marked as landing and ignored. A crossing counts as noise here if it is already noise or falls within the minimum lap (at least 5 s) of the one before.
- **Landing (unlimited races only):** trailing laps much shorter (under 0.6×) or much longer (over 2.5×) than the median lap are treated as the landing and ignored.

"After the race" (`_after_race`) covers the late and landing laps above. It also covers a crossing still open when the recording ended, if it is no longer than a gate pass (`MAX_CROSSING_S`, 20 s). These are left out of pass counts and scores.

## 4. Minimum-lap correction

A minimum lap close to or longer than the laps actually flown would class real passes as noise. To catch this, the algorithm first scans EnterAt from the top of the trace down, using a wide provisional ExitAt. It finds the widest run of EnterAt values with a steady crossing count and estimates the typical lap from it. The estimate needs at least 8 crossings, and the lap times must be regular (upper-quartile lap at most 2× the lower-quartile lap).

If the minimum lap (5 s when unset) is longer than 75% of that typical lap, half the typical lap is used in its place for the analysis.

## 5. Band scan (EnterAt)

EnterAt is scanned from just below the top of the trace down to 2 above the minimum (`BAND_MARGIN`). The provisional ExitAt sits 25% of the way from EnterAt down to the trace minimum, so the bumps after a pass stay inside its crossing. A plateau is a run of EnterAt values with a constant pass count and noise count. Noise crossings are those within the minimum lap of the previous pass.

- A trial with an open or overlong crossing (other than after the race) breaks the plateau.
- A single EnterAt with the same passes plus one extra noise crossing doesn't split an otherwise clean plateau.

### Choosing the band

The candidates are plateaus at least 75% as wide as the widest (`WIDE_FRACTION`). Among them, the one with the most passes wins, scanning from the top so a higher band is kept at equal count. A lower band doesn't win if all it adds is either of these:

- **Trailing-only:** in unlimited races, a few extra passes that all come after the higher band's last pass (flying after the race).
- **Messy-only:** extra crossings that all lack a clean peak. A clean peak means that, within 1 s of the crossing, the signal rises only once past halfway from the trace minimum to its peak, or only once past three-quarters of the way. A dip below the level that lasts a single reading doesn't separate two rises.

### Narrow bands

A band narrower than 3, and narrower than 5% of the trace span, is normally rejected. It can still count when all of these hold:

- it is at least 4% of the way from the band down to the trace minimum (`MIN_REGULAR_BAND_FRACTION`)
- its noise crossings are at most 5% of its passes
- its passes come at a regular pace

If no band qualifies, adjacent plateaus with the same total crossings (passes plus noise) are joined, and the highest joined band that is wide enough is used. If none qualifies, the result is `no_gate_passes`, unless step 8 supplies a fixed EnterAt.

### Stepping down below the band

When the strongest passes stand well above the rest, the widest band can hold only those few. The weaker real passes then show up as narrow steps just below it, each adding a pass a few levels lower. When every pass in the chosen band is good, the algorithm walks down those steps one at a time.

- **Good pass:** a clean peak, a crossing of 3 s or less, and no second crossing within 1 s just below the step (not double-peaked).
- **Typical lap:**
  - With two or more band passes, it's the median gap between them.
  - With two band passes, it's halved when a good pass a step adds splits their gap into two near-equal parts (the shorter at least 75% of the longer). That shows the gap was two laps.
  - With a single band pass, it's the median gap between a step's passes, once the step has three.
- **Messy steps:** a step whose only new passes are messy is passed over. Its passes don't count toward taking a step.
- **The walk ends at a step:**
  - with noise other than second bumps
  - whose new passes are closer than 75% of the typical lap (`STEP_SPACING_FRACTION`) to another pass. With a typical lap from the steps, all of the step's passes are checked.
  - whose only new pass is the final crossing within a lap of the end of the recording. This applies only when the recording ends more than 1 s (`EARLY_END_S`) before the race time, or in an unlimited race, since that crossing may be the landing.
- **A step can be taken when:**
  - the walk has added a good pass and there is a typical lap
  - it has no noise and more passes than the band
  - it spans at least 3 EnterAt values (`MIN_BAND`)
  - it gives the same passes at every EnterAt in it
- **Result:** the lowest step that can be taken becomes the band, if it reaches at least half the band's width below it (`STEP_REACH_FRACTION`).

## 6. EnterAt placement

1. Start two-thirds of the way up the band (`BAND_POSITION`).
2. Target a margin below the weakest pass's peak. The margin is the smaller of 10% of that peak and 20% of the way from that peak down to the trace minimum.
3. EnterAt normally stays in the upper half of the band.
4. It may go below the band through EnterAt values whose extra crossings are all doubles or bad peaks:
   - **Doubles:** weaker crossings within `DOUBLE_WINDOW_S` (1 s) of a band pass.
   - **Bad peaks:** crossings that are messy, longer than 3 s, or double-peaked at the target. They're ignored rather than holding EnterAt up, though they may count as laps at the EnterAt chosen.

   In that case it stops at the target, or at the first value that adds a good crossing or noise.
5. EnterAt is the target, kept between that lower limit and the starting point.

**Holeshot step-down:** if the chosen EnterAt has no crossing in the first 20 s, a weak holeshot may sit just below the band. The algorithm looks up to 12 below the band for the first EnterAt that meets all of these conditions:

- it adds exactly one early crossing
- the later passes stay within 1 s of where they were
- it has no unusable crossings
- it scores no worse

If one is found, EnterAt moves there.

**Cutting bad crossings below the band** (`_cut_bad_crossings`) runs after the whole suggestion is found, steps 5–8.

- **Good passes:** each counted pass is good if it has a clean peak, isn't double-peaked and has a crossing of 3 s or less.
- **When it applies:** EnterAt is still above the margin target below the weakest good pass.
- **What it checks:** the crossings that appear just below the band, down to that target.
- **When it cuts:** those crossings are all at least 5 s from every pass, and all messy or longer than 3 s. Each one is cut out of the trace together with the rest of its burst, from 5 s before it to 5 s after, staying clear of the passes. Then the suggestion is found again.
- **When it stops:**
  - EnterAt reaches the target
  - a crossing near a pass appears
  - a new clean, short crossing appears, which could be a real pass
  - after `CUT_ROUNDS` (20) rounds

This keeps bursts of noise that aren't passes from holding EnterAt high. The passes themselves are never cut.

## 7. ExitAt

### Double-peaked passes

Before scoring, the algorithm looks for double-peaked passes. It checks the crossings at EnterAt with ExitAt set at the usual gap, measured from the trace minimum (see Placement below). A pass is double-peaked if it splits into crossings less than `DOUBLE_WINDOW_S` (1 s) apart there.

As long as at least one other pass remains, the crossings of double-peaked passes, and anything within 1 s of them, are left out of the scoring and the clean range. The required pass count drops by one for each. This stops a double-bump holeshot from forcing ExitAt down to the dip between its bumps. The suggested ExitAt still produces those crossings, so with MinLapBehavior 0 the second bump can count as an extra lap.

### Scoring

Every ExitAt from EnterAt − minimum gap down to the trace minimum is tried. Trials that lose passes or have unusable crossings are skipped. The minimum gap is the larger of 3 and 10% of the way from EnterAt to the minimum. Each trial is scored, lower being better:

| Item | Points |
|---|---|
| Each noise crossing | 3 |
| Each open or overlong crossing | 8 |
| Each merged pass (a lap over 1.9× the median) | 6 |
| Each second spent inside counted crossings, including those deleted as noise | 1 |

Laps after the race are first kept, and are left out only if no ExitAt is clean with them.

### The clean range

The lowest-scoring ExitAt is `best_exit`. The clean range is the run of ExitAt values around it with the same structural score (the score without the time term).

### The floor

The floor is the usual low point between passes: the lower-quartile minimum between consecutive passes, needing at least 8 passes. Otherwise it is the trace minimum. This matters on traces whose signal never settles between passes.

### Placement

ExitAt goes just below the top of the clean range: 5% of the way from EnterAt to the minimum below it. It is also kept at least a gap below EnterAt, staying within the clean range. The gap is the larger of:

- 30% of the way from EnterAt to the floor
- 19% of the span from the floor to the top of the trace, capped at 40% of the way from EnterAt to the floor

### Separation from EnterAt

ExitAt must also be at least 10% of EnterAt below EnterAt. The highest value at or below that limit is taken that is either inside the clean range or scores at least as cleanly.

If none exists, a 5% separation is allowed instead, but only when both hold:

- the trace spans at least 30 (`FALLBACK_MIN_SPAN`)
- that ExitAt stays at least 3 above the trace minimum

Otherwise the result is `no_clean_exit`.

## 8. Clean-peak fallback (when no band is found)

When the band scan gives `no_gate_passes`, the algorithm looks for clean peaks. A clean peak is a local maximum above halfway up the trace that falls 20% of the way to the minimum on both sides within 2 s, without rising again by more than 10%.

- The passes are the clean peaks at least 90% of the way from the trace minimum to the median clean peak. At least 8 are needed.
- The minimum lap is corrected from the spacing of those passes, as in step 4.
- Starting at the weakest pass, the algorithm steps down one level at a time. It continues while every crossing added at the new level is a clean peak and lies at least half a typical lap from the crossings already there.
- EnterAt goes just below the weakest peak above that level, by the larger of 2 and 1.5% of the peak.
- That EnterAt and pass count are passed back into steps 5–7 as a fixed band. In this mode a lower ExitAt may lose at most 5% of the passes.

## 9. Valid-pass check

Last, the algorithm checks the counted passes at the suggested EnterAt/ExitAt, leaving out those after the race. A pass is not valid if either of these holds:

- **Double peaks:** it splits into crossings less than 1 s apart at the usual ExitAt gap. That gap is measured from the floor found in step 7.
- **Long crossing:** its crossing lasts longer than `MAX_PASS_CROSSING_S` (3 s). That's far longer than a gate pass, and usually means the drone sat near the gate or the signal stayed high.

If no valid pass is left, the result is `no_gate_passes`. One good pass is enough for a suggestion.

## 10. Result

The result is a dict with these keys:

- `enter_at` and `exit_at`
- `laps`, the laps the suggested pair gives
- `lap_count`
- `band` as [low, high], the steady band used, or the fixed EnterAt for the fallback

The Marshal page and the Run page popup put the suggestion into the EnterAt and ExitAt fields and recalculate the laps there; nothing is saved until _Commit Changes_ (or _Save to Node_ for the node's levels). With no suggestion, they show the message for the reason:

| Reason | Message |
|---|---|
| `no_history` | Auto calibration found no RSSI data for this pilot |
| `pass_peak_only` | Auto calibration needs RSSI data, but this node records only pass peaks |
| `weak_signal` | Auto calibration found the RSSI signal too weak to show gate passes |
| `no_gate_passes` | Auto calibration could not determine valid gate passes in the RSSI data |
| any other | Auto calibration could not determine values |

The suggestion is also available through RHAPI (`db.pilotrun_suggest_calibration`, `race.seat_suggest_calibration`) and the `suggest_calibration` socket event, which replies with `calibration_suggestion`.

## Applying a suggestion (Auto Adjust)

The pages only fill in the fields. Plugins and other clients can also apply a suggestion in one step, through RHAPI (`db.pilotrun_auto_adjust`, `race.seat_auto_adjust`) or the `auto_adjust_laps` socket event. That event replies only to the client that sent it, with `laps_auto_adjusted`.

### Saved run (`auto_adjust_pilotrun`)

- The suggested EnterAt/ExitAt are stored with the run.
- Its laps are replaced by the suggestion's recalculated laps plus the run's existing manual and API laps (`'replace'` mode).
- The run's node also gets the suggested levels, saved to the current profile. If its node index is out of range for the current node count, this is skipped with a warning.
- The rest follows a Marshal page save: a priority message reports the new values, result caches are rebuilt, the levels are re-tuned if adaptive calibration is on, and `Evt.LAPS_RESAVE` is triggered.

### Current race (`auto_adjust_seat`)

- **Running race (`'recover'` mode):** only passes the seat has no lap for are added, with `race.insert_lap`, as recalculated laps; existing laps are kept. These passes are skipped:
  - passes still in progress, or ending within the last `LIVE_SETTLE_S` (3 s) of the history, which are left to the node
  - passes within `HOLESHOT_MATCH_S` (1 s) of an existing lap, deleted or not, since that is the same pass
  - unless MinLapBehavior is 0 (highlight), passes closer than the minimum lap to a counted lap or to another added pass

  With MinLapBehavior 2 (ignore lower peaks), a pass with a higher peak replaces the laps timed by the node that are too close to it, unless the pilot has finished. Undo restores them.

  If no pass is added, nothing is changed and the reason is `no_missed_lap`. Otherwise the result lists the added laps as the Run page numbers them (`-1` for a late lap).
- **Stopped race (`'replace'` mode):** the seat's laps are replaced by the recalculated laps plus its existing manual and API laps.
- In both modes, the node gets the suggested levels, saved to the current profile.

### Setting the node's levels

ExitAt is set first when the new EnterAt is below the node's current ExitAt, so ExitAt stays below EnterAt. If the node is crossing the gate, the levels are set when the crossing ends, waiting at most `MAX_CROSSING_S` (20 s).

### Undo

The previous levels and laps are kept in memory, for each saved run and each seat, until used or the server restarts. Undo is available through RHAPI (`db.pilotrun_auto_adjust_undo`, `race.seat_auto_adjust_undo`) and the `undo_auto_adjust` socket event.

- **Saved run:** the run's previous levels and laps, and the node's previous levels, are put back, with the same follow-up as a save.
- **Current race:** only for the same race (same start time) while it is running or stopped. In `'recover'` mode, the added laps are deleted and laps recorded since are kept. In `'replace'` mode, the previous laps are put back. The node's previous levels are restored in both.

## Logging

- **INFO:** the suggestion, or the reason there is none, with the pilot run named as on the Marshal page. For example: `Calibration suggestion for Qualifying 2 Round 7 Novacore.r1 (1) - R1 5658: EnterAt 150, ExitAt 120, band 53-199, 1 laps`. For the current, unsaved race, the round is shown as `current race`.
- **DEBUG:** a line naming the run (`Auto calibration for …`), then `Auto calibration:` lines for each step:
  - the inputs and the trace range
  - any minimum-lap correction
  - the bands, with passes and noise, and the band chosen
  - each step-down step and why the walk ended
  - EnterAt placement and any bad peaks ignored
  - the ExitAt range, floor, gap and placement
  - the valid-pass check
  - the clean-peak fallback
  - cutting bad crossings

## Separate: `auto_calibrate`

The `auto_calibrate` / `find_best_calibration_values` path (adaptive calibration) doesn't use the suggestion. Before a heat, it copies EnterAt/ExitAt from a previous saved run, in this order:

1. same heat and node
2. same class, pilot and node
3. same pilot and node
4. same node

It skips saved runs that have no counted laps, since their levels didn't produce any. It doesn't analyze RSSI traces.

<br/>

-----------------------------

See Also:  
[doc/User Guide.md](User%20Guide.md#marshal)  
[doc/Tuning Parameters.md](Tuning%20Parameters.md)  
[doc/RHAPI.md](RHAPI.md)

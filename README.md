# Faultline

Checks low-voltage protection coordination in every operating mode of an inverter-dominated or islanded microgrid, and in ship power systems.

[![CI](https://github.com/Guinerve/faultline/actions/workflows/ci.yml/badge.svg)](https://github.com/Guinerve/faultline/actions/workflows/ci.yml) [![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml) [![Status: research prototype](https://img.shields.io/badge/status-research%20prototype-lightgrey.svg)](#limits)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-island-race-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/hero-island-race-light.svg">
  <img alt="Time-current plot for the Narara-like microgrid in island mode. The battery's overload curve ends at 844 A and 2 s. The feeder breaker's trip band at 844 A runs from 13.2 to 19.8 s. The gap between 2 s and 13.2 s is shaded and labelled supply lost." src="assets/hero-island-race-light.svg">
</picture>

*In island mode the battery supplies at most 844 A and shuts down after 2 s. At 844 A the feeder breaker needs 13.2 to 19.8 s, so a fault at any pillar blacks out the whole site. Faultline reports 12 such counterexamples (3ph and LL faults at the three pillars, max and min case). The published case study found the same result by hand ([Brown, CIGRE 2025](https://cse.cigre.org/cse-n039/a-case-study-of-protection-of-an-lv-microgrid)).*

## Why

Inverters do not make fault current the way generators do. Their control software limits it. AEMO gives 1.0 to 1.5 pu for inverter-based resources, against 2 to 3 pu for synchronous machines ([AEMO 2025](https://aemo.com.au/-/media/files/initiatives/engineering-framework/2025/grid-forming-and-grid-following-inverter-fault-current-contribution.pdf)). It also says that "the only proven source of protection quality fault current is from synchronous plant" ([AEMO 2025 ESOO](https://www.aemo.com.au/-/media/files/electricity/nem/planning_and_forecasting/nem_esoo/2025/2025-electricity-statement-of-opportunities.pdf?rev=8746cf0303364c34a31b7c740b6cb275&sc_lang=en)). So breakers that grade well on grid supply can trip late, or not at all, when the site runs as an island, and the battery may shut itself down first. Sites change setting groups to cope. If the change lags the topology, "the present power system configuration does not match what the protection system configuration was designed for" ([PES-PSRC report 114](https://pes-psrc.org/kb/report/114.pdf)). Ships with pulsed loads face the same problem, and NAVSEA engineers call the MVDC protection relay the "missing link" ([Amy and Doerry 2022](http://doerry.org/norbert/papers/20220804%20MVDC%20presentation.pdf)).

A normal protection study draws one set of curves for one mode. Faultline checks every mode, every setting group and every fault in one run, and reports each failure with its evidence.

## What it checks

You describe the network once in YAML. Faultline then solves every combination of operating mode, active setting group (including the wrong one), current case (max and min), fault bus and fault type (3ph, LL, LG). It applies three rules to each fault:

| Rule | Question it answers | Example counterexample (from the examples) |
|---|---|---|
| `selectivity` | Does the downstream device clear, with a margin (0.05 s in the examples), before the upstream device can trip? It compares the slowest downstream time with the fastest upstream time. | Island, LG fault at house 2, 432 A: the MCB may need 12.1 s, but the 100 A fuse may trip from 1.7 s. |
| `sensitivity` | At the min-case current, does some device on each source path surely clear within the limit (5 s in the examples)? | Grid mode, LG fault at the far pillar, min case, 568 A: feeder breaker F1 needs 29.2 to 43.8 s. |
| `source_survival` | Does an inverter with an overload trip stay online until the fault is isolated from it? | Island, 3ph fault at any pillar: the BESS gives 844 A for 2 s, and F1 needs 13.2 to 19.8 s. |
| setting-group sweep | Does each mode still pass if the wrong group is active? | Island mode with the grid group still active: the BESS gives 1043 A for 1 s, and feeder breaker Q2 needs 105 to 157 s. |

Faultline also samples selectivity at currents between the min and max cases. If two bands overlap by less than 0.1 s, it labels the pair `unproven`, because curves cannot decide it; a maker's selectivity table must.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/verdict-matrix-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/verdict-matrix-light.svg">
  <img alt="Two verdict matrices. Narara-like microgrid: in island mode, survival failures at the three pillars NP01, NP_MID and NP_FAR, selectivity failures at house 1, sensitivity failures at house 2. Grid modes: sensitivity failures at the far end and unproven overlaps at house 1. Setting-group mismatch example: every cell passes except island mode with the grid group, which has 6 survival failures at SDB." src="assets/verdict-matrix-light.svg">
</picture>

*Top: the Narara-like microgrid has 78 counterexamples in 144 solved faults: 40 failures, and 38 `unproven` overlaps that need a maker's table. Each cell shows the worst rule at that bus and the number of cases there. Bottom: the setting-group example passes in both modes with the intended groups. It fails only if the island group is not applied after islanding.*

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/pipeline-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/pipeline-light.svg">
  <img alt="Six-step pipeline: network YAML, enumerate modes, groups, cases, buses and fault types, fault solver (144 faults), trip-time intervals, rules (612 checks), counterexamples (78)." src="assets/pipeline-light.svg">
</picture>

**Fault solver.** It is a phasor-domain sequence-network solver, following the IEC 60909 method (voltage factor 1.10 for the max case; 0.95 with hot cables for the min case). Each inverter is a voltage-dependent current source. A fixed-point iteration finds the operating point where each limited inverter carries exactly its limit. If the iteration does not converge, the solver raises an error. It never returns an unconverged result. This is why island faults look so different from grid faults:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/fault-current-by-mode-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/fault-current-by-mode-light.svg">
  <img alt="Dot plot of three-phase fault current at eight buses. Grid-tied values run from 1,274 A to 18,710 A. Islanded, every bus sees 844 A, the BESS current limit." src="assets/fault-current-by-mode-light.svg">
</picture>

*Max-case three-phase faults in the Narara-like model. Grid-tied (BESS off) currents run from 1.3 to 18.7 kA. In island mode the BESS is in current limit for every fault, so every bus sees 844 A (2.0 pu of 422 A).*

**Trip-time intervals.** Each device curve returns an interval `[t_min, t_max]`, not one time. The interval comes from the pickup and time tolerances of the device class. A pair is selective only if the worst case is selective:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/tolerance-intervals-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/tolerance-intervals-light.svg">
  <img alt="Three pairs of trip-time bars on a log time axis. At 844 A the MCB clears by 0.01 s and the fuse cannot trip before 0.094 s: selective. At 432 A the MCB may need 12.1 s and the fuse may trip from 1.7 s: non-selective. At 1462 A the bands are 0.0215 s apart: unproven." src="assets/tolerance-intervals-light.svg">
</picture>

*Three real verdicts from the Narara-like island mode. In the second pair, 432 A lies inside the 63 A Type C MCB's magnetic band (315 to 630 A). There the MCB may trip at once, or only on its thermal element after up to 12.1 s, so its band overlaps the fuse's band.*

**The model.** The full schema is in [docs/model.md](docs/model.md) (schema 0.2; 0.1 files still load and give their 0.1 results). This excerpt from [`examples/narara_like.yaml`](examples/narara_like.yaml) defines the battery, the feeder breaker and island mode:

```yaml
sources:
  - kind: inverter
    id: BESS
    bus: BESS_INV
    control: grid_forming
    control_by_mode: {grid: grid_following}
    rated_a: 422
    current_limit_pu: 2.0
    negative_sequence: {policy: ieee2800, gain: 2.0}
    overload_trip:
      points: [[1.15, 2400], [1.4, 300], [1.78, 20], [2.0, 2.0]]   # [pu, s]

devices:
  - kind: mccb
    id: F1
    branch: F1_A
    end: from
    in_a: 400
    settings:
      grid: {ir_a: 330, tr_s: 3, isd_x: 4.0, tsd_s: 0.2, ii_x: 7.5}

modes:
  - id: island
    sources: [BESS]
    open: [CB9_SW]
    setting_group: grid
```

<details>
<summary>What the model contains</summary>

* **Branches**: cables with positive- and zero-sequence impedance, two-winding transformers with a vector group (the zero-sequence path and the phase shift follow it), and switches.
* **Sources**: a grid equivalent (fault level, X/R), a synchronous genset (X''d), and inverters. An inverter is grid-forming or grid-following, and has a phase-current limit per mode. It has a negative-sequence policy (`suppressed`, `ieee2800` or `aemo`), no zero-sequence current, and an optional overload trip curve such as "844 A for 2 s, then shutdown".
* **Devices**: generic gG fuses (gate-current bands), MCBs (IEC 60898-1 B, C and D bands), and MCCB or ACB electronic LSI(G) trip units with pickup and time tolerances and named setting groups. All curves are generic, from the device classes in public standards. None is a manufacturer's product curve.
* **Modes**: which sources are in service, which switches are open, and which setting group is intended. In schema 0.2 a mode may contain loops (rings, bus-ties, dual-fed load centres).
* **Directional units** (schema 0.2): a trip unit with `directional: forward` trips only when fault current flows from its bus into its branch. The direction comes from the solver's currents.

</details>

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

```sh
git clone https://github.com/Guinerve/faultline
cd faultline
uv sync
uv run faultline check examples/narara_like.yaml
```

`check` prints a ranked table and writes `faultline-report/<name>.faultline.json` and `.md`. The exit code is 0 when every check passes, 1 when there are counterexamples, and 2 when the input is invalid. With `--ignore-mismatch`, the exit code is 0 if the only failures are under a mismatched setting group.

More commands:

```sh
uv run faultline check examples/setting_group_mismatch.yaml   # 6 failures, all under the wrong group
uv run faultline faults examples/radial_hand.yaml --case max   # fault currents per bus, source and device
uv run faultline modes examples/setting_group_mismatch.yaml    # which modes pass
uv run faultline naval examples/naval_type26_proxy.yaml        # generator loss, MIL-STD-1399, AC and DC
uv run faultline dc examples/naval_type26_proxy.yaml           # the DC zone only
```

From Python:

```python
from faultline import load_network, check_network, solve_fault

net = load_network("examples/narara_like.yaml")
report = check_network(net)
report.passing_modes()                      # modes with no failure under their intended group
report.passing_modes(include_mismatch=True) # modes that also pass if the group change fails
r = solve_fault(net, "island", "min", "NP_FAR", "3ph")
r.source_currents["BESS"].saturated, r.device_currents["F1"].max_phase_a
```

## Example output

```
$ uv run faultline check examples/narara_like.yaml --top 6
network: narara-like-lv-microgrid
faults solved: 144, rule checks: 612
counterexamples: 78 (78 under the intended group, 0 only under a mismatched group)
  mode grid (intended group grid): FAIL, 27 failures, 0 more if the wrong group is active
  mode grid_bess_off (intended group grid): FAIL, 27 failures, 0 more if the wrong group is active
  mode island (intended group grid): FAIL, 24 failures, 0 more if the wrong group is active
passing modes: none

#  severity     rule             mode    group  case  fault       I_f (A)  short (s)  witness (current, trip interval in s)
-  -----------  ---------------  ------  -----  ----  ----------  -------  ---------  ----------
1  supply lost  source_survival  island  grid   max   NP_FAR/LL   731      24.5       BESS 844 A survives 2 s; F1 731 A [17.6, 26.4]
2  supply lost  source_survival  island  grid   min   NP_MID/LL   731      24.5       BESS 844 A survives 2 s; F1 731 A [17.6, 26.4]
3  supply lost  source_survival  island  grid   max   NP_MID/LL   731      24.5       BESS 844 A survives 2 s; F1 731 A [17.6, 26.4]
4  supply lost  source_survival  island  grid   min   NP01/LL     731      24.5       BESS 844 A survives 2 s; F1 731 A [17.6, 26.4]
5  supply lost  source_survival  island  grid   max   NP01/LL     731      24.5       BESS 844 A survives 2 s; F1 731 A [17.6, 26.4]
6  supply lost  source_survival  island  grid   max   NP_FAR/3ph  844      17.9       BESS 844 A survives 2 s; F1 844 A [13.2, 19.8]
... 72 more in the JSON and Markdown reports
```

Row 6 reads: in island mode, a three-phase fault at the far pillar draws 844 A from the BESS, which shuts down after 2 s. Feeder breaker F1 needs 13.2 to 19.8 s at that current, so it is at least 11.2 s too slow. `short (s)` is that shortfall measured to F1's slowest edge (19.8 s, minus 2 s, plus the 0.05 s margin). The LL rows rank higher because F1 sees only 731 A and is slower still.

## Validation

Every number below is checked by a test in `tests/`. Details are in [docs/validation.md](docs/validation.md). The last column says how independent each check is.

| Check | Reference | Faultline | Kind |
|---|---|---|---|
| Radial 11 kV / 415 V network, 2 buses x 3 fault types x 2 cases | IEC 60909-style hand calculation, for example 12 757.9 A (3ph, DB, max) | All 12 values match to 0.1 A | independent |
| Narara-like: fault levels | 18.7 kA at the MSB, 1.5 kA at the far pillar | 18 710 A, 1 498 A | calibrated: transformer uk and feeder length were chosen to fit |
| Narara-like: distributor faults in island mode | The BESS shuts down before the 330 A feeder MCCB clears | 12 `supply lost` counterexamples, at exactly the three pillar buses | reproduced; holds for all 15 tested combinations of the assumed MCCB delay and pickup |
| Narara-like: house faults in island mode | Fuses and MCBs clear before the BESS shuts down | No survival failure at any house bus; the 63 A MCB clears 844 A by 0.01 s | reproduced |
| Narara-like: BESS trip boundary | Fault impedance below about 0.27 ohm | 0.270 ohm (min case), 0.312 ohm (max case) | reproduced |
| Narara-like: curve crossing | About 750 A | 748 A nominal, 733 to 759 A across the tolerance band | consistency only: the MCCB delay was fitted to the paper's figure |
| Setting-group mismatch | Synthetic, known answer | Exactly the 6 faults that fail when the island group is not applied | known answer |
| Directional ring A-B-C-D-A | Textbook time grading | Known pass with directional units; the textbook failures without them | known answer |
| Energy magazine | Oriti et al. 2023, Fig. 8, alpha 0.2 to 0.7 | Peak storage power within 7.4 %; non-restored energy within 22 % for alpha 0.3 to 0.7, but 40 % low at 0.2 | partial: the paper does not state its efficiency or initial state |

The Narara model is a reconstruction from the public paper, not the real site's study. The real settings beyond the 330 A pickup are not public.

<details>
<summary>Findings beyond the paper, and what is not yet validated</summary>

Faultline reports failures the paper does not discuss. They follow from the generic worst-case bands and the stated assumptions, so read them as screening results, not claims about the real site.

* A line-to-ground fault at the far house gives 432 A in island mode. That is inside the 63 A Type C MCB's 315 to 630 A magnetic band, so the generic IEC 60898-1 band allows up to 12.1 s.
* With Type B MCBs, the island failures at house buses fall from 9 to 5.
* In both grid modes, the feeder MCCB's short-time pickup (1320 A plus or minus 10 %) sits above the min-case far-pillar currents (1104 A 3ph, 961 A LL, 568 A LG), so the MCCB needs 7.7 to 44 s.
* If the MCB keeps the IEC 60898-1 bound of 0.1 s instead of the paper's nominal 10 ms, Faultline can no longer show the MCB and the fuse selective at 844 A.

Not yet validated: IEC 60909-4 worked examples with motors, gensets or meshed networks; maker selectivity tables (which would decide the `unproven` verdicts); the CIGRE LV benchmark; APV's public sample network; inverter currents against EMT or measured waveforms; the naval layer against a full ship model; the DC layer against EMT or hardware results.

</details>

## Naval layer

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/naval-energy-magazine-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/naval-energy-magazine-light.svg">
  <img alt="Top: 333 kW laser pulses and the smoothed generator power with an energy magazine. Bottom: deviation from the 1 s centred average. Without a magazine it peaks at 156 kW, above the 50 kW limit. With the magazine it peaks at 48 kW. Side table: ramp 313 kVA/s without (limit 300), 247 with; smallest magazine tau 0.64 s, 362 kW, 82 Wh swing." src="assets/naval-energy-magazine-light.svg">
</picture>

*A 100 kW-class laser (333 kW electrical, an assumed wall-plug efficiency of 0.3) on an assumed 1000 kVA supply. Without storage it breaks the deviation and ramp limits. A low-pass energy magazine with a 0.64 s time constant brings both inside, and needs 362 kW but only 82 Wh of energy swing.*

`uv run faultline naval examples/naval_type26_proxy.yaml` runs a Type 26-like plant built only from public figures and labelled assumptions. It is not the Type 26 or the Hunter class, and it uses no program data. The public figures are one 36 MW MT30 and four diesel generators of up to 3 MW (Royal Navy, December 2025). Every other generator and load value is an assumption with a `basis` label. On the real ship the MT30 drives the shafts mechanically; the `ifep_` line-ups add a hypothetical alternator to it. The layer checks generator loss (N-1, N-2), MIL-STD-1399-300 pulse limits, energy-magazine size, protection on a 6.6 kV zonal bus, and a 1000 V DC zone with solid-state breakers. Full details are in [docs/naval.md](docs/naval.md).

<details>
<summary>Generator loss, zonal AC protection and the DC zone</summary>

**Generator loss.** Each line-up is checked for the steady state (is vital load supplied after shedding?) and for the load step on the surviving sets before slow sheds act. Results on the assumed 10.5 MW cruise load list:

| Line-up | N-1 | N-2 |
|---|---|---|
| 4 diesels, electric cruise | pass (sheds 1.6 MW of lower-priority load) | pass |
| 2 diesels, economy cruise | blackout risk: 1725 kW step on one 3 MW set (acceptance 1050 kW) | fail |
| 3 diesels, MT30 on the shafts | pass | blackout risk |
| gas turbine alternator + 1 diesel | blackout risk: losing the GT leaves 5100 kW on one 3 MW set | fail |
| gas turbine alternator + 2 diesels | pass (propulsion limited to 3 MW) | fail |

This is the Type 45 lesson: enough total power, but not enough redundant power in fuel-economy line-ups.

**MIL-STD-1399-300.** The 100 kW-class laser breaks the 50 kW deviation limit (156 kW) and the 30 %/s ramp limit (313 kVA/s against 300). A 50 kW-class laser needs tau 0.19 s, 168 kW and 11 Wh. The 120 Wh of supercapacitor for the 100 kW class compares with 36 kWh of 10C battery, because the battery is sized by power. Two limits could not be confirmed from a primary source, and every report labels them: the 300B ramp and pulse-window limits were not re-read, and the 1 s ramp averaging window is an assumption.

**AC protection on a zonal bus.** The 6.6 kV network has port and starboard switchboards with a bus-tie and two load centres fed from both. It passes in the meshed 4-diesel mode and the radial split mode. It fails once in the hypothetical GT mode. With one diesel on the starboard side, the backfeed through a load centre (192 A) is below the sure pickup of its directional breaker, so the diesel's breaker may trip first. The verdict is conservative, because sequential tripping is not modelled.

**DC zone and the coupling study.** A 1000 V laser zone has a smoothing front end, a storage converter, SSCBs and a fuse. The 63 A fuse below the auxiliary SSCB is not selective: the fuse needs up to 84 us for a bolted fault, and the SSCB can trip from 72 us. The laser pulse cannot trip any device with a 10 % margin, and no fault looks like a pulse. If the magazine's time constant rises from 0 to 1 s, the front end's current rise during a pulse falls from 77 A/ms to 0.3 A/ms, and the AC side becomes compliant. The whole pulse (about 405 A) then moves onto the storage converter's breaker, whose pickup must stay below what that converter can feed into a fault (757 A). A power-scheduled front end does not respond to a DC bus fault at any time constant, so DC-side devices must clear it.

The naval layer is a screening tool: phasor AC, average-value DC, no EMT, public proxies only, and not a class-society approval.

</details>

## Prior art

The closest prior art is **APV** (Automated Protection system Verification) by Mansour, Grillo, Ragaini and Rossi at Politecnico di Milano, with ABB. APV verifies LV selectivity exhaustively over single faults, with timed automata and the UPPAAL model checker. Its 2026 version (Electric Power Systems Research, doi:10.1016/j.epsr.2026.114469) covers multi-source ring networks and directional and zone selectivity. Faultline is not the first exhaustive selectivity checker.

Its narrower claims are: current-limited inverter sources in the loop, a sweep over modes and setting groups including mismatched groups, tolerance bands as intervals, the source-overload race, and open code. The 2026 APV paper supports the inverter point: APV takes each source's short-circuit current from the user, and it leaves distributed generation, breaker failure and failure to trip out of scope. On modes, setting groups and tolerance bands the claim is weaker, because it rests on extracts of that paper that do not mention them. See [docs/prior-art.md](docs/prior-art.md) for what was and was not confirmed.

Faultline also builds on Brown, CIGRE CSE No. 39 (2025), for the Narara case; AEMO, "Grid forming and grid following inverter fault current contribution" (2025), for inverter fault behaviour; IEEE PES-PSRC report 114 for setting-group failure modes; Oriti et al. (2023) for the energy-magazine control; and IEC 60909, IEC 60898-1, IEC 60269-1 and IEC 60947-2 for the calculation method and device classes.

## Limits

* **Phasor domain, steady state.** Inverter fault current often takes 40 to 80 ms to settle (AEMO 2025), and the first cycles can be distorted. Faultline does not model this window. Instantaneous elements act inside it, so treat verdicts that rest on instantaneous trips near an inverter's limit with care.
* **Generic curves.** Bands come from the device classes in standards, and they are wider than a specific product's curve. A pass with generic bands is strong. A fail may disappear with maker data. Energy-based (I^2 t) selectivity is not modelled, so overlaps below 0.1 s are `unproven`, not failed. The generic gG fuse gates are approximations and should be checked against IEC 60269-1.
* **Not a protection study.** Faultline is a screening and verification aid. It does not replace a protection study signed by a qualified engineer, or a class-society approval.
* **Scope.** Meshed modes need schema 0.2. Directions come from an ideal projection on the fault current, not from a relay polarisation model, and sequential tripping in rings is not modelled. There are no distance, differential, zone-selective interlocking, undervoltage or loss-of-mains elements. There is no pre-fault load flow, no IEC 60909 K_T or K_G correction, and no motor contribution. Setting groups switch system-wide. "Every combination" means enumeration of modes, groups, buses, fault types and two current cases, plus sampled currents between them. It is not a proof over continuous fault impedance.
* **Inverter models are simplified.** A grid-following unit's PLL holds its pre-fault angle. In an island with one inverter and a `suppressed` or `aemo` negative-sequence policy, unbalanced faults solve to near-zero current. Read that as "may be undetectable", not as a measured value.

## Project family

Faultline is the first of four related tools. The other three use Faultline's network format or its list of verified modes.

* [hushgrid](https://github.com/Guinerve/hushgrid): dispatches a PV, battery and diesel microgrid, and names the operating mode of each interval, so a dispatcher can be held to modes that Faultline has verified.
* [boardcheck](https://github.com/Guinerve/boardcheck): makes draft design-verification records for LV switchboards, and turns a DXF single-line diagram into a Faultline network file.
* [protected-dispatch](https://github.com/Guinerve/protected-dispatch): joins boardcheck, Faultline and hushgrid. It tests one claim: a dispatcher that goes silent puts the site into an inverter-only island, its weakest protection state.

## Development

```sh
uv sync
uv run ruff check .
uv run pytest -q
uv run --group figures python scripts/make_figures.py   # redraw every figure in assets/
```

The figure script runs the solver, the checker and the naval sizing code, and prints every number it draws. Two runs give identical SVGs.

## Licence

MIT. See [LICENSE](LICENSE).

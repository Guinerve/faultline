# Faultline

Faultline checks LV protection coordination in every operating mode of an inverter-dominated or islanded microgrid. It solves the faults with current-limited inverter models, compares worst-case trip-time bands, and reports each failure as a counterexample with its currents, trip-time intervals, mode and setting group.

Version 0.2. MIT licence. Python 3.11 or later.

Version 0.2 adds meshed (ring and zonal) modes with directional trip units, and a naval layer: generator-loss adequacy, MIL-STD-1399-300 pulse checks, energy-magazine sizing and a DC zone with solid-state breakers. See "Naval layer" below.

## What it does

You describe the network once in YAML: buses, cables, transformers, sources, protective devices and operating modes. Faultline then runs every combination of:

* operating mode (for example grid-tied, islanded, BESS out of service),
* active setting group (the intended one and every other one, so a group change that fails is caught),
* case: max (IEC 60909-style voltage factor 1.10, for ratings) and min (factor 0.95 with hot cables, for sensitivity),
* fault location (every bus) and fault type (three-phase, line-to-line, line-to-ground).

For each fault it applies three rules:

| Rule | Question |
|---|---|
| `selectivity` | Does the downstream device clear before the upstream device can trip, with a margin, using the slowest downstream time and the fastest upstream time? |
| `sensitivity` | At the min-case current, does some device on each source path clear within the limit (default 5 s)? |
| `source_survival` | Does an inverter with an overload trip curve survive until the fault is isolated from it? This is the "source-overload race" in the Narara case below. |

Selectivity is also sampled at currents between the min and max cases. Overlaps below 0.1 s are labelled `unproven`, because time-current curves cannot decide them; a maker's selectivity table must.

## Quick start

```sh
git clone <this repository> faultline && cd faultline
uv sync
uv run faultline check examples/narara_like.yaml
```

`check` prints a ranked table and writes `faultline-report/<name>.faultline.json` and `.md`. The exit code is 0 when every check passes, 1 when there are counterexamples, and 2 when the input is invalid. `--ignore-mismatch` returns 0 if the only failures are under a mismatched setting group.

Two more commands:

```sh
uv run faultline faults examples/radial_hand.yaml --case max   # fault currents per bus, source and device
uv run faultline modes examples/setting_group_mismatch.yaml    # which modes pass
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

`examples/setting_group_mismatch.yaml` has a grid supply, a 500 kVA BESS limited to 1.5 pu, and breakers with a `grid` and an `island` setting group. Both modes pass with their intended group. Faultline finds what happens if the island group is not applied after islanding:

```
$ uv run faultline check examples/setting_group_mismatch.yaml --top 6
network: setting-group-mismatch
faults solved: 36, rule checks: 278
counterexamples: 6 (0 under the intended group, 6 only under a mismatched group)
  mode grid (intended group grid): PASS, 0 failures
  mode island (intended group island): PASS, 0 failures, 6 more if the wrong group is active
passing modes: grid, island

#  severity     rule             mode    group   case  fault    I_f (A)  short (s)  witness (current, trip interval in s)
-  -----------  ---------------  ------  ------  ----  -------  -------  ---------  ----------
1  supply lost  source_survival  island  grid *  min   SDB/3ph  1043     157        BESS 1043 A survives 1 s; Q2 1043 A [105, 157]
2  supply lost  source_survival  island  grid *  max   SDB/3ph  1043     157        BESS 1043 A survives 1 s; Q2 1043 A [105, 157]
3  supply lost  source_survival  island  grid *  min   SDB/LL   1043     157        BESS 1043 A survives 1 s; Q2 1043 A [105, 157]
4  supply lost  source_survival  island  grid *  max   SDB/LL   1043     157        BESS 1043 A survives 1 s; Q2 1043 A [105, 157]
5  supply lost  source_survival  island  grid *  max   SDB/LG   1565     69         BESS 1043 A survives 1 s; Q2 1565 A [46.7, 70]
6  supply lost  source_survival  island  grid *  min   SDB/LG   1565     69         BESS 1043 A survives 1 s; Q2 1565 A [46.7, 70]
* = fails only when a setting group other than the intended one is active
```

Row 1 reads: in island mode with the grid group still active, a three-phase fault at the sub-board draws 1043 A from the BESS. The BESS shuts down after 1 s. Feeder breaker Q2 needs 105 to 157 s at that current, so the whole site loses supply.

## The model in brief

The full schema is in [docs/model.md](docs/model.md) (schema version 0.2; 0.1 files load and give their 0.1 results).

* **Branches**: cables with positive- and zero-sequence impedance, two-winding transformers with a vector group (the zero-sequence path and the phase shift follow it), and switches.
* **Sources**: a grid equivalent (fault level, X/R), a synchronous genset (X''d), and inverters. An inverter is grid-forming or grid-following, has a phase-current limit per mode, a negative-sequence policy (`suppressed`, `ieee2800` or `aemo`), no zero-sequence current, and an optional overload trip curve such as "844 A for 2 s, then shutdown".
* **Devices**: generic gG fuses (gate-current bands), MCBs (IEC 60898-1 B, C and D bands), and MCCB or ACB electronic LSI(G) trip units with pickup and time tolerances and named setting groups. Every curve returns an interval `[t_min, t_max]`. All curves are generic, from public standards' device classes. None is a manufacturer's product curve.
* **Modes**: which sources are in service, which switches are open, and which setting group is intended. In schema 0.2 a mode may contain loops (rings, bus-ties, dual-fed load centres).
* **Directional units** (schema 0.2): a trip unit with `directional: forward` trips only when fault current flows from its bus into its branch. The direction comes from the solver's currents.

The fault solver is a phasor-domain sequence-network solver. Inverters are voltage-dependent current sources. A fixed-point iteration finds the operating point where each limited inverter carries exactly its limit, and the solver raises an error if it does not converge.

## Naval layer (v0.2 and v0.3)

`uv run faultline naval examples/naval_type26_proxy.yaml` runs a Type 26-like plant built only from public figures and labelled assumptions. It is not the Type 26 or the Hunter class, and it uses no program data. The public figures are one 36 MW MT30 and four diesel generators of up to 3 MW (Royal Navy, December 2025). Everything else is an assumption, and every generator and load in the file carries a `basis` label. On the real ship the MT30 drives the shafts mechanically. The `ifep_` line-ups add a hypothetical alternator to it. Full details: [docs/naval.md](docs/naval.md).

**Generator loss (N-1, N-2).** Each line-up is checked for the steady state (is vital load supplied after shedding?) and for the load step on the surviving sets before slow sheds act. Results on the assumed 10.5 MW cruise load list:

| Line-up | N-1 | N-2 |
|---|---|---|
| 4 diesels, electric cruise | pass (sheds 1.6 MW of lower-priority load) | pass |
| 2 diesels, economy cruise | blackout risk: 1725 kW step on one 3 MW set (acceptance 1050 kW) | fail |
| 3 diesels, MT30 on the shafts | pass | blackout risk |
| gas turbine alternator + 1 diesel | blackout risk: losing the GT leaves 5100 kW on one 3 MW set | fail |
| gas turbine alternator + 2 diesels | pass (propulsion limited to 3 MW) | fail |

This is the Type 45 lesson: enough total power, but not enough redundant power in fuel-economy line-ups.

**MIL-STD-1399-300 and the energy magazine.** A 100 kW-class laser (333 kW electrical at an assumed 0.3 wall-plug efficiency, 5 shots of 5 s) on an assumed 1000 kVA supply breaks the +-50 kW pulsed-power deviation limit (156 kW) and the 30 %/s ramp limit (313 kVA/s against 300). With an energy magazine that low-pass filters the AC-side power (the Oriti et al. 2023 control), the smallest compliant time constant is 0.64 s. That needs 362 kW of storage but only 82 Wh of energy swing: about 120 Wh of supercapacitor, or 36 kWh of 10C battery because the battery is sized by power. A 50 kW-class laser needs tau 0.19 s, 168 kW and 11 Wh. Two limits could not be confirmed from a primary source and are labelled in every report: the 300B ramp and pulse-window limits were not re-read, and the 1 s ramp averaging window is an assumption.

**Validation against Oriti et al. 2023** (open access, read in full): on the paper's 15 s profile, Faultline reproduces the deviation check (raw profile 77.9 kW, outside the band; filtered with alpha = pi rad/s, 40.1 kW, inside) and the paper's peak storage power within 7.4 % for alpha 0.2 to 0.7. Non-restored energy agrees within 22 % for alpha 0.3 to 0.7 but is 40 % low at alpha 0.2. The paper does not state its converter efficiency or initial state, so this is a partial validation. See [docs/validation.md](docs/validation.md), section 6.

**AC protection on a zonal bus.** The scenario's 6.6 kV network has port and starboard switchboards with a bus-tie and two load centres fed from both. It passes in the meshed 4-diesel mode and the radial split mode. It fails once in the hypothetical GT mode: with one diesel on the starboard side, the backfeed through a load centre (192 A) is below the sure pickup of its directional breaker, so the diesel's breaker may trip first. The verdict is conservative, because sequential tripping is not modelled.

**DC zone and the coupling study.** A 1000 V laser zone with a smoothing front end, a storage converter, SSCBs and a fuse. Faultline finds that the 63 A fuse below the auxiliary SSCB is not selective (the fuse needs up to 84 us for a bolted fault, and the SSCB can trip from 72 us). The laser pulse cannot trip any device with 10 % margin, and no fault looks like a pulse. The coupling table shows the joint protection and storage-control trade-off. Raising the magazine's time constant from 0 to 1 s cuts the front end's current rise during a pulse from 77 A/ms to 0.3 A/ms and makes the AC side compliant. It also moves the whole pulse (about 405 A) onto the storage converter's breaker, whose pickup must stay below what that converter can feed into a fault (757 A). A power-scheduled front end does not respond to a DC bus fault at any time constant, so DC-side devices must clear it.

The naval layer is a screening tool: phasor AC, average-value DC, no EMT, public proxies only, and not a class-society approval.

## Validation

Details and every number are in [docs/validation.md](docs/validation.md). Each one is checked by a test.

**Hand calculation.** For a radial network (11 kV grid, 1000 kVA Dyn11 transformer, 120 m cable), the solver matches an IEC 60909-style hand calculation for all 12 cases (2 buses, 3 fault types, max and min) to 0.1 A. Example: three-phase at the distribution board, max case, 12 757.9 A. Line-to-ground, min case, 6 407.5 A.

**Narara-like microgrid.** This is a reconstruction of the LV microgrid in Brown, CIGRE Science & Engineering No. 39 (2025), with a 270 kVA BESS that supplies 844 A for 2 s and then shuts down. The transformer impedance and the feeder length were calibrated to the published 18.7 kA and 1.5 kA. Faultline reproduces the paper's island-mode result:

| Published | Faultline |
|---|---|
| Distributor faults: the BESS shuts down before the 330 A feeder MCCB clears. | 12 `supply lost` counterexamples, at exactly the three pillar buses (3ph and LL, both cases). The BESS is limited at 844 A and survives 2 s. The MCCB needs 13.2 to 19.8 s. |
| House faults: fuses and MCBs clear before the BESS shuts down. | No survival failure at any house bus. The 63 A MCB clears 844 A by 0.01 s. |
| The BESS trips if the impedance to the fault is below about 0.27 ohm. | Saturation boundary 0.270 ohm (min case) and 0.312 ohm (max case). |
| The BESS curve crosses the MCCB curve near 750 A. | 748 A nominal, 733 to 759 A across the tolerance band (the MCCB delay was fitted to the paper's figure). |

The distributor result holds for all 15 tested combinations of the assumed MCCB delay and short-time pickup. Faultline also reports failures the paper does not discuss. One example: a line-to-ground fault at the far house gives 432 A in island mode, which is inside the 63 A Type C MCB's 315 to 630 A magnetic band, so the generic IEC 60898-1 band allows up to 12.1 s. With Type B MCBs, the island failures at house buses fall from 9 to 5.

**Setting-group mismatch.** In the example above, both modes pass under their intended groups. Faultline flags exactly the 6 faults that fail when the island group is not applied.

## Limits

* **Phasor domain, steady state.** Inverter fault current often takes 40 to 80 ms to settle (AEMO 2025), and the first cycles can be distorted. Faultline does not model this window. Instantaneous elements act inside it, so treat verdicts that rest on instantaneous trips near an inverter's limit with care.
* **Generic curves.** Bands come from standards' device classes and are wider than a specific product's curve. A pass with generic bands is strong. A fail may disappear with maker data. Energy-based (I^2 t) selectivity is not modelled, so overlaps below 0.1 s are `unproven`, not failed.
* **Not a protection study.** Faultline is a screening and verification aid. It does not replace a protection study signed by a qualified engineer, or a class-society approval.
* **Scope.** Meshed modes need schema 0.2. Directions come from an ideal projection on the fault current, not a relay polarisation model, and sequential tripping in rings is not modelled. There are no distance, differential, zone-selective interlocking, undervoltage or loss-of-mains elements. There is no pre-fault load flow, no IEC 60909 K_T or K_G correction, and no motor contribution. Setting groups switch system-wide. Exhaustiveness means enumeration of modes, groups, buses, fault types and two current cases, plus sampled currents between them. It is not a proof over continuous fault impedance.
* **Inverter models are simplified.** A grid-following unit's PLL holds its pre-fault angle. In an island with one inverter and a `suppressed` or `aemo` negative-sequence policy, unbalanced faults solve to near-zero current. Read that as "may be undetectable", not as a measured value.

## Prior art

The closest prior art is **APV** (Automated Protection system Verification) by Mansour, Grillo, Ragaini and Rossi at Politecnico di Milano with ABB. APV verifies LV selectivity exhaustively over single faults with timed automata and the UPPAAL model checker. Its 2026 version (Electric Power Systems Research, doi:10.1016/j.epsr.2026.114469) covers multi-source ring networks and directional and zone selectivity. Faultline is not the first exhaustive selectivity checker. Its narrower claims are current-limited inverter sources in the loop, a sweep over modes and setting groups including mismatched groups, tolerance bands as intervals, the source-overload race, and open code. These claims rest on APV's abstracts only. See [docs/prior-art.md](docs/prior-art.md) for what was and was not confirmed.

Other sources this work builds on: Brown, CIGRE CSE No. 39 (2025), for the Narara case; AEMO, "Grid forming and grid following inverter fault current contribution" (2025), for inverter fault behaviour; IEEE PES-PSRC report 114 for setting-group failure modes; IEC 60909, IEC 60898-1, IEC 60269-1 and IEC 60947-2 for the calculation method and device classes.

## Development

```sh
uv sync
uv run ruff check .
uv run pytest -q
```

## Licence

MIT. See [LICENSE](LICENSE).

# Validation

This page lists what Faultline v0.1 was checked against, with the numbers it produced. Every number here comes from a test in `tests/`, so `uv run pytest -q` reproduces it. Where a value was chosen to fit a published figure, this page says so: a fitted value is a consistency check, not an independent validation.

## 1. Hand calculation: radial network

File: `examples/radial_hand.yaml`. Tests: `tests/test_fault.py::test_radial_hand_calculation` and `test_radial_device_currents`.

### Network

An 11 kV grid equivalent (250 MVA max, 150 MVA min, X/R 10, no zero-sequence path) feeds a 1000 kVA 11/0.415 kV Dyn11 transformer (uk 5 percent, X/R 6). The LV main switchboard (MSB) feeds a distribution board (DB) through 120 m of 240 mm2 Cu cable: r1 = 0.0754, x1 = 0.0710, r0 = 0.3016, x0 = 0.2840 ohm/km. ACB Q1 sits on the transformer LV side. MCCB Q2 sits at the cable's MSB end.

### Method (IEC 60909 equivalent voltage source, LV side)

All impedances are referred to 415 V. The phase voltage is U/sqrt(3) = 239.60 V.

* Grid: `ZQ = c U^2 / Sk''`. Max case: 1.10 x 0.415^2 / 250 = 0.7578 mohm, split with X/R 10 into 0.075 + j0.754 mohm. Min case (c = 0.95, 150 MVA): 0.109 + j1.085 mohm.
* Transformer: `ZT = uk U^2 / Sn` = 0.05 x 0.415^2 / 1.0 = 8.611 mohm, split with X/R 6 into 1.416 + j8.494 mohm. Dyn: the zero-sequence impedance equals ZT, earthed on the LV side. The grid's zero-sequence impedance does not pass the delta winding.
* Cable (120 m): Z1 = 9.048 + j8.520 mohm at 20 degC. In the min case the resistance is multiplied by 1.24 (hot conductor): 11.220 + j8.520 mohm. Z0 = 36.192 + j34.080 mohm (max) and 44.878 + j34.080 mohm (min).
* Currents: `I3 = c U / (sqrt(3) |Z1|)`, `ILL = sqrt(3) c U / (sqrt(3) |2 Z1|)` (that is `sqrt(3)/2 * I3`), `ILG = 3 c U / (sqrt(3) |2 Z1 + Z0|)`.

| Case | Bus | Z1 (mohm) | abs(2 Z1 + Z0) (mohm) | I3 (A) | ILL (A) | ILG (A) |
|---|---|---|---|---|---|---|
| max | MSB | 1.491 + j9.248 | 27.346 | 28 135.5 | 24 366.0 | 28 913.7 |
| max | DB | 10.539 + j17.768 | 97.700 | 12 757.9 | 11 048.7 | 8 093.0 |
| min | MSB | 1.524 + j9.579 | 28.011 | 23 466.2 | 20 322.3 | 24 378.4 |
| min | DB | 12.744 + j18.099 | 106.573 | 10 282.9 | 8 905.3 | 6 407.5 |

### Result

Faultline's solver reproduces all 12 values to the 0.1 A shown. The test tolerance is 0.01 percent. Two more checks pass:

* Per-device currents: Q2 carries 0 A for an MSB fault, and both Q1 and Q2 carry the full fault current for a DB fault. For an LG fault at DB, Q2's residual current equals the fault current, and the transformer HV side carries no zero-sequence current.
* Phase shift: an LV line-to-line fault gives HV phase currents in the ratio 2 : 1 : 1, as a Dyn transformer should.

The checker finds no failure in this network: `faultline check examples/radial_hand.yaml` exits 0, after 12 faults and 21 rule checks.

This check covers the sequence-network solver with voltage sources only. It does not test the inverter model.

## 2. Narara-like LV microgrid

File: `examples/narara_like.yaml`. Tests: `tests/test_examples.py`.

### Source and what was taken from it

R. Brown, "A Case Study of Protection of an LV Microgrid", CIGRE Science & Engineering No. 39, December 2025 ([link](https://cse.cigre.org/cse-n039/a-case-study-of-protection-of-an-lv-microgrid)). The full article text and Figures 1 and 2 were read.

Taken from the paper:

* A 1000 kVA 11/0.433 kV Dyn11 transformer with an incomer CB9 (1440 A).
* A three-phase fault level of 18.7 kA at the MSB and 1.5 kA at the most distant pillar, grid-tied, with BESS and PV neglected.
* Six outgoing feeders of 240 mm2 Al XLPE four-core cable, each with an MCCB at a 330 A long-time pickup.
* 100 A service fuses and 63 A Type C MCBs inside houses.
* BESS: 270 kVA / 437 kWh, "twice normal current for 2 s", taken as 844 A, and 140 percent for 5 minutes. A fault that would draw more than 844 A makes it shut down.
* BESS breakers CB8 (800 A) and QA101 (1000 A), and a 600 kVA YNd1 BESS transformer (Figure 1).
* The published result: in island mode, house faults are cleared before the BESS shuts down, but distributor faults are not. The BESS curve crosses the feeder MCCB curve at about 750 A. A fault impedance below about 0.27 ohm (230 V / 844 A) makes the BESS trip.

### Calibrated, assumed and modelled

* **Calibrated.** The transformer uk was set to 7.74 percent so that the max-case MSB fault is 18.7 kA. The feeder length was set to 1160 m so that the far-pillar max-case fault is 1.5 kA. The paper does not state its voltage factor. A 7.74 percent uk is high for a 1000 kVA unit, so the real figure probably includes LV connection impedance.
* **Fitted to Figure 2.** The feeder MCCB delay is tr = 3 s. The BESS overload points at 1.15 pu (2400 s) and 1.78 pu (20 s) were read from the figure. The settings of CB9, CB8 and QA101 are approximate.
* **Assumed.** Grid 250 MVA max and 150 MVA min. Cable zero-sequence impedance r0 = 4 r1 and x0 = 4 x1. 30 m service cables of 16 mm2 Cu. BESS transformer uk 4 percent. The BESS is grid-forming with a near-stiff 0.01 pu source in island mode and grid-following in grid mode. Its negative-sequence policy is `ieee2800`, gain 2; the paper does not say. The MCB instantaneous time is the paper's nominal 10 ms; IEC 60898-1 only bounds it at 0.1 s. The fuse uses the generic gG band, not the AS 60269.3.1 zone.
* **Modelled subset.** One feeder with three pillars (NP01, NP_MID, NP_FAR) and two houses: house 1 off NP01 and house 2 off NP_FAR. Each house has a meter board after the fuse and circuits after the MCB.
* **Not studied.** The transformer LV terminals (cleared by the 11 kV fuse and loss-of-mains protection, which v0.1 does not model) and buses inside the BESS enclosure.
* **Modes.** `grid` (grid plus grid-following BESS), `grid_bess_off`, and `island` (CB9 open, grid-forming BESS).

### Calibrated fault levels (max case, `grid_bess_off`)

| Bus | 3ph (A) | LL (A) | LG (A) |
|---|---|---|---|
| MSB | 18 710 | 16 203 | 23 024 |
| NP01 | 11 406 | 9 878 | 8 368 |
| NP_MID | 2 838 | 2 458 | 1 513 |
| NP_FAR | 1 498 | 1 297 | 773 |
| H1_DB | 5 100 | 4 417 | 2 776 |
| H2_DB | 1 274 | 1 104 | 653 |

The 18 710 A and 1 498 A are the two calibration targets, so they validate nothing on their own.

### Reproduced published results

| Published statement | Faultline result | Status |
|---|---|---|
| In island mode the BESS shuts down before the feeder MCCB clears distributor faults. | 12 `source_survival` failures with severity `supply lost`, at exactly NP01, NP_MID and NP_FAR, for 3ph and LL faults in both cases. For a 3ph fault the BESS is current-limited at 844 A and survives 2 s. The feeder MCCB needs 13.2 to 19.8 s at 844 A, so even its fast edge is late. | Reproduced |
| In island mode, house faults are cleared before the BESS shuts down. | No `source_survival` failure at any house bus. For 3ph faults at H1_DB and H2_DB the BESS is limited at 844 A, and the 63 A MCB clears by 0.01 s. | Reproduced |
| The BESS trips if the impedance to the fault is below about 0.27 ohm (230 V / 844 A). | For an island 3ph fault at the MSB with added fault resistance, the BESS saturates below a total impedance of 0.2697 ohm in the min case (c = 0.95) and 0.3123 ohm in the max case (c = 1.10). | Reproduced (min case matches) |
| The BESS curve crosses the 330 A MCCB curve at about 750 A. | Nominal crossing 748 A. Across the MCCB tolerance band, 733 to 759 A. | Consistent, but tr = 3 s was fitted to the figure |
| Type B MCBs can improve selectivity. | With Type B instead of Type C MCBs, island failures at house buses fall from 9 to 5, and none of the remaining 5 involves the house-2 MCB. | Consistent |

The distributor result does not depend on the fitted MCCB settings. For every tr in {1, 2, 3, 5, 10} s and every short-time pickup in {3, 4, 6} x Ir, the island 3ph survival failures stay at exactly the three pillars (`test_island_result_is_robust_to_assumed_mccb_settings`, 15 combinations). The reason: at 844 A the MCCB trips only on its long-time element, and the slowest edge of that element exceeds 2 s whenever tr is above about 0.3 s.

### Findings beyond the paper

The paper does not report these. They follow from the generic worst-case bands and from the assumptions above, so read them as screening results, not claims about the real site.

Island mode, 24 counterexamples in total:

* 12 `supply lost` (above).
* 5 `uncleared` at the min-case current. LG faults at NP_FAR (502 A) and NP_MID (865 A), and an LL fault at NP_FAR (657 A), leave the feeder MCCB at 12.6 to 55.9 s. The BESS is not limited at those currents, so it does not shut down. At house 2, an LG fault gives 432 A, which lies inside the 63 A Type C MCB's magnetic band (315 to 630 A). Under IEC 60898-1 the MCB need not trip magnetically there, so its slowest time is 12.1 s.
* 5 `non-selective`. The same house-2 LG and LL currents put the MCB and the 100 A fuse in overlapping bands. At house 1, an LG fault of 1359 A lets the fuse take up to 0.132 s, while the feeder MCCB's short-time element can trip from 0.16 s.
* 2 `unproven`. The MCB and the fuse at 1.36 to 1.46 kA overlap below 0.1 s, where curves cannot decide.

Grid modes, 27 counterexamples each:

* 6 `uncleared`. The feeder MCCB's short-time pickup (1320 A plus or minus 10 percent) sits above the min-case far-pillar currents (1104 A 3ph, 961 A LL, 568 A LG). The MCCB then needs 7.7 to 44 s, more than the 5 s limit.
* 3 `non-selective` (fuse against MCCB short time at 1.27 kA, and MCB against fuse at house 2 LG).
* 18 `unproven` (fuse, MCB and MCCB instantaneous elements overlap below 0.1 s at 1.1 to 5.1 kA). The paper itself describes grid-mode grading as "generally good, but not perfect".

One test shows why tolerance bands matter. If the MCB keeps the IEC 60898-1 bound of 0.1 s instead of the paper's nominal 10 ms, Faultline can no longer show the MCB and the fuse selective at 844 A in island mode (`test_iec_mcb_bound_creates_fuse_overlap_at_844_a`).

### What this does not show

* The real Narara settings beyond the 330 A pickup are not public. This is a reconstruction.
* Faultline's 844 A is a steady-state phasor value. The paper's BESS response depends on pre-fault loading, and real inverter current takes 40 to 80 ms to settle (AEMO 2025). Neither is modelled.

## 3. Setting-group mismatch

File: `examples/setting_group_mismatch.yaml`. Tests: `tests/test_check.py::test_mismatch_counterexamples_and_passing_modes`, `tests/test_examples.py::test_mismatch_example_flags_only_the_unapplied_island_group`.

A synthetic site: a 1500 kVA grid supply, a 500 kVA grid-forming BESS limited to 1.5 pu (1043 A) that shuts down after 1 s at that current, a feeder ACB Q2 to a sub-board, and an outgoing MCCB Q3. Q2 and the BESS breaker QB each have a `grid` group and an `island` group. The island group has a low short-time pickup: Q2 trips at 945 A plus or minus 10 percent after 0.2 s.

| Mode | Active group | Failures |
|---|---|---|
| grid | grid (intended) | 0 |
| grid | island | 0 |
| island | island (intended) | 0 |
| island | grid (not applied after islanding) | 6 |

The 6 failures are `source_survival`, severity `supply lost`, for 3ph, LL and LG faults at the sub-board in both cases. Witness: the BESS carries 1043 A and shuts down after 1.0 s. Q2, still on its grid group (short-time pickup 5040 A), sees 1043 A and trips on its long-time element only after 105 to 157 s. `report.passing_modes()` returns `["grid", "island"]`. `report.passing_modes(include_mismatch=True)` returns `["grid"]`, because island mode is protected only if the group change succeeds.

## 4. Solver and curve checks

* **Inverter limit.** In every island fault in the Narara model (6 buses, 3 fault types, 2 cases), the BESS's largest phase current, measured in its own frame behind the YNd1 transformer, stays at or below 844 A. A current-limited BESS sits exactly at 844 A, and its prospective current exceeds 844 A.
* **Unlimited grid-forming unit.** Behind a 1 ohm fault resistance, the unit stays unlimited, and its current matches c U / (sqrt(3) x 1 ohm) within 2 percent.
* **Negative sequence.** `ieee2800`: I2 leads V2 by 90.000 degrees, with magnitude `gain x abs(V2) x rated` while the unit is below its limit. `aemo` with ratio 0.4: abs(I2)/abs(I1) = 0.4000. `suppressed`: I2 = 0. In a one-inverter island, `suppressed` and `aemo` give near-zero LL fault current, because the fault forces abs(I2) = abs(I1). `ieee2800` gives more than 500 A.
* **Convergence.** With the iteration limit set to 1, the solver raises `ConvergenceError`. It never returns an unconverged result.
* **Curves.** MCB thermal edges pass through the IEC 60898-1 conventional points (1.13 In, 1.45 In at 1 h, and 2.55 In at 1 s and at 60 or 120 s). Magnetic bands are B 3 to 5, C 5 to 10 and D 10 to 20 In. The fuse band passes through its gate currents. Every curve gives `t_min <= t_max`, and both edges are non-increasing in current over 5 A to 50 kA.
* **Between the cases.** A synthetic MCB under an MCCB passes at both the min-case and max-case currents but overlaps at about 315 to 630 A. The checker reports it with case `between`.

## Not yet validated

* IEC 60909-4 or ETAP worked examples with motors, gensets or meshed networks.
* Maker selectivity tables (for example the "T" entries in Schneider LVPED318033EN). The `unproven` verdicts are the place where these tables should decide.
* The CIGRE LV benchmark with its published protection settings.
* A verdict-by-verdict comparison with APV's public sample network.
* Inverter fault currents against measured or EMT waveforms.

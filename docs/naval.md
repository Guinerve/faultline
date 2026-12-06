# Naval layer (v0.2 AC scenario, v0.3 DC zone)

This document covers `faultline naval`, `faultline dc`, the packages `faultline.naval` and `faultline.dc`, and the example `examples/naval_type26_proxy.yaml`.

## Read this first

* **Public proxies only.** Every number in the example is either a public figure, with its reference in the file's `references` block, or a labelled assumption. Each generator, load and pulse load must carry a `basis` string, and the loader rejects one without it.
* **Not the Type 26, not the Hunter class.** The example is "Type 26-like". It uses the public Royal Navy figures for the plant (one 36 MW MT30, four diesel generators of up to 3 MW each). Everything else (bus voltage, load list, protection settings, laser duty cycle, DC zone) is an assumption. No classified or program data is used. The research notes found no public Hunter electrical data.
* **CODLOG versus the alternator variant.** On the real Type 26 the MT30 drives the shafts mechanically. The line-ups named `ifep_` add an alternator to the MT30. That is a hypothetical integrated-electric variant, included because the build brief asks for a 36 MW gas turbine alternator and because it shows the Type 45 failure pattern. The `codlog_` and `cruise_` line-ups use the diesel generators only.
* **Modelling level.** AC: phasor-domain fault currents (the v0.1 solver) and a load-list balance. DC: average-value converter and network models. No EMT, no switching detail, no governor or AVR dynamics.
* **Not an approval.** Nothing here is a class-society approval, a MIL-STD compliance certificate or a signed protection study.

## Running it

```sh
uv run faultline naval examples/naval_type26_proxy.yaml            # everything
uv run faultline naval examples/naval_type26_proxy.yaml --no-dc    # skip the DC zone
uv run faultline dc examples/naval_type26_proxy.yaml               # only the DC zone
```

`naval` prints a report and writes `faultline-report/<name>.naval.json` and `.md`. Exit code 0 means every check passed, 1 means there are findings, 2 means the input is invalid.

```python
from faultline.naval import load_scenario, run_scenario
rep = run_scenario(load_scenario("examples/naval_type26_proxy.yaml"))
rep.adequacy, rep.magazines, rep.ac, rep.dc, rep.coupling
```

## 1. Generator-loss adequacy (N-1, N-2)

Module `faultline.naval.adequacy`. For each line-up and each loss of 1 or 2 online generators:

* **Steady state.** Loads are supplied in priority order: vital, then semi-vital, then non-vital, each class in file order. A converter-fed load with `min_kw` (propulsion) is power-limited instead of shed. A load that does not fit is shed. If the vital load does not fit, the verdict is `vital unsupplied`.
* **Transient.** The lost sets' share of the load moves to the survivors at once. Online sets share load in proportion to rating. Within `step_window_s` (0.5 s) only loads with `shed_time_s` inside the window can be cut. The power management system may cut them to `min_kw` and give back what the survivors can take. All slower loads stay connected. The verdict is `blackout risk` if the load step exceeds the survivors' summed `step_pu x rating`, or the connected load exceeds `short_overload_pu x rating`. This is the Type 45 pattern: a gas turbine trip moves the load onto small diesel sets, which then trip ([Navy Lookout on the Type 45 PIP]; House of Commons Defence Committee, 2016).
* **Not modelled.** Frequency nadir, governor and AVR response, motor re-acceleration, storage ride-through. `step_pu` and `short_overload_pu` are generator parameters you set and label.

Results for the example (assumed load list, total vital load 3.0 MW):

| Line-up | Online | Demand | N-1 | N-2 |
|---|---|---|---|---|
| `cruise_4dg` | 4 x 3 MW DG | 10.5 MW | pass (sheds 0.7 MW semi-vital, 0.9 MW non-vital) | pass |
| `cruise_2dg_economy` | 2 DG | 5.55 MW | **fail**: blackout risk, 1725 kW step against 1050 kW acceptance | fail |
| `codlog_sprint_3dg` | 3 DG, MT30 on the shafts | 5.5 MW | pass | **fail**: blackout risk on any double loss |
| `codlog_sprint_2dg` | 2 DG, MT30 on the shafts | 5.5 MW | **fail**: blackout risk, 2350 kW step | fail |
| `ifep_gta_1dg` | GTA + 1 DG | 29.5 MW | **fail**: losing the GTA puts 5100 kW on one 3 MW set (limit 3300 kW) | fail |
| `ifep_gta_2dg` | GTA + 2 DG | 29.5 MW | pass: vital held, propulsion limited to 3 MW, 22.4 MW semi-vital shed or limited | fail |

The pattern is the Type 45 lesson in numbers: the plant has enough total power, but a fuel-economy line-up with two sets, or a big gas turbine with one small diesel, cannot survive a single generator loss without fast load shedding of more than the converter-fed loads.

## 2. MIL-STD-1399-300 pulse and ramp compliance

Module `faultline.naval.pulse`. The limits and their status are in `LIMIT_SOURCES`, copied into every JSON report:

| Limit | Value used | Source | Status |
|---|---|---|---|
| Pulse window | longer than 1 cycle, shorter than 10 s | MIL-STD-1399-300B, as quoted in the research notes | **Not re-read in this build.** The mirror was behind a bot check. |
| Pulse magnitude | average power in the pulse minus average power over the same span before it | MIL-STD-1399-300B, as above | Not re-read |
| Ramp | average of 30 % of source kVA rating per second | MIL-STD-1399-300B, as above | Not re-read |
| Ramp averaging window | 1 s | none | **Assumption.** The sources held do not state the window. |
| Pulsed-power deviation | within +-50 kW of the centred 1 s rolling average | MIL-STD-1399-300 Part 1 (2018), quoted by Oriti et al. 2023 | Secondary: read in a peer-reviewed paper, not in the standard |
| Applicability | loads above 100 kW and below 2 MW peak | as above | Secondary |
| Infrequent pulse | no more than once every 120 s | as above | Secondary |

The check classifies each excursion of a pulse load (`sub-cycle`, `pulse`, `load change`) and checks the source-side power against the deviation limit (where it applies) and the ramp limit. The ramp base is `pulse.supply_kva`, the rating of the supply that feeds the pulse load. In the example that is an assumed 1000 kVA, 450 V ship-service supply (the PMS 320 roadmap aims the first energy magazine at a 450 VAC interface). Against the whole 12 MW diesel plant the 30 %/s ramp limit (about 4.5 MVA/s) is far from binding for a laser. The deviation limit is the binding one.

Results for the example (5 shots of 5 s, 5 s apart, standby 20 kW, wall-plug efficiency 0.3 assumed):

| Load | Peak | Without magazine | With magazine (smallest compliant tau) |
|---|---|---|---|
| 50 kW-class laser | 167 kW | deviation 73.2 kW: **fail**; ramp 147 kVA/s: pass | tau 0.186 s; deviation 47.9 kW, ramp 146 kVA/s: pass |
| 100 kW-class laser | 333 kW | deviation 156.4 kW: **fail**; ramp 313 kVA/s against 300: **fail** | tau 0.643 s; deviation 47.8 kW, ramp 247 kVA/s: pass |

## 3. Energy-magazine sizing

The controller is the one in Oriti et al. 2023: the AC side draws a first-order low-pass filtered copy of the pulse-load power, `P_source = alpha / (s + alpha) P_load`, and the storage supplies the rest. `size_magazine` searches tau = 1/alpha on a log grid and keeps the smallest compliant tau, because a smaller tau needs less storage. It reports:

* storage power (peak at the storage terminals, after a one-way efficiency of 0.95, plus 10 % margin);
* energy swing (largest excursion of the cumulative storage energy);
* supercapacitor energy installed (swing / 0.75, because a supercapacitor between V and V/2 gives 75 % of its energy, plus margin);
* battery energy (the larger of swing / 0.6 usable and power / 10C, plus margin);
* energy left unrestored per profile by losses, and how many profiles that allows before a recharge if the controller has no state-of-charge term.

| Load | tau | Storage power | Swing | Supercapacitor | Battery | Unrestored per profile |
|---|---|---|---|---|---|---|
| 50 kW-class | 0.186 s | 168 kW | 11 Wh | 16 Wh | 16.8 kWh (set by 10C) | 3.9 Wh |
| 100 kW-class | 0.643 s | 362 kW | 82 Wh | 120 Wh | 36.2 kWh (set by 10C) | 28.7 Wh |

The energy needed is tiny. The power is not. A battery sized for 10C is set by power, which is why the NAVSEA EM-L Mk 2 used batteries plus capacitors. The validation against Oriti et al. is in [validation.md](validation.md), section 5.

## 4. AC protection on a zonal bus

The example's `network` is a schema 0.2 Faultline network at 6.6 kV (assumed). Port and starboard switchboards are joined by a bus-tie. Two load centres are each fed from both switchboards (two-sided supply of vital loads, as in zonal designs). Generator breakers (0.9 s), bus-tie (0.5 s), switchboard feeder breakers (0.25 s) and directional receiving-end breakers at the load centres (0.1 s, looking back into the feeder) use Faultline's generic LSI unit as a stand-in for MV relays. Earth faults are not checked (high-resistance earthing assumed).

Results (`fault_types: [3ph, LL]`, 48 faults, 510 rule checks):

| Mode | Topology | Result |
|---|---|---|
| `cruise_4dg_ring` | all ties closed, meshed | pass |
| `cruise_4dg_split` | tie and starboard feeds open, radial | pass |
| `ifep_gta_2dg_ring` | GTA + DG1 + DG3, meshed | **1 failure** |

The failure: a minimum-case line-to-line fault at the port switchboard. With only DG3 on the starboard board, the backfeed through the forward load centre is 192 A. That is below the sure pickup of the directional breaker QL_FWD_P (200 A with 10 % tolerance). On that path nothing is sure to trip, and DG3's breaker can trip from 0.72 s. The verdict is conservative: Faultline does not re-solve after the bus-tie opens at about 0.6 s, when the backfeed would rise. It is still a real setting question for a one-diesel-per-side line-up.

An earlier draft had receiving-end pickups of 600 A. The checker then found the same problem in every meshed mode. That is the kind of finding the meshed checker exists for.

## 5. DC zone (v0.3)

Module `faultline.dc`. A DC zone has buses with capacitance, cables and links with loop R and L, converters, constant-power loads with optional pulse profiles, SSCBs and DC fuses.

### Model

* **Converters.** `role: voltage` regulates its bus through a droop resistance, with a current limit and a first-order current loop. `role: smoothing` is an energy-magazine front end: its power reference is a low-pass filtered copy of the power on its `measure` branches. Both block for good if their bus stays below `uv_block_pu` for `uv_block_ms`. That is converter self-protection, the basis of breakerless schemes. DNV requires converters that supply a DC bus to withstand a busbar short circuit.
* **Network.** Bus voltages and cable currents are integrated with a fixed step of 2 us for 25 ms after a fault (symplectic, implicit in each branch's resistance and in the fault conductance). Bus voltages are clamped at zero, as converter freewheel diodes would clamp them. A quasi-static DC load flow on a 5 ms grid gives the slow envelope of a pulse profile.
* **Devices.** An SSCB has an overcurrent element (threshold and detection time, each with a tolerance), an optional di/dt element (rate over a window), an interruption time and an optional direction. A DC fuse has melting and clearing I2t with a tolerance. Each device's `[t_min, t_max]` is read from the intact trace, as in the AC checker. Devices do not open in the simulation.
* **Cases.** `max`: a bolted fault (1 mOhm). `min`: a high-resistance fault (0.5 Ohm, an assumption).

### Rules

| Rule | Question |
|---|---|
| `dc_selectivity` | On each converter's path to the fault, does the downstream device clear before the upstream one can trip? Labelled `downstream` (fault on an outgoing circuit) or `upstream` (path crosses a bus-tie), after the DNV wording "short circuit protection with both downstream and upstream selectivity" for DC main busbars (DNV Pt.4 Ch.8, read from an unofficial mirror). |
| `dc_sensitivity` | Is every converter's contribution interrupted within `max_clearing_ms`, by a device or by the converter blocking? |
| `converter_block` | Does a converter block on under-voltage before the fault is isolated from it, taking its supply away from the healthy zone? |
| `pulse_false_trip` | Can a legitimate pulse trip any device, with 10 % margin on thresholds? Overcurrent uses the fast window and the quasi-static envelope. di/dt uses the fast window. Fuses are checked against their rating times a cyclic-duty factor. |
| `discrimination` | Does the device that must clear each fault see a sustained current, or a peak di/dt, outside the pulse envelope? If neither, "a fault looks like a pulse". |

### Example zone and results

A 1000 V zone (NAVSEA lists 1000 VDC among energy-magazine outputs): a smoothing front end (VSI, 450 A, 1.1 pu limit), a voltage-regulating storage converter (ESS, 500 A, 1.5 pu), a main bus, a laser feeder (333 kW pulses with a 3.3 ms soft start), and an auxiliary board with a 63 A fuse below it. All values are assumptions.

* 8 fault simulations, 1 pulse profile, 2 findings, both the same issue: **the 63 A fuse below the auxiliary SSCB is not selective.** For a bolted fault at the fuse's bus the fuse clears by 84 us, but Q_AUX (400 A, 10 us detection) can trip from 72 us. For the high-resistance fault the fuse needs up to 0.84 ms and Q_AUX can trip from 148 us. A tested fix (in the tests) is to give Q_AUX a 1.2 ms delay and Q_ESS a 3 ms delay.
* The laser feeder SSCB is selective and pulse-safe: the pulse peaks at 359 A and 0.18 A/us; the weakest fault it must clear gives 888 A sustained and 7.7 A/us.
* No pulse can trip any device with 10 % margin. No fault looks like a pulse.

The tests also cover the failing cases: an overcurrent pickup set just above the pulse (false trip), a di/dt pickup at the soft-start rate ("a pulse looks like a fault"), a 10 Ohm main-bus fault with a faster soft start ("a fault looks like a pulse" at the ESS breaker, and nothing clears), a slow feeder breaker that lets the converters block first, and a bus-tie slower than the source breaker on the healthy side (upstream selectivity).

## 6. Coupling: magazine smoothing against protection and MIL-STD-1399

The joint protection and storage-control study ("Directions" item 3 in the design report). For each smoothing time constant in `study.smoothing_sweep_s` the laser pulses fire and, separately, a 0.5 Ohm fault is applied to the main DC bus. The table is the example's output:

| tau (s) | Storage peak, quasi-static (kW) | Front-end peak slope (kW/s) | MIL-STD deviation (kW) | MIL-STD ramp | Front-end di/dt in the pulse (A/ms) | Q_ESS pulse peak (A) |
|---|---|---|---|---|---|---|
| 0 | 0 | 62600 | 155.7 | fail | 77.4 | 225 |
| 0.01 | 190 | 24631 | 153.3 | fail | 20.6 | 383 |
| 0.05 | 283 | 5957 | 140.9 | fail | 5.5 | 400 |
| 0.32 | 308 | 970 | 77.6 | pass | 0.93 | 404 |
| 1.0 | 311 | 312 | 33.6 | pass | 0.30 | 405 |

For the main-bus fault, Q_ESS sees 757 A sustained and 18.9 A/us at every tau, and trips by 1.56 ms. The front end's current does not rise at all.

What it shows:

1. **Smoothing is what makes the AC side compliant.** At tau 0.32 s and below, the front end passes enough of the laser's step to the ship's AC supply to break the deviation limit; at 0.05 s and below it also breaks the ramp limit. (The `size_magazine` search on the 5-shot profile puts the threshold at 0.643 s.) The 62600 kW/s figure at tau 0 is set by the 5 ms quasi-static grid; the real slope there is limited by the front end's current loop.
2. **Smoothing cuts the di/dt that upstream protection sees by more than 250 times** (77 A/ms to 0.3 A/ms at the front end). Any current-rise element on the front end's AC feeder sees a slow ramp instead of a step.
3. **The same smoothing moves the pulse onto the storage path.** The storage breaker Q_ESS sees 225 A at tau 0 (only the edge, while the front end's 2 ms current loop catches up) and about 405 A from tau 0.05 s up. Its pickup (600 A, 5 % tolerance, 10 % margin) still clears the pulse, and stays below the 757 A the storage converter feeds into a fault. That window is set by the converter's 1.5 pu limit. `test_fault_looks_like_pulse_known_fail` shows it closing for a weak (10 Ohm) fault with a faster soft start.
4. **A power-scheduled front end is blind to DC bus faults at every tau.** Its reference comes from the measured load power, which collapses when the bus voltage collapses. AC-side protection cannot detect a DC main-bus fault. DC-side devices, which see the capacitor discharge (several A/us), must clear it.

## 7. Scenario file format

Top level: `schema_version: "0.2"`, `kind: naval_scenario`, `name`, and optional `description`, `disclaimer`, `references` (key to text), `assumptions` (list), `plant`, `pulse`, `network` (a schema 0.2 Faultline network, see [model.md](model.md)), `dc` (a DC zone, below).

`plant`:

| Key | Fields |
|---|---|
| `frequency_hz` | default 60 |
| `study` | `n_minus` (default `[1, 2]`), `step_window_s` (0.5), `max_loading_pu` (1.0) |
| `generators[]` | `id`, `kind` (`gas_turbine`, `diesel`, `other`), `rating_kw`, `pf` (0.8), `step_pu` (0.35), `short_overload_pu` (1.1), `basis` |
| `loads[]` | `id`, `priority` (`vital`, `semi_vital`, `non_vital`), `kw`, `min_kw` (0), `shed_time_s` (2.0; vital loads are never shed), `basis` |
| `lineups[]` | `id`, `generators`, `demand` (load id to kW, overrides `kw`), `description` |

`pulse`:

| Key | Fields |
|---|---|
| `supply_kva`, `supply_basis` | rating of the supply feeding the pulse loads (ramp base) and its basis |
| `loads[]` | `id`, `electrical_kw` or (`optical_kw` and `wall_plug_efficiency`), `standby_kw`, `pf` (1.0), one of `profile` (`shots`, `on_s`, `off_s`, `start_s`, `tail_s`) or `steps` (`[t_start_s, t_end_s, kW]`), `basis` |
| `limits` | `ramp_pu_per_s` (0.30), `ramp_window_s` (1.0), `deviation_kw` (50), `deviation_window_s` (1.0), `applies_min_kw` (100), `applies_max_kw` (2000), `pulse_min_cycles` (1), `pulse_max_s` (10), `infrequent_period_s` (120) |
| `magazine` | `efficiency` (0.95), `sc_usable_fraction` (0.75), `battery_usable_fraction` (0.6), `battery_c_rate_max` (10), `margin` (0.1), `tau_min_s` (0.02), `tau_max_s` (30), `tau_points` (60), `dt_s` (0.002) |

`dc` (all values loop values, both poles):

| Key | Fields |
|---|---|
| `buses[]` | `id`, `v_nom` (V), `c_mf` (mF), `has_load` (true), `fault_study` (true) |
| `branches[]` | `id`, `from`, `to`, `kind` (`cable`: `length_m`, `r_mohm_per_m`, `l_uh_per_m`; `link`: `r_mohm`, `l_uh`), `bus_tie` (false) |
| `converters[]` | `id`, `bus`, `role` (`voltage`, `smoothing`), `rated_a`, `current_limit_pu` (1.5), `reverse_limit_pu` (0), `v_set_pu` (1.0), `droop_ohm` (0.01), `tau_ms` (0.5), `smoothing_tau_s` (0), `measure` (branch ids), `uv_block_pu` (0.5, null to disable), `uv_block_ms` (5), `basis` |
| `loads[]` | `id`, `bus`, `p_kw`, `ramp_kw_per_ms` (soft start), `steps`, `basis` |
| `devices[]` | `kind: sscb`: `id`, `branch`, `end`, `i_trip_a`, `i_trip_tol` (0.05), `t_detect_us` (10), `t_detect_tol` (0.2), `didt_trip_a_per_us`, `didt_tol` (0.1), `didt_window_us` (20), `t_interrupt_us` (5), `directional`, `basis`. `kind: fuse`: `id`, `branch`, `end`, `rating_a`, `i2t_melt_a2s`, `i2t_clear_a2s`, `tol` (0.1), `cyclic_factor` (1.0), `basis` |
| `modes[]` | `id`, `sources`, `open` |
| `study` | `dt_us` (2), `t_end_ms` (10), `r_fault_bolted_ohm` (0.001), `r_fault_high_ohm` (0.5), `selectivity_margin_us` (20), `max_clearing_ms` (5), `pulse_margin` (0.1), `pulse_window_ms` (10), `quasi_static_dt_s` (0.005), `smoothing_sweep_s`, `coupling_fault_bus`, `min_current_a` (1) |

DC modes must be radial. A closed loop is rejected.

## 8. Limits and what is not done

* Public proxies and assumptions only. The load list, bus voltage, protection settings, laser efficiency and duty cycle are not from any program.
* MIL-STD-1399-300: the 300B limits were taken from the research notes and not re-read. The 2018 Part 1 limits come from a peer-reviewed quotation. The ramp averaging window is an assumption. Draft 300.3 (MVDC) and 300.4 (LVDC) are not public and are not checked.
* DNV: the rule text was read from an unofficial mirror by the research notes. The DC checks follow its wording; they do not implement the rules clause by clause. Naval rules (Lloyd's Naval Ship Rules, ANEP-100) were not retrieved.
* AC: phasor fault currents with subtransient reactances only; no generator decrement. The LSI unit is a stand-in for MV relays. No sequential tripping.
* DC: average-value only. No SSCB snubber or MOV energy, no arc voltage, no converter switching, no diode freewheel current. Times are quantised to the 2 us step. Devices do not open in the simulation, so the trace after the first trip is not what the real system would do.
* Adequacy: a load balance with a step window, not a dynamic simulation.

## References

* Royal Navy, 18 Dec 2025, HMS Glasgow engines: <https://royalnavy.mod.uk/news/2025/december/18/20251218-frigate-fired-up-hms-glasgow-switches-mighty-engines-on-for-first-time>
* Navy Lookout, Type 45 Power Improvement Project: <https://www.navylookout.com/in-focus-the-power-improvement-project-for-the-royal-navys-type-45-destroyers>
* House of Commons Defence Committee, 2016: <https://publications.parliament.uk/pa/cm201617/cmselect/cmdfence/221/22108.htm>
* G. Oriti, A. L. Julian, M. P. Storm, D. P. DeToma, N. Anglani, "Shipboard Control System Supported by Energy Storage Sizing to Meet the MIL-STD-1399 Limits for Pulsed Power Loads," IEEE Open J. Ind. Appl., vol. 4, pp. 279-290, 2023, doi:10.1109/OJIA.2023.3307414 (CC BY 4.0).
* PMS 320 Naval Power Systems Technology Development Roadmap: <https://defenseinnovationmarketplace.dtic.mil/wp-content/uploads/2018/02/NavalPowerSystemsTechnologyRoadmap.pdf>
* NAVSEA, SNA 2020, Naval Power and Energy Systems Way Forward: <https://www.navsea.navy.mil/Portals/103/Documents/Exhibits/SNA2020/SNA2020-ElectricShips-Steve%20Markle.pdf>
* DNV Rules for Ships Pt.4 Ch.8 (unofficial mirror, check against rules.dnv.com): <https://pdfcoffee.com/dnv-ru-ship-pt4-ch8-pdf-free.html>
* Amy and Doerry, "MVDC for Shipboard Application," 2022: <http://doerry.org/norbert/papers/20220804%20MVDC%20presentation.pdf>

[Navy Lookout on the Type 45 PIP]: https://www.navylookout.com/in-focus-the-power-improvement-project-for-the-royal-navys-type-45-destroyers

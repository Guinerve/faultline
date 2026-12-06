# Faultline network model, schema version 0.2

This document defines the input format and the Python objects of `faultline.model`. Later tools import this model, so changes follow the rules in "Stability" at the end.

A network file is YAML or JSON. Its top level has these keys:

| Key | Type | Required | Meaning |
|---|---|---|---|
| `schema_version` | string | yes | `"0.2"` or `"0.1"`. Faultline rejects other values. See "Schema history". |
| `name` | string | yes | Network name, used in reports. |
| `description` | string | no | Free text. |
| `frequency_hz` | number | no | Default 50. Not used by the v0.1 solver. |
| `study` | mapping | no | Study parameters. See "Study". |
| `buses` | list | yes | See "Buses". |
| `branches` | list | no | Cables, transformers and switches. |
| `sources` | list | yes | Grid equivalents, gensets and inverters. |
| `grounding` | list | no | Zero-sequence paths to earth. |
| `devices` | list | no | Fuses, MCBs, MCCBs and ACBs. |
| `modes` | list | yes | Operating modes. |
| `assumptions` | list of strings | no | Labels for assumed values. Copied into every report. |

Ids must be unique across buses, branches, sources, grounding elements and devices. Mode ids must be unique among modes.

## Conventions

* Each bus has a nominal line-to-line voltage `kv`. A transformer's ratio is the ratio of its bus voltages. Off-nominal taps are not modelled.
* A transformer's `from` bus is its HV winding and its `to` bus is its LV winding. `vector_group` follows that order: `Dyn11` means a delta HV winding and an earthed star LV winding with clock number 11.
* A cable or switch must join two buses of the same voltage.
* A device sits on a branch and measures the current at one end of it (`end: from` or `end: to`). Phase elements use the largest phase current. Ground elements use the residual current 3 I0.
* Currents in reports are in amps at the voltage of the bus where they are measured.

## Buses

| Field | Default | Meaning |
|---|---|---|
| `id` | | Bus id. |
| `kv` | | Nominal line-to-line voltage in kV. |
| `has_load` | `true` | `false` for internal buses that supply no load, such as a BESS terminal. The source-survival rule and the pair filter use it. |
| `fault_study` | `true` | `false` excludes the bus from the fault sweep. |
| `description` | `""` | Free text. |

## Branches

All branches have `id`, `from`, `to` and an optional `description`. The `kind` field selects the type.

### `kind: cable`

| Field | Default | Meaning |
|---|---|---|
| `length_m` | | Route length in metres. |
| `r1_ohm_per_km`, `x1_ohm_per_km` | | Positive-sequence resistance at 20 degC and reactance per km. The negative-sequence impedance is the same. |
| `r0_ohm_per_km`, `x0_ohm_per_km` | | Zero-sequence resistance and reactance per km, including the return path. |
| `parallel` | 1 | Number of identical circuits in parallel. |

In the min case Faultline multiplies `r1` and `r0` by `study.cable_r_factor_min` to allow for a hot conductor.

### `kind: transformer`

| Field | Default | Meaning |
|---|---|---|
| `sn_kva` | | Rated power. |
| `uk_pct` | | Short-circuit impedance in percent. |
| `x_r` | | X/R ratio of that impedance. |
| `vector_group` | `Dyn11` | HV letters `D`, `Y`, `YN`, `Z`, `ZN`, then LV letters `d`, `y`, `yn`, `z`, `zn`, then an optional clock number. |
| `z0_z1` | 1.0 | Zero-sequence to positive-sequence impedance ratio. |

The zero-sequence connection follows the vector group:

| Windings | Zero-sequence model |
|---|---|
| `YN` and `yn` | Series impedance between the two buses |
| `YN` and `d` | Shunt to earth at the HV bus |
| `D` and `yn` | Shunt to earth at the LV bus |
| any other | Open |

The clock number sets the phase shift. Faultline applies it when it reports currents and when it applies an inverter's limit in that inverter's own frame. This is exact for radial networks.

### `kind: switch`

A closed switch or busbar link. It has no other fields. Faultline models it as a negligible impedance. Open it in a mode with `open: [id]`.

## Sources

All sources have `id`, `bus`, an optional `description` and a `kind`.

### `kind: grid`

| Field | Default | Meaning |
|---|---|---|
| `sk_mva` | | Max-case three-phase fault level at the bus, at nominal voltage. |
| `sk_min_mva` | `sk_mva` | Min-case fault level. |
| `x_r` | 10 | X/R ratio. |
| `z0_z1` | 1.0 | Zero/positive impedance ratio. `null` means the equivalent has no zero-sequence path. |

The impedance is `c * U^2 / Sk` (IEC 60909 style) and the source voltage is `c`. The grid's own fault current at its bus is therefore `Sk / (sqrt(3) U)` in both cases.

### `kind: genset`

| Field | Default | Meaning |
|---|---|---|
| `sn_kva` | | Rating. |
| `xd_pp` | | Subtransient reactance X''d in pu of rating. |
| `x_r` | 10 | X''d / Ra. |
| `x2_pu` | `xd_pp` | Negative-sequence reactance. |
| `x0_pu` | `xd_pp / 2` | Zero-sequence reactance. |
| `neutral_grounded` | `true` | `false` removes the zero-sequence path. |

The genset is a voltage source `c` behind its impedance. The IEC 60909 correction factor K_G is not applied.

### `kind: inverter`

| Field | Default | Meaning |
|---|---|---|
| `control` | | `grid_forming` or `grid_following`. |
| `control_by_mode` | `{}` | Per-mode override, for example `{grid: grid_following}`. |
| `sn_kva` or `rated_a` | | Rating. `rated_a` is the rated current at the bus voltage and overrides `sn_kva`. |
| `current_limit_pu` | 1.2 | Largest phase current, in pu of rated current. |
| `current_limit_by_mode` | `{}` | Per-mode limit. |
| `virtual_impedance_pu` | `[0.0, 0.15]` | Grid-forming source impedance (r, x) in pu of rating. |
| `k_factor` | 2.0 | Grid-following reactive current gain: `Iq = k (1 - abs(V1))`. |
| `p_pre_pu` | 0.0 | Grid-following active current during the fault. |
| `negative_sequence` | `{policy: suppressed}` | See below. |
| `overload_trip` | none | Overload withstand curve. See below. |

Behaviour:

* A grid-forming unit is a voltage source `c` behind `virtual_impedance_pu` until its largest phase current reaches the limit. At the limit it delivers exactly the limit current at the angle that its unlimited reference would have (current-reference saturation).
* A grid-following unit injects `(p_pre - j Iq)` times rated current, capped at the limit with reactive priority. Its PLL holds the pre-fault angle. A PLL that tracks its own terminal voltage has no fixed point for a close fault.
* An inverter injects no zero-sequence current. To model a zero-sequence path, add a `grounding` element or an interface transformer (for example `YNd`).
* An energised island needs at least one grid, genset or grid-forming inverter. Faultline rejects a mode that breaks this.

`negative_sequence`:

| Field | Default | Meaning |
|---|---|---|
| `policy` | `suppressed` | `suppressed`: no I2. `ieee2800`: `I2 = gain * V2`, leading V2 by `angle_deg`. `aemo`: `abs(I2) = ratio * abs(I1)`, leading V2 by `angle_deg`. |
| `gain` | 2.0 | pu current (rating) per pu negative-sequence voltage, for `ieee2800`. |
| `ratio` | 0.3 | I2/I1 for `aemo` (AEMO 2025 discussion target 0.2 to 0.5). |
| `angle_deg` | 90 | Lead of I2 on V2, in the injection convention. |

Note: in an island with one inverter and no other negative-sequence path, LL and LG faults force `abs(I2) = abs(I1)` at the inverter. The `suppressed` policy, or an `aemo` ratio below 1, then has only the zero-current solution, and Faultline reports a near-zero fault current. Real units would leave their control law. Treat such a result as a warning that the fault may go undetected, not as a measured current.

`overload_trip`:

| Field | Default | Meaning |
|---|---|---|
| `points` | | `[[current_pu, time_s], ...]` with increasing current and non-increasing time. |
| `time_tol` | 0.0 | Fractional tolerance. The shortest survival time is `t * (1 - time_tol)`. |

Faultline interpolates between points on log-log axes. Below the first point the inverter does not shut down. Above the last point the last time applies, because the limiter holds the current at the limit. The Narara BESS is `[[1.4, 300], [2.0, 2.0]]` plus two points read from a figure.

## Grounding

| Field | Meaning |
|---|---|
| `id`, `bus` | Element id and bus. |
| `r0_ohm`, `x0_ohm` | Zero-sequence impedance per phase in ohms. |

## Devices

All devices have `id`, `branch`, `end` (default `from`), an optional `description` and a `kind`. Every curve is generic and parameterised from a public standard's device class. None is a manufacturer's product curve. `faultline.devices` returns an interval `[t_min, t_max]` in seconds for a given current: `t_min` is the fastest possible trip and `t_max` is the slowest. `inf` for `t_min` means the device cannot trip. `inf` for `t_max` means it might not trip.

### `kind: fuse` (generic gG)

| Field | Default | Meaning |
|---|---|---|
| `rating_a` | | Rated current. |
| `gates` | from table | Override with `imin_10s`, `imax_5s`, `imin_0_1s`, `imax_0_1s` in amps. |

The band passes through the IEC 60269-1 conventional non-fusing current (1.25 In) and fusing current (1.6 In) at the conventional time, and through the 10 s, 5 s and 0.1 s gate currents. Below 0.1 s it follows constant I^2 t. The default gate table in `faultline/devices.py` reproduces commonly published values. Check it against the standard before you rely on it.

### `kind: mcb` (IEC 60898-1)

| Field | Default | Meaning |
|---|---|---|
| `rating_a` | | Rated current In. |
| `curve` | | `B` (3 to 5 In), `C` (5 to 10 In) or `D` (10 to 20 In). |
| `instantaneous_min_s` | 0.003 | Fastest magnetic trip. |
| `instantaneous_max_s` | 0.1 | Slowest magnetic trip above the band. 0.1 s is the IEC 60898-1 bound. Lower it only with maker data. |

The thermal band runs from the conventional non-tripping current (1.13 In, no trip in 1 h) to the conventional tripping current (1.45 In, trip within 1 h), and through 2.55 In between 1 s and 60 s (In up to 32 A) or 120 s (above 32 A). Inside the magnetic band the breaker may trip at once or may not trip magnetically, so `t_max` is the thermal value there.

### `kind: mccb` or `kind: acb` (electronic LSI(G) trip unit, IEC 60947-2 style)

| Field | Default | Meaning |
|---|---|---|
| `in_a` | | Sensor or frame rating In. |
| `settings` | | Map of setting-group name to settings (below). At least one group. |
| `default_group` | first group | Group used when the system-wide active group is not defined on this unit. |
| `tolerances` | see below | Pickup and time tolerances. |
| `directional` | `null` | Schema 0.2. `forward`: the unit trips only when fault current flows from its bus into its branch. `reverse`: only when fault current flows out of the branch into its bus. `null`: non-directional. |

Settings of one group:

| Field | Default | Meaning |
|---|---|---|
| `ir_a` | | Long-time pickup in A. |
| `tr_s` | | Long-time delay at 6 x Ir. The curve is `t = tr * 36 / (I/Ir)^2`. |
| `isd_x` | off | Short-time pickup as a multiple of Ir. |
| `tsd_s` | 0.1 | Short-time delay. |
| `sd_i2t` | `false` | Short-time I^2 t ramp below 10 x Ir: `t = max(tsd, tsd (10 Ir / I)^2)`. |
| `ii_x` | off | Instantaneous pickup as a multiple of In. |
| `ig_x` | off | Ground pickup as a multiple of In (residual current). |
| `tg_s` | 0.2 | Ground delay. |

Tolerances:

| Field | Default | Meaning |
|---|---|---|
| `lt_pickup_band` | `[1.05, 1.20]` | Long-time pickup band, multiples of Ir. |
| `time_minus`, `time_plus` | 0.2, 0.2 | Fractional tolerance on LT, ST and G delays. |
| `sd_pickup`, `ii_pickup`, `ig_pickup` | 0.10 each | Fractional pickup tolerance. IEC 60947-2 allows up to 0.20 for short-circuit releases. |
| `instantaneous_s` | `[0.01, 0.05]` | Fastest and slowest instantaneous clearing. |

Below the low edge of a pickup band an element cannot trip. Inside the band it might trip. Above the band it will trip. The breaker trips when its first element trips, so the unit's interval is the minimum over elements of each edge.

## Modes

| Field | Default | Meaning |
|---|---|---|
| `id` | | Mode id. |
| `sources` | | Ids of in-service sources. |
| `open` | `[]` | Ids of open branches. |
| `setting_group` | none | The setting group intended to be active in this mode. |
| `description` | `""` | Free text. |

Setting groups are system-wide (v0.1 and v0.2). When group `g` is active, every trip unit that defines `g` uses it, and every other unit uses its default group. The checker runs every mode with every group name found in the network, not only the intended one. A failure that occurs only with a group other than the intended one is a "mismatch" failure.

## Study

| Field | Default | Meaning |
|---|---|---|
| `s_base_mva` | 1.0 | Per-unit power base. |
| `c_max`, `c_min` | 1.10, 0.95 | IEC 60909-style voltage factors for the max and min cases. |
| `cable_r_factor_min` | 1.24 | Cable resistance multiplier in the min case. |
| `fault_resistance_ohm_max`, `fault_resistance_ohm_min` | 0, 0 | Fault resistance per case. |
| `fault_types` | `[3ph, LL, LG]` | Fault types to sweep. |
| `selectivity_margin_s` | 0.05 | Required gap between the downstream `t_max` and the upstream `t_min`. |
| `instantaneous_zone_s` | 0.1 | Below this upstream `t_min`, overlaps are reported as `unproven`. |
| `survival_margin_s` | 0.05 | Required gap between isolation and inverter shutdown. |
| `max_clearing_time_s` | 5.0 | Sensitivity limit at the min-case current. |
| `min_current_a` | 1.0 | Currents below this count as zero. |
| `direction_margin_deg` | 10 | Schema 0.2. A directional unit decides only when the angle between its current and the fault current is more than this far from 90 degrees. Otherwise its direction is `unknown`: it may trip but is not sure to. |

## Meshed modes and directional units (schema 0.2)

A schema 0.2 network may have closed loops in a mode: a ring, a zonal bus with a bus-tie, or a load centre fed from two switchboards. The fault solver always handled loops. In v0.2 the checker handles them too.

* **Direction.** For each fault the checker projects a device's three phase currents onto the fault current. Positive means fault current flows from the device's bus into its branch (`forward`). This is an ideal polarising quantity. It does not model a relay's voltage polarisation, memory or characteristic angle.
* **Fault paths.** Each branch that carries at least `min_current_a` gets the direction in which fault current flows through it. A fault path is a simple path from a source bus to the faulted bus along those directions. A fault fed from both sides of a ring has at least two paths. A directional unit that is blocked by its direction is dropped from the path.
* **Pairs.** On each path, each device is compared with the fastest sure-clearing device nearer the fault on the same path. The rule is the v0.1 rule: `down.t_max + margin <= up.t_min`. A pair matters only if opening the upstream device leaves the source supplying fewer load buses than opening the downstream one, with the faulted bus removed. A trip that only removes a redundant feed (the load stays supplied from the other side) is not counted.
* **Source survival.** An inverter is isolated from the fault only when all its paths are open.
* **Not modelled.** Sequential tripping: the currents after the first device opens are not re-solved. In a ring this can make a verdict conservative (a far device that sees little current before the first trip may see enough after it).

Radial modes keep the v0.1 code path exactly: one path per source from a topology search, and consecutive device pairs.

## Naval scenarios and DC zones

A naval scenario file (`kind: naval_scenario`, `schema_version: "0.2"`) wraps a plant, pulse loads, an optional AC network in this schema, and an optional DC zone. Its format and the DC zone format are in [naval.md](naval.md).

## Schema history

| Version | Change | Effect on 0.1 files |
|---|---|---|
| 0.1 | First release (Faultline 0.1.0). | |
| 0.2 | Adds `TripUnit.directional` and `Study.direction_margin_deg`. A 0.2 network may have closed loops; the checker uses the meshed rules above. Adds the naval scenario and DC zone formats (separate files, see naval.md). | None. A 0.1 file loads and checks exactly as before. The checker still rejects a closed loop in a 0.1 file and says to set `schema_version: "0.2"`. A 0.1 file may not use `directional`. |

## Minimal example

```yaml
schema_version: "0.1"
name: tiny
buses:
  - {id: B1, kv: 0.415}
  - {id: B2, kv: 0.415}
branches:
  - {kind: cable, id: C1, from: B1, to: B2, length_m: 50,
     r1_ohm_per_km: 0.32, x1_ohm_per_km: 0.08, r0_ohm_per_km: 1.28, x0_ohm_per_km: 0.32}
sources:
  - {kind: inverter, id: BESS, bus: B1, control: grid_forming, sn_kva: 100,
     current_limit_pu: 1.5, negative_sequence: {policy: ieee2800},
     overload_trip: {points: [[1.5, 1.0]]}}
grounding:
  - {id: N1, bus: B1, r0_ohm: 0.0, x0_ohm: 0.05}
devices:
  - {kind: mcb, id: M1, branch: C1, rating_a: 32, curve: B}
modes:
  - {id: island, sources: [BESS]}
```

## Python API

```python
from faultline import load_network, network_from_dict, check_network, passing_modes
from faultline import solve_fault, FaultSolver

net = load_network("examples/narara_like.yaml")        # Network (pydantic model)
net.energised_buses("island"); net.path("island", "BESS_INV", "H2_DB")

r = solve_fault(net, "island", "min", "NP_FAR", "3ph")  # FaultResult
r.fault_current_a; r.device_currents["F1"].max_phase_a; r.source_currents["BESS"].saturated

report = check_network(net)                              # Report
report.counterexamples[0].to_dict(); report.passing_modes()
passing_modes(net, include_mismatch=True)                # list of mode ids
```

`Network.to_dict()` returns the input form. `network_from_dict(net.to_dict())` gives an equal network.

## Stability

* `schema_version` changes when a field is removed or renamed, or when a meaning changes. A minor version (0.1 to 0.2) only adds fields or behaviour; Faultline 0.2 reads both 0.1 and 0.2 files and gives 0.1 files their 0.1 results.
* New optional fields with defaults that keep old results unchanged may appear without a version change.
* The names exported from `faultline`, `faultline.model`, `faultline.fault`, `faultline.check`, `faultline.naval` and `faultline.dc` are the public API. Other names are internal.

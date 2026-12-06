# Prior art

Written 6 December 2026, before v0.1 was published. Its job is to state what Faultline can and cannot claim as new.

## APV (Politecnico di Milano and ABB)

APV ("Automated Protection system Verification") is a formal-verification tool for LV protection selectivity. Its authors are A. N. A. Mansour, S. Grillo, E. Ragaini and M. Rossi, joined by A. Nocentini on the 2025 chapter. Publications:

| Year | Venue | Title | DOI or link | Access |
|---|---|---|---|---|
| 2023 | EEEIC / I&CPS Europe | Rigorous Automated Verification of Protection Systems in LV Distribution Grids | 10.1109/EEEIC/ICPSEurope57605.2023.10194608 | Green OA copy listed at re.public.polimi.it; blocked |
| 2023 | FormaliSE | A Formal Approach to the Verification of Protection Systems in Low-Voltage Distribution Grids | 10.1109/FormaliSE58978.2023.00020 | Closed; PoliMi record blocked |
| 2024 | FM 2024 | (tool paper, PoliMi copy `Mansour_FM2024_paper.pdf`) | re.public.polimi.it | Blocked |
| 2025/26 | Springer LNCS chapter | User-Friendly Formal Verification of Protection Systems in Electrical Networks | 10.1007/978-3-032-12484-5_10 | Closed; no abstract in OpenAlex |
| 2026 | Electric Power Systems Research | A formal verification framework for automated protection system selectivity in critical power distribution networks | 10.1016/j.epsr.2026.114469 | Open access, CC BY-NC-ND (per OpenAlex). ScienceDirect returned HTTP 403 to the automated browser |

### What was tried

* PoliMi repository PDFs (EEEIC 2023, FM 2024) and the record for the Springer chapter: a Cloudflare challenge, both for plain HTTP and for a headless browser.
* ScienceDirect page for the EPSR 2026 paper: HTTP 403 for a headless browser.
* OpenAlex metadata: worked. It gave abstracts for the EEEIC 2023, FormaliSE 2023 and EPSR 2026 papers, and the EPSR open-access licence.
* Semantic Scholar search API: no results returned.
* NLM dataset catalogue (the public APV dataset noted in the research): the catalogue's API returned a not-found page. The dataset was not reached.

No full text was read. A person with a normal browser can probably open the EPSR 2026 paper, because it is open access.

### The five questions

| Question | Answer | Basis |
|---|---|---|
| What source model does APV use? Does it model inverters or current-limited sources? | The EPSR 2026 abstract says APV supports "multi-source (open or closed) ring networks" and adds "current estimation functions that enable formal verification of these ring networks". No abstract mentions inverters, converters, current limits or grid-forming or grid-following behaviour. | Multi-source: from abstract only. Inverter or current-limited model: unknown |
| Does it enumerate operating modes or topologies? | It "exhaustively evaluate[s] all admissible single-fault scenarios within one automated verification workflow", and supports radial, open-ring and closed-ring topologies. Whether it enumerates operating modes (sources in or out, switch states) or setting groups inside one run is not stated. | Fault enumeration and topology classes: from abstract only. Mode or setting-group enumeration: unknown |
| Does it handle tolerance bands? | No abstract mentions tolerances or bands. | Unknown |
| Which device types does it cover? | Circuit breakers whose logic is "a combination of time and current thresholds" (2023 abstracts). The 2026 version adds directional (D), zone (Z) and directional-zone (DZ) selectivity, with new timed-automata models for each. Fuses and MCBs are not mentioned. | From abstract only. Fuses and MCBs: unknown |
| What is its licence? | No public code repository was found. A GitHub search for "uppaal protection selectivity" returned 0 repositories. The EPSR 2026 article is CC BY-NC-ND. The licence of the tool and of the dataset is not known. | Article licence: confirmed from metadata. Tool and dataset licence: unknown |

Other facts from the abstracts: APV takes a JSON description of the network, generates timed-automata models and checks them with UPPAAL. Its validation covers "diverse network configurations", and the 2026 paper names shipboard networks as a target. One author (Ragaini) is from ABB.

## Open protection-coordination tools on GitHub

Searched on 6 December 2026 through the GitHub search API with "protection coordination relay", "selectivity circuit breaker OR time-current curve OR short circuit iec 60909", "uppaal protection selectivity" and "microgrid protection inverter fault current". The last two returned no repositories. The table describes each repository from its description only. The code was not read.

| Repository | Stars | Licence (GitHub API) | Description |
|---|---|---|---|
| e2nIEE/pandapower | 1341 | NOASSERTION | Power-system analysis library with IEC 60909 short-circuit calculation. A protection module is not checked here. |
| daalbhatcreater/lv-short-circuit-selectivity-study | 0 | MIT | IEC 60909 study of a 2000 kVA LV system with breaker duty, time-current selectivity and a pandapower cross-check |
| iliasskjaja/mv-substation-protection-relay-simulator | 0 | MIT | Streamlit simulator: IEC 60909 currents, IEC 60255-151 relays, 22 kV/400 V substation |
| lakshmi-devadas/relay-coordination-calc | 0 | MIT | IDMT relay coordination with IEC 60255 and IEEE curves and a CTI check |
| emirhankaya-AFK/protection-relay-coordination-lab | 0 | MIT | IEC inverse-time relay coordination for radial feeders |
| beepeen-droid/Tripwise-RelayCoordination | 0 | none | Streamlit relay-setting and TCC coordination checker |
| Tpcodlprotection/Fault-Analyzer | 1 | none | Fault calculation and protection analysis tool |
| vanovri/volt-kernel | 0 | MIT | Rust/WASM engine with load flow and IEC 60909 short circuit |
| Katzura432/solar-protection-coordination | 0 | none | MATLAB/Simulink 11 kV feeder with solar, directional and voltage-restrained relays |

No repository found describes a sweep over operating modes and setting groups, current-limited inverter sources inside a coordination check, tolerance bands as intervals, or counterexample output. This rests on short descriptions and a brief search, so it is weak evidence.

## Faultline's novelty claim

Faultline cannot claim to be the first exhaustive selectivity checker. APV already verifies selectivity over all admissible single faults, on radial and multi-source ring networks, with time-current and D, Z and DZ schemes, using a model checker. In those respects APV is ahead: Faultline v0.1 checks radial modes only and has no directional or zone-selective logic.

Faultline's claim is narrower. Each point below is absent from APV's abstracts, and APV's full text is unread, so any point may fall when the full text is read:

1. **Current-limited inverter sources in the loop.** Grid-forming and grid-following units are voltage-dependent current sources with per-mode limits, a negative-sequence policy (suppressed, IEEE 2800-style or AEMO-style), no zero sequence unless a grounding path exists, and an overload trip curve. A fixed-point solve finds their fault current.
2. **Mode by setting-group sweep, including mismatched groups.** Every operating mode is checked with every setting group, so the report separates design failures from failures that occur only when a group change fails (the PES-PSRC report 114 failure mode).
3. **Tolerance bands as intervals.** Every device returns `[t_min, t_max]`, and the checks compare worst-case edges. Overlaps below 0.1 s are reported as `unproven` rather than passed or failed, because curves cannot decide there.
4. **The source-overload race as a rule.** It checks whether an inverter with a trip-on-overload curve survives until the fault is isolated, as in the Narara case.
5. **Open code and an open schema.** MIT licence, a documented and versioned network model, and a test suite with a hand calculation and a reconstructed published case.

Faultline's exhaustiveness is enumeration of a finite set: modes, groups, buses, fault types and two current cases, plus sampled currents between the cases. It does not prove properties over continuous fault impedance or continuous parameter ranges. APV's model checking gives a stronger guarantee inside its model.

## Next step

Read the EPSR 2026 full text (it is open access) and the APV dataset. Then update the "Basis" column above. If APV models inverter limits or operating modes, drop points 1 or 2 and say so in the README. A verdict-by-verdict comparison on APV's sample network would be a useful joint result.

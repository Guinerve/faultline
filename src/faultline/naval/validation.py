"""Validation data from Oriti et al. 2023 (open access, CC BY 4.0).

G. Oriti, A. L. Julian, M. P. Storm, D. P. DeToma, N. Anglani, "Shipboard
Control System Supported by Energy Storage Sizing to Meet the MIL-STD-1399
Limits for Pulsed Power Loads," IEEE Open Journal of Industry Applications,
vol. 4, pp. 279-290, 2023, doi:10.1109/OJIA.2023.3307414.

* :data:`TABLE1_STEPS` is the paper's Table 1: the 15 s multistep pulsed-load
  profile, which reproduces the example in MIL-STD-1399-300 Part 1 (2018).
* :data:`FIG8_POINTS` are read by eye from the paper's Fig. 8 (peak storage
  power and non-restored energy against the filter parameter alpha, 0.2 to
  0.7). Reading error is about +-2 kW and +-2 Wh. The paper gives the
  installed capacitance at each point, also listed here.

The paper does not state the DC/DC efficiency, the initial state, or the unit
of alpha in Fig. 8. Elsewhere it uses alpha = pi rad/s. The comparison
below treats Fig. 8's alpha as rad/s, starts the filter in steady state at
200 kW and assumes 95 % one-way efficiency. These are our assumptions.
"""

from __future__ import annotations

import math

import numpy as np

from .pulse import centred_average, magazine_response, sample_steps

__all__ = ["FIG8_POINTS", "TABLE1_STEPS", "oriti_comparison"]

TABLE1_STEPS: list[tuple[float, float, float]] = [
    (0.00, 1.50, 200), (1.50, 2.75, 356), (2.75, 4.25, 200), (4.25, 5.50, 125),
    (5.50, 7.00, 200), (7.00, 7.50, 125), (7.50, 8.75, 50), (8.75, 10.50, 200),
    (10.50, 11.00, 275), (11.00, 12.25, 356), (12.25, 13.50, 200), (13.50, 13.75, 275),
    (13.75, 15.00, 200),
]

# alpha -> (peak storage power kW, non-restored energy Wh, installed capacitance F)
FIG8_POINTS: dict[float, tuple[float, float, float]] = {
    0.2: (196.0, 57.0, 55.85),
    0.3: (186.0, 36.0, 38.15),
    0.4: (176.5, 26.5, 28.88),
    0.5: (174.5, 23.0, 23.34),
    0.6: (172.5, 19.0, 19.57),
    0.7: (170.0, 16.0, 16.90),
}


def _max_dev(p: np.ndarray, dt: float) -> float:
    h = round(0.5 / dt)
    d = np.abs(p - centred_average(p, dt, 1.0))
    return float(d[h:len(d) - h].max())


def oriti_comparison(dt: float = 0.001, efficiency: float = 0.95) -> dict:
    """Reproduce the paper's Fig. 4, Fig. 5 and Fig. 8 quantities with Faultline's model."""
    _, p = sample_steps(TABLE1_STEPS, dt)
    raw_dev = _max_dev(p, dt)
    fig5 = magazine_response(p, dt, 1.0 / math.pi, efficiency)
    rows = []
    for alpha, (pk, nre, cap) in FIG8_POINTS.items():
        r = magazine_response(p, dt, 1.0 / alpha, efficiency)
        rows.append({
            "alpha": alpha, "paper_peak_kw": pk, "model_peak_kw": round(r.peak_discharge_kw, 1),
            "peak_error_pct": round(100 * (r.peak_discharge_kw - pk) / pk, 1),
            "paper_nre_wh": nre, "model_nre_wh": round(r.non_restored_wh, 1),
            "nre_error_pct": round(100 * (r.non_restored_wh - nre) / nre, 1),
            "paper_capacitance_f": cap, "model_swing_wh": round(r.swing_wh, 1),
        })
    return {
        "raw_profile_max_deviation_kw": round(raw_dev, 1),
        "alpha_pi_max_deviation_kw": round(_max_dev(fig5.p_source, dt), 1),
        "alpha_pi_peak_storage_kw": round(float(fig5.p_bus.max()), 1),
        "alpha_pi_peak_charge_kw": round(float(-fig5.p_bus.min()), 1),
        "fig8": rows,
        "assumptions": [
            "Fig. 8 alpha read as rad/s",
            "filter starts in steady state at 200 kW",
            f"one-way DC/DC efficiency {efficiency}",
            "Fig. 8 values read by eye (about +-2 kW, +-2 Wh)",
        ],
    }

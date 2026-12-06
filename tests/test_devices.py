import math

import numpy as np
import pytest

from faultline.devices import FuseCurve, LSICurve, MCBCurve, curve_for
from faultline.model import Fuse, LSISettings, TripUnit


@pytest.mark.parametrize("rating", [16, 32, 63])
def test_mcb_conventional_currents(rating):
    c = MCBCurve(rating, "C")
    assert math.isinf(c.interval(1.13 * rating).t_min)  # no trip within 1 h
    assert c.interval(1.45 * rating).t_max == pytest.approx(3600, rel=1e-6)
    i255 = c.interval(2.55 * rating)
    assert i255.t_min == pytest.approx(1.0, rel=1e-6)
    assert i255.t_max == pytest.approx(60.0 if rating <= 32 else 120.0, rel=1e-6)


@pytest.mark.parametrize("curve,lo,hi", [("B", 3, 5), ("C", 5, 10), ("D", 10, 20)])
def test_mcb_magnetic_band(curve, lo, hi):
    c = MCBCurve(20, curve)
    below = c.interval(0.999 * lo * 20)
    assert below.t_min >= 0.1
    inside = c.interval(0.5 * (lo + hi) * 20)
    assert inside.t_min == pytest.approx(0.003)
    assert inside.t_max > 0.1  # might not trip magnetically
    above = c.interval(hi * 20)
    assert above.as_tuple() == pytest.approx((0.003, 0.1))


def test_fuse_gates_100a():
    c = FuseCurve(100)
    assert c.interval(290).t_min == pytest.approx(10.0)
    assert c.interval(580).t_max == pytest.approx(5.0)
    assert c.interval(820).t_min == pytest.approx(0.1)
    assert c.interval(1450).t_max == pytest.approx(0.1)
    assert math.isinf(c.interval(124).t_min)  # below 1.25 In
    assert math.isinf(c.interval(150).t_max)  # below 1.6 In
    assert c.interval(2900).t_max == pytest.approx(0.1 * (1450 / 2900) ** 2)


def test_fuse_off_table_rating_scales():
    assert FuseCurve(110).gates.imin_10s == pytest.approx(290 * 110 / 100)


def _unit(**kw):
    s = {"ir_a": 400, "tr_s": 6, "isd_x": 6, "tsd_s": 0.1, "ii_x": 10, "ig_x": 0.5, "tg_s": 0.3}
    s.update(kw)
    return TripUnit(kind="mccb", id="Q", branch="B", in_a=400, settings={"g": LSISettings(**s)})


def test_lsi_elements():
    c = LSICurve(_unit(), "g")
    assert math.isinf(c.interval(1.04 * 400).t_min)  # below LT band
    band = c.interval(1.1 * 400)
    assert math.isfinite(band.t_min) and math.isinf(band.t_max)
    lt = c.interval(6 * 400 * 0.85)  # below the ST band (2160 A)
    nominal = 6 * 36 / (6 * 0.85) ** 2
    assert lt.as_tuple() == pytest.approx((0.8 * nominal, 1.2 * nominal))
    st = c.interval(2700)  # above ST band, below instantaneous band
    assert st.as_tuple() == pytest.approx((0.08, 0.12))
    inst = c.interval(4500)
    assert inst.as_tuple() == pytest.approx((0.01, 0.05))
    gnd = c.interval(100, i_residual_a=230)
    assert gnd.as_tuple() == pytest.approx((0.24, 0.36))


def test_lsi_i2t_short_time():
    c = LSICurve(_unit(isd_x=2, tsd_s=0.1, sd_i2t=True, ii_x=None), "g")
    t = c.interval(2000)  # 5 x Ir: nominal 0.1 * (10/5)^2 = 0.4 s
    assert t.as_tuple() == pytest.approx((0.32, 0.48))


def test_curve_for_uses_group():
    unit = TripUnit(kind="acb", id="Q", branch="B", in_a=1000, settings={
        "grid": LSISettings(ir_a=800, tr_s=10, isd_x=8, tsd_s=0.3),
        "island": LSISettings(ir_a=800, tr_s=10, isd_x=1.5, tsd_s=0.2),
    })
    i = 1500.0
    assert curve_for(unit, "island").interval(i).t_max == pytest.approx(0.24)
    assert curve_for(unit, "grid").interval(i).t_max > 10
    assert curve_for(unit, None).interval(i).t_max > 10  # default group = first


@pytest.mark.parametrize("curve", [
    MCBCurve(16, "B"), MCBCurve(63, "C"), MCBCurve(40, "D"), FuseCurve(100), FuseCurve(250),
    LSICurve(_unit(), "g"), LSICurve(_unit(sd_i2t=True), "g"),
], ids=lambda c: type(c).__name__)
def test_intervals_are_ordered_and_monotone(curve):
    prev_min, prev_max = math.inf, math.inf
    for i in np.geomspace(5, 50000, 400):
        iv = curve.interval(float(i), float(i))
        assert iv.t_min <= iv.t_max
        assert iv.t_min <= prev_min + 1e-12
        assert iv.t_max <= prev_max + 1e-12
        prev_min, prev_max = iv.t_min, iv.t_max


def test_generic_label_present():
    assert "not a product curve" in curve_for(Fuse(id="F", branch="B", rating_a=63)).label

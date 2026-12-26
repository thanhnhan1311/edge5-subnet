import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from edge5 import config  # noqa: E402
from edge5.protocol import clip_p  # noqa: E402
from edge5.scoring import (MarketQuote, SkillTracker, choose_baseline, compute_weights,  # noqa: E402
                           ensemble, formula_baseline, improvement)


def test_formula_is_half_at_open():
    assert abs(formula_baseline(100.0, 100.0, 1e-4, 300) - 0.5) < 1e-9


def test_formula_moves_with_price():
    up = formula_baseline(100.2, 100.0, 1e-4, 60)
    down = formula_baseline(99.8, 100.0, 1e-4, 60)
    assert up > 0.5 > down
    assert abs(up - (1 - down)) < 1e-6


def test_copying_baseline_scores_zero():
    for y in (0, 1):
        assert improvement(0.63, 0.63, y) == 0.0


def test_improvement_sign():
    assert improvement(0.8, 0.6, 1) > 0
    assert improvement(0.8, 0.6, 0) < 0


def test_clip_and_missing():
    assert clip_p(1.5) == config.P_MAX
    assert clip_p(-1) == config.P_MIN
    assert clip_p("nope") == config.MISSING_P
    assert clip_p(float("nan")) == config.MISSING_P


def test_market_baseline_preferred_when_fresh_and_tight():
    q = MarketQuote(p_up=0.7, ts=100.0, overround=0.02)
    assert choose_baseline(q, 102.0, 0.55) == (0.7, "market")


def test_formula_fallback_when_stale_or_wide():
    stale = MarketQuote(p_up=0.7, ts=100.0, overround=0.02)
    wide = MarketQuote(p_up=0.7, ts=101.0, overround=0.25)
    assert choose_baseline(stale, 100.0 + config.MARKET_MAX_AGE_S + 1, 0.55) == (0.55, "formula")
    assert choose_baseline(wide, 102.0, 0.55) == (0.55, "formula")
    assert choose_baseline(None, 102.0, 0.55) == (0.55, "formula")


def test_weights_burn_when_nobody_has_skill():
    t = SkillTracker(half_life=100)
    for _ in range(50):
        t.update("a", -0.01)
        t.update("b", 0.0)
    w = compute_weights({1: "a", 2: "b"}, t, burn_uid=0, min_scored=10)
    assert w == {0: 1.0}


def test_weights_need_eligibility():
    t = SkillTracker(half_life=100)
    for _ in range(5):
        t.update("a", 0.05)
    assert compute_weights({1: "a"}, t, burn_uid=0, min_scored=10) == {0: 1.0}
    for _ in range(10):
        t.update("a", 0.05)
    assert compute_weights({1: "a"}, t, burn_uid=0, min_scored=10) == {1: 1.0}


def test_weights_proportional_to_positive_skill():
    t = SkillTracker(half_life=10)
    for _ in range(200):
        t.update("good", 0.02)
        t.update("better", 0.06)
        t.update("bad", -0.05)
    w = compute_weights({1: "good", 2: "better", 3: "bad"}, t, burn_uid=0, min_scored=10)
    assert set(w) == {1, 2}
    assert math.isclose(w[2] / w[1], 3.0, rel_tol=1e-6)
    assert math.isclose(sum(w.values()), 1.0)


def test_random_miners_do_not_get_lucky():
    """Sybil lottery: random guessers against a calibrated baseline almost never
    end with positive skill after 1,000 predictions."""
    rng = random.Random(1)
    positive = 0
    for _ in range(200):
        t = SkillTracker(half_life=1440)
        for _ in range(1000):
            b = rng.uniform(0.2, 0.8)
            y = int(rng.random() < b)          # baseline is calibrated
            t.update("r", improvement(rng.uniform(0.01, 0.99), b, y))
        positive += t.skill("r")[0] > 0
    assert positive == 0


def test_ensemble_falls_back_to_baseline():
    assert ensemble({1: 0.9}, {}, 0.4) == 0.4
    assert math.isclose(ensemble({1: 0.8, 2: 0.6}, {1: 0.75, 2: 0.25}, 0.4), 0.75)


def test_tracker_persists(tmp_path):
    p = tmp_path / "skills.json"
    t = SkillTracker(str(p), half_life=10)
    t.update("a", 0.1)
    t.save()
    t2 = SkillTracker(str(p), half_life=10)
    assert t2.skill("a") == t.skill("a")
    t2.forget_missing(["b"])
    assert t2.skill("a") == (0.0, 0)


def test_standard_error_matches_plain_mean_for_long_half_life():
    """With a very long half-life the EMA is a plain mean, so se = sd / sqrt(n)."""
    t = SkillTracker(half_life=10**9)
    xs = [0.1, -0.1] * 200
    for x in xs:
        t.update("a", x)
    mean, se, n = t.stats("a")
    assert n == 400 and abs(mean) < 1e-6
    assert math.isclose(se, 0.1 / math.sqrt(400), rel_tol=1e-3)


def test_noise_level_skill_is_not_paid():
    """A copier-like miner whose scores are pure noise around zero can drift slightly
    positive; the lower confidence bound keeps it from being paid."""
    rng = random.Random(7)
    paid = 0
    for _ in range(100):
        t = SkillTracker(half_life=1440)
        for _ in range(1700):
            t.update("noise", rng.gauss(0.0, 0.05))
        paid += compute_weights({1: "noise"}, t, burn_uid=0, min_scored=1000) != {0: 1.0}
    assert paid <= 5          # about 2% expected at z = 2


def test_real_edge_is_paid():
    rng = random.Random(8)
    t = SkillTracker(half_life=1440)
    for _ in range(1700):
        t.update("good", rng.gauss(0.01, 0.05))
        t.update("noise", rng.gauss(0.0, 0.05))
    w = compute_weights({1: "good", 2: "noise"}, t, burn_uid=0, min_scored=1000)
    assert w.get(1, 0) > 0.5


def test_old_state_without_second_moment_needs_rebuild(tmp_path):
    p = tmp_path / "skills.json"
    p.write_text('{"a": {"ema": 0.001, "n": 1500}}')
    t = SkillTracker(str(p))
    assert t.needs_rebuild
    t.reset()
    t.update("a", 0.0)
    assert not t.needs_rebuild


def test_skill_history_bias_corrects_old_rows(tmp_path):
    from edge5.storage import Store
    st = Store(str(tmp_path / "h.sqlite"))
    st.add_skills([(1, "a", 0.001, 1440, 0.0)])            # old-style row: raw EMA, no edge
    st.add_skills([(1, "a", 0.002, 1500, 0.0, -0.001)])    # new row: already corrected
    h = st.skill_history()
    assert math.isclose(h[0]["skill"], 0.002, rel_tol=1e-9)   # 0.001 / (1 - 0.5)
    assert h[1]["skill"] == 0.002


def test_guard_reference_must_also_be_beaten():
    main, formula = SkillTracker(half_life=100), SkillTracker(half_life=100)
    for _ in range(50):
        main.update("copier", 0.01)       # beats the market only because the formula does
        formula.update("copier", 0.0)
        main.update("real", 0.01)
        formula.update("real", 0.005)
    assert compute_weights({1: "copier"}, main, burn_uid=0, min_scored=10) == {1: 1.0}
    assert compute_weights({1: "copier"}, main, burn_uid=0, min_scored=10, guards=[formula]) == {0: 1.0}
    w = compute_weights({1: "copier", 2: "real"}, main, burn_uid=0, min_scored=10, guards=[formula])
    assert w == {2: 1.0}


def test_guard_needs_enough_scores_too():
    main, formula = SkillTracker(half_life=100), SkillTracker(half_life=100)
    for _ in range(50):
        main.update("a", 0.01)
    for _ in range(5):
        formula.update("a", 0.01)
    assert compute_weights({1: "a"}, main, burn_uid=0, min_scored=10, guards=[formula]) == {0: 1.0}

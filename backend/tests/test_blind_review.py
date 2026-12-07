"""Tests for the blind line review: data contract, exact scoring parity with the
legacy KernelPCA pipeline, cap math, and the work-order selection policy."""
import pytest

from domain import synthetic
from domain.blind_review import (
    LineReport,
    LineSet,
    PadScore,
    choose_line,
    default_candidate_lines,
    evaluate_line,
    fit_reference_scorers,
    run_blind_review,
)
from domain.kernel_pressure import PressureScorer, reconstruct


# --------------------------------------------------------------------------- #
# Synthetic data contract
# --------------------------------------------------------------------------- #
def test_calibration_maps_keep_original_formula_values():
    # i=0: a=(0-3)*.52=-1.56, b=(0-5)*.37=-1.85 (verbatim original formula)
    assert synthetic.calibration_points("empty", 0) == [4.44, 3.15, 2.59, 4.71, 5.29, 7.56]
    # Deterministic spot values from the original seed generator (i=1).
    assert synthetic.calibration_points("empty", 1) == [4.96, 5.0, 4.96, 6.04, 3.96, 7.04]
    assert len(synthetic.calibration_maps("empty")) == 24
    assert all(len(m) == 6 for m in synthetic.calibration_maps("loaded"))


def test_blind_batch_composition_labels_and_determinism():
    batch = synthetic.build_blind_batch()
    assert len(batch) == 20
    positives = [p for p in batch if p.label == synthetic.LABEL_POSITIVE]
    biased = [p for p in batch if p.label == synthetic.LABEL_BIASED]
    assert [p.code for p in positives] == [f"BLIND-Z{i:02d}" for i in range(1, 11)]
    assert [p.code for p in biased] == [f"BLIND-P{i:02d}" for i in range(1, 11)]
    for pad in batch:
        assert set(pad.maps) == {"empty", "loaded"}
        assert all(len(pad.maps[s]) == 6 for s in pad.maps)
    assert synthetic.build_blind_batch() == batch  # fixed seed -> reproducible


# --------------------------------------------------------------------------- #
# Scoring parity with the shipped reconstruction pipeline
# --------------------------------------------------------------------------- #
def test_pressure_scorer_matches_legacy_reconstruct():
    history_maps = synthetic.calibration_maps("empty")
    history_rows = [{"meter_points": m} for m in history_maps]
    blind = synthetic.build_blind_batch()[10]  # BLIND-P01 (biased)

    samples, coords, residual, threshold, digest = reconstruct(history_rows, blind.maps["empty"])
    scorer = PressureScorer(history_maps)
    samples2, coords2, residual2 = scorer.reconstruct(blind.maps["empty"])

    assert residual == pytest.approx(residual2, rel=1e-12)
    assert threshold == pytest.approx(scorer.threshold, rel=1e-12)
    assert samples == pytest.approx(samples2, rel=1e-12)
    assert coords == pytest.approx(coords2, rel=1e-12)
    assert len(digest) == 64


def test_blind_maps_never_refit_the_reference_model():
    """Scorers are constructed from calibration maps only; scoring blind maps
    must not change the fitted threshold."""
    refs = {s: synthetic.calibration_maps(s) for s in ("empty", "loaded")}
    scorers = fit_reference_scorers(refs)
    before = {s: sc.threshold for s, sc in scorers.items()}
    batch = synthetic.build_blind_batch()
    for line in default_candidate_lines(scorers):
        evaluate_line(line, batch, scorers)
    after = {s: sc.threshold for s, sc in scorers.items()}
    assert before == after


# --------------------------------------------------------------------------- #
# Frozen scenario golden result (the actual work-order decision)
# --------------------------------------------------------------------------- #
def _summary_by_version(decision):
    return {r.line.version: r.summary() for r in decision.reports}


def test_frozen_batch_decision_matches_work_order_rules():
    decision = run_blind_review()
    summaries = _summary_by_version(decision)

    assert decision.action == "switch"
    assert decision.selected_version == "LX-STRICT-055"
    assert decision.reason == "tradeoff_safety_first"
    assert set(decision.frontier_versions) == {"LX-STRICT-055", "LX-LOOSE-070"}

    strict = summaries["LX-STRICT-055"]
    assert (strict["wrong_release"], strict["wrong_block"]) == (0, 1)
    assert strict["wrong_block_pads"] == ["BLIND-Z10"]
    assert strict["caps_met"] is True

    old = summaries["LX-OLD"]
    assert (old["wrong_release"], old["wrong_block"]) == (1, 1)
    assert old["wrong_release_pads"] == ["BLIND-P01"]
    assert old["wrong_block_pads"] == ["BLIND-Z10"]
    assert old["caps_met"] is True  # wr=1 is exactly the per-ten cap

    loose = summaries["LX-LOOSE-070"]
    assert (loose["wrong_release"], loose["wrong_block"]) == (1, 0)
    assert loose["caps_met"] is True

    wide = summaries["LX-WIDE-080"]
    assert wide["wrong_release"] == 3
    assert wide["wrong_release_cap_ok"] is False
    assert wide["caps_met"] is False

    # The chosen line releases every 正压 except the borderline Z10 and blocks
    # every 偏压 under the two-state AND rule.
    chosen = next(r for r in decision.reports if r.line.version == "LX-STRICT-055")
    by_code = {s.code: s for s in chosen.scores}
    assert by_code["BLIND-Z10"].released is False
    assert all(by_code[f"BLIND-Z{i:02d}"].released for i in range(1, 10))
    assert all(not by_code[f"BLIND-P{i:02d}"].released for i in range(1, 11))


def test_every_candidate_has_separate_two_state_cutoffs():
    scorers = fit_reference_scorers(
        {"empty": synthetic.calibration_maps("empty"),
         "loaded": synthetic.calibration_maps("loaded")}
    )
    lines = default_candidate_lines(scorers)
    assert len(lines) == 4
    old = next(line for line in lines if line.is_old)
    assert old.empty_cutoff == pytest.approx(scorers["empty"].threshold, abs=1e-4)
    assert old.loaded_cutoff == pytest.approx(scorers["loaded"].threshold, abs=1e-4)
    for line in lines:
        assert line.empty_cutoff > 0 and line.loaded_cutoff > 0
        snapshot = line.snapshot()
        assert set(snapshot) == {"version", "profile", "empty_cutoff", "loaded_cutoff"}


# --------------------------------------------------------------------------- #
# Policy branches with hand-built reports
# --------------------------------------------------------------------------- #
def _report(version, wrong_release, wrong_block, *, n_biased=10, n_positive=10,
            is_old=False, cutoff=0.6):
    scores = []
    for i in range(n_biased):
        released = i < wrong_release  # first wrong_release biased pads are let out
        scores.append(PadScore(
            code=f"B{i:02d}", label=synthetic.LABEL_BIASED,
            empty_residual=0.1 if released else 0.9,
            loaded_residual=0.1 if released else 0.9,
            empty_pass=released, loaded_pass=released, released=released,
        ))
    for i in range(n_positive):
        released = i >= wrong_block  # first wrong_block positive pads are blocked
        scores.append(PadScore(
            code=f"Z{i:02d}", label=synthetic.LABEL_POSITIVE,
            empty_residual=0.1 if released else 0.9,
            loaded_residual=0.1 if released else 0.9,
            empty_pass=released, loaded_pass=released, released=released,
        ))
    line = LineSet(version=version, profile="P", empty_cutoff=cutoff,
                   loaded_cutoff=cutoff, is_old=is_old)
    return LineReport(line=line, scores=scores)


def test_caps_are_rate_based_per_ten():
    at_cap = _report("X", wrong_release=2, wrong_block=4, n_biased=20, n_positive=20)
    release_ok, block_ok = at_cap.caps()
    assert release_ok is True   # 2/20 == 1/10
    assert block_ok is True     # 4/20 == 2/10
    over = _report("X", wrong_release=3, wrong_block=5, n_biased=20, n_positive=20)
    assert over.caps_met is False


def test_all_candidates_exceed_caps_keeps_old_version():
    reports = [
        _report("LX-OLD", wrong_release=5, wrong_block=0, is_old=True),
        _report("X-TIGHT", wrong_release=0, wrong_block=5),
        _report("X-LOOSE", wrong_release=4, wrong_block=0),
    ]
    decision = choose_line(reports)
    assert decision.action == "keep_old"
    assert decision.selected_version == "LX-OLD"
    assert decision.reason == "all_candidates_exceed_caps"


def test_unique_pareto_winner_is_selected():
    reports = [
        _report("LX-OLD", wrong_release=1, wrong_block=2, is_old=True),
        _report("X-BETTER", wrong_release=0, wrong_block=1),  # dominates OLD
    ]
    decision = choose_line(reports)
    assert decision.action == "switch"
    assert decision.selected_version == "X-BETTER"
    assert decision.reason == "pareto_best"


def test_genuine_tradeoff_uses_safety_first():
    reports = [
        _report("LX-STRICT", wrong_release=0, wrong_block=2),  # wb at cap
        _report("LX-LOOSE", wrong_release=1, wrong_block=0),
    ]
    decision = choose_line(reports)
    assert decision.action == "switch"
    assert decision.selected_version == "LX-STRICT"  # minimize 错放 first
    assert decision.reason == "tradeoff_safety_first"
    assert set(decision.frontier_versions) == {"LX-STRICT", "LX-LOOSE"}


def test_identical_counts_prefer_incumbent_old_line():
    reports = [
        _report("LX-OLD", wrong_release=0, wrong_block=1, is_old=True),
        _report("LX-NEW", wrong_release=0, wrong_block=1),
    ]
    decision = choose_line(reports)
    assert decision.action == "keep_old"
    assert decision.selected_version == "LX-OLD"
    assert decision.reason == "pareto_tie_keep_old"


def test_evaluation_applies_and_rule_and_counts():
    scorers = fit_reference_scorers(
        {"empty": synthetic.calibration_maps("empty"),
         "loaded": synthetic.calibration_maps("loaded")}
    )
    batch = synthetic.build_blind_batch()
    permissive = LineSet(version="T", profile=synthetic.HULL_PROFILE,
                         empty_cutoff=10.0, loaded_cutoff=10.0)  # every map passes
    report = evaluate_line(permissive, batch, scorers)
    assert report.wrong_release == 10  # all biased pads let out
    assert report.wrong_block == 0
    assert all(s.released for s in report.scores)
    tight = LineSet(version="T", profile=synthetic.HULL_PROFILE,
                    empty_cutoff=0.0, loaded_cutoff=0.0)  # no map passes
    report_tight = evaluate_line(tight, batch, scorers)
    assert report_tight.wrong_release == 0  # biased all blocked
    assert report_tight.wrong_block == 10    # positive all blocked
    assert not any(s.released for s in report_tight.scores)

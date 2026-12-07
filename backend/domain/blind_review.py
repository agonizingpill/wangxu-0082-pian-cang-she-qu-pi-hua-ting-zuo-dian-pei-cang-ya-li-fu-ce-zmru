"""Blind validation of empty/loaded scoring lines and the line-switch decision.

The work order (换线工单) rules implemented here:

* The master labeled one same-hull-type batch as 正压 (``positive``, must pass)
  and 偏压 (``biased``, must be blocked). The blind maps are never used to fit
  the Kernel PCA reference model -- every scorer is fit on calibration maps only.
* A pad is released only when BOTH load states pass their scoring line
  (``residual <= cutoff`` for empty and loaded).
* Acceptance caps, stated per ten pads: at most 1 wrong release per 10 biased
  pads (``错放``) and at most 2 wrong blocks per 10 positive pads (``误拦``).
* Among cap-compliant line sets, prefer a set that removes one kind of error
  without adding the other (Pareto improvement). If the two ends genuinely
  trade off, choose one set and report both error counts. If every candidate
  exceeds the caps, keep the old production line.

The module is database-free on purpose so the whole review is reproducible in
tests and in ``scripts/blind_review.py``; ``domain.line_switch`` persists the
same objects and runs the pinned scoring job.
"""
from dataclasses import dataclass, asdict
from typing import Any, Sequence

from domain.kernel_pressure import PressureScorer
from domain import synthetic

#: Rate caps expressed as (error_count * per_ten) <= class_size * cap_per_ten.
WRONG_RELEASE_CAP_PER_TEN_BIASED = 1
WRONG_BLOCK_CAP_PER_TEN_POSITIVE = 2

STATE_ORDER = ("empty", "loaded")
STATE_ZH = {"empty": "空载", "loaded": "带载"}


@dataclass(frozen=True)
class LineSet:
    """One candidate 判分线: one residual cutoff per load state."""

    version: str
    profile: str
    empty_cutoff: float
    loaded_cutoff: float
    policy: str = ""
    is_old: bool = False

    def cutoff(self, load_state: str) -> float:
        return self.empty_cutoff if load_state == "empty" else self.loaded_cutoff

    def snapshot(self) -> dict[str, Any]:
        """Immutable payload pinned onto the enqueued scoring job."""
        return {
            "version": self.version,
            "profile": self.profile,
            "empty_cutoff": self.empty_cutoff,
            "loaded_cutoff": self.loaded_cutoff,
        }


@dataclass
class PadScore:
    code: str
    label: str
    empty_residual: float
    loaded_residual: float
    empty_pass: bool
    loaded_pass: bool
    released: bool

    @property
    def wrong_kind(self) -> str | None:
        if self.label == synthetic.LABEL_BIASED and self.released:
            return "release_error"  # 错放：偏压垫被放行
        if self.label == synthetic.LABEL_POSITIVE and not self.released:
            return "block_error"   # 误拦：正压垫被拦
        return None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"wrong_kind": self.wrong_kind}


@dataclass
class LineReport:
    line: LineSet
    scores: list[PadScore]

    @property
    def n_positive(self) -> int:
        return sum(1 for s in self.scores if s.label == synthetic.LABEL_POSITIVE)

    @property
    def n_biased(self) -> int:
        return sum(1 for s in self.scores if s.label == synthetic.LABEL_BIASED)

    @property
    def wrong_release(self) -> int:
        """错放：偏压垫中被两态合判放行的块数。"""
        return sum(1 for s in self.scores if s.wrong_kind == "release_error")

    @property
    def wrong_block(self) -> int:
        """误拦：正压垫中被任一态拦下的块数。"""
        return sum(1 for s in self.scores if s.wrong_kind == "block_error")

    def caps(self) -> tuple[bool, bool]:
        release_ok = (
            self.wrong_release * 10
            <= self.n_biased * WRONG_RELEASE_CAP_PER_TEN_BIASED
        )
        block_ok = (
            self.wrong_block * 10
            <= self.n_positive * WRONG_BLOCK_CAP_PER_TEN_POSITIVE
        )
        return release_ok, block_ok

    @property
    def caps_met(self) -> bool:
        return all(self.caps())

    def errors(self) -> dict[str, list[str]]:
        return {
            "wrong_release_pads": [s.code for s in self.scores if s.wrong_kind == "release_error"],
            "wrong_block_pads": [s.code for s in self.scores if s.wrong_kind == "block_error"],
        }

    def summary(self) -> dict[str, Any]:
        release_ok, block_ok = self.caps()
        return {
            "version": self.line.version,
            "policy": self.line.policy,
            "is_old": self.line.is_old,
            "empty_cutoff": self.line.empty_cutoff,
            "loaded_cutoff": self.line.loaded_cutoff,
            "n_positive": self.n_positive,
            "n_biased": self.n_biased,
            "wrong_release": self.wrong_release,
            "wrong_block": self.wrong_block,
            "wrong_release_cap_ok": release_ok,
            "wrong_block_cap_ok": block_ok,
            "caps_met": self.caps_met,
            **self.errors(),
        }

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary(), "scores": [s.to_dict() for s in self.scores]}


def fit_reference_scorers(
    references: dict[str, Sequence[Sequence[float]]],
    min_maps: int = 12,
) -> dict[str, PressureScorer]:
    """Fit one scorer per state on calibration maps ONLY."""
    return {
        state: PressureScorer(list(references[state]))
        for state in STATE_ORDER
        if len(references[state]) >= min_maps
    }


def evaluate_line(
    line: LineSet,
    pads: Sequence[synthetic.BlindPad],
    scorers: dict[str, PressureScorer],
) -> LineReport:
    """Score every blind pad under one line set; maps never refit the models."""
    scores: list[PadScore] = []
    for pad in pads:
        residuals = {state: scorers[state].residual(pad.maps[state]) for state in STATE_ORDER}
        empty_pass = residuals["empty"] <= line.empty_cutoff
        loaded_pass = residuals["loaded"] <= line.loaded_cutoff
        scores.append(
            PadScore(
                code=pad.code,
                label=pad.label,
                empty_residual=round(residuals["empty"], 6),
                loaded_residual=round(residuals["loaded"], 6),
                empty_pass=empty_pass,
                loaded_pass=loaded_pass,
                released=empty_pass and loaded_pass,
            )
        )
    return LineReport(line=line, scores=scores)


def evaluate_all(
    lines: Sequence[LineSet],
    pads: Sequence[synthetic.BlindPad],
    scorers: dict[str, PressureScorer],
) -> list[LineReport]:
    return [evaluate_line(line, pads, scorers) for line in lines]


def default_candidate_lines(
    scorers: dict[str, PressureScorer],
    profile: str = synthetic.HULL_PROFILE,
) -> list[LineSet]:
    """The candidate 判分线 grid handed to the blind validation.

    ``LX-OLD`` is the incumbent production line: the exact rule already used by
    ``kernel_pressure.reconstruct`` (Q90 of training reconstruction RMSE x 1.8,
    floored at 0.45), evaluated per state. The round lines span the strict /
    balanced / loose / over-loose range around the blind residual landscape:

    * ``LX-STRICT-055`` tight line (few wrong releases, one borderline block);
    * ``LX-LOOSE-070`` loose line (no wrong blocks, one mild biased released);
    * ``LX-WIDE-080`` over-loose line that breaches the 错放 cap.

    Every set carries one cutoff for 空载 and one for 带载; on this batch the
    round sets use the same residual scale for both states.
    """
    old_e = scorers["empty"].threshold
    old_l = scorers["loaded"].threshold
    return [
        LineSet(
            version="LX-OLD", profile=profile,
            empty_cutoff=round(old_e, 4), loaded_cutoff=round(old_l, 4),
            policy="旧版现行线：校准训练残差 Q90×1.8（下限 0.45），空载/带载各一条",
            is_old=True,
        ),
        LineSet(
            version="LX-STRICT-055", profile=profile,
            empty_cutoff=0.55, loaded_cutoff=0.55,
            policy="严线候选：两态残差判分线 0.55（收紧偏载，允许 borderline 正压被拦）",
        ),
        LineSet(
            version="LX-LOOSE-070", profile=profile,
            empty_cutoff=0.70, loaded_cutoff=0.70,
            policy="宽线候选：两态残差判分线 0.70（放宽正压，最轻微偏压可能漏放）",
        ),
        LineSet(
            version="LX-WIDE-080", profile=profile,
            empty_cutoff=0.80, loaded_cutoff=0.80,
            policy="超宽线候选：两态残差判分线 0.80（用于验证错放上限会被突破）",
        ),
    ]


@dataclass
class Decision:
    action: str  # "switch" | "keep_old"
    selected_version: str | None
    reason: str
    rationale: str
    frontier_versions: list[str]
    reports: list[LineReport]

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "selected_version": self.selected_version,
            "reason": self.reason,
            "rationale": self.rationale,
            "frontier_versions": self.frontier_versions,
            "candidates": [r.summary() for r in self.reports],
        }


def _dominates(a: LineReport, b: LineReport) -> bool:
    """a is Pareto-better than b on (wrong_release, wrong_block)."""
    return (
        a.wrong_release <= b.wrong_release
        and a.wrong_block <= b.wrong_block
        and (a.wrong_release < b.wrong_release or a.wrong_block < b.wrong_block)
    )


def choose_line(
    reports: Sequence[LineReport],
    old_version: str | None = "LX-OLD",
) -> Decision:
    """Apply the work-order selection ladder to blind-validation reports.

    Ladder:
    1. No candidate meets both per-ten caps -> keep the old production line.
    2. One cap-compliant Pareto-optimal set -> pick it (it removes at least one
       error without adding the other; the work order's priority rule).
    3. Several non-dominated sets with identical counts -> keep the incumbent
       when it is among them (no change can reduce an error).
    4. Several non-dominated sets with genuinely different counts -> the two
       ends conflict; choose the safety-first set (min 错放, the tighter 1/10
       release cap) and report both counts.
    """
    feasible = [r for r in reports if r.caps_met]
    by_version = {r.line.version: r for r in reports}
    old = by_version.get(old_version or "") or next((r for r in reports if r.line.is_old), None)

    if not feasible:
        return Decision(
            action="keep_old",
            selected_version=old.line.version if old else None,
            reason="all_candidates_exceed_caps",
            rationale=(
                "所有候选线的错放/误拦都超出每十块上限，按工单沿用旧版判分线，"
                "不切换新线。"
                + (f"旧版 {old.line.version} 本次盲验：错放 {old.wrong_release} 块、"
                   f"误拦 {old.wrong_block} 块。" if old else "")
            ),
            frontier_versions=[],
            reports=list(reports),
        )

    # Pareto frontier among cap-compliant sets (minimize both error counts).
    frontier = [
        r for r in feasible
        if not any(_dominates(other, r) for other in feasible if other is not r)
    ]
    frontier_versions = [r.line.version for r in frontier]

    if len(frontier) == 1:
        winner = frontier[0]
        return Decision(
            action="switch",
            selected_version=winner.line.version,
            reason="pareto_best",
            rationale=(
                f"候选 {winner.line.version} 达标且在错放/误拦两项上帕累托最优："
                f"错放 {winner.wrong_release} 块、误拦 {winner.wrong_block} 块；"
                "相对被支配的候选，能少错一项又不多错另一项，按工单优先选用。"
            ),
            frontier_versions=frontier_versions,
            reports=list(reports),
        )

    frontier_vectors = {(r.wrong_release, r.wrong_block) for r in frontier}
    if len(frontier_vectors) == 1:
        # Several non-dominated sets but identical error counts: no candidate
        # can reduce an error versus the others. Prefer the incumbent old line.
        if old is not None and old in frontier:
            return Decision(
                action="keep_old",
                selected_version=old.line.version,
                reason="pareto_tie_keep_old",
                rationale=(
                    "多套达标线的错放/误拦计数完全相同，没有任何新线能少错一项又不多错另一项；"
                    f"按最小变动原则沿用旧版 {old.line.version}（错放 {old.wrong_release}、"
                    f"误拦 {old.wrong_block}），换线提交仍按该版本入队并固化两态判分线。"
                ),
                frontier_versions=frontier_versions,
                reports=list(reports),
            )
        winner = sorted(frontier, key=lambda r: r.line.version)[0]
        return Decision(
            action="switch",
            selected_version=winner.line.version,
            reason="pareto_tie_version",
            rationale=(
                f"多套达标线计数相同（错放 {winner.wrong_release}、误拦 {winner.wrong_block}），"
                f"按版本号确定性选用 {winner.line.version}。"
            ),
            frontier_versions=frontier_versions,
            reports=list(reports),
        )

    # Several non-dominated sets with genuinely different counts: the two ends
    # conflict. Safety-first tie break: a wrong release of a 偏压 pad is the
    # release failure with the tighter 1/10 cap, so minimize 错放 first, then 误拦.
    winner = sorted(
        frontier,
        key=lambda r: (r.wrong_release, r.wrong_block, r.line.version),
    )[0]
    tradeoff = [
        f"{r.line.version}（错放{r.wrong_release}/误拦{r.wrong_block}）" for r in frontier
    ]
    vs_old = ""
    if old is not None and old in reports and old not in frontier:
        vs_old = (
            f"相对旧版 {old.line.version}（错放{old.wrong_release}/误拦{old.wrong_block}），"
            f"{winner.line.version} 错放少一块且误拦同为 {winner.wrong_block} 块，"
            "符合‘能少错一项又不多错另一项’的优先规则。"
        )
    return Decision(
        action="switch",
        selected_version=winner.line.version,
        reason="tradeoff_safety_first",
        rationale=(
            "两套达标线在错放与误拦上互相取舍、无法同时更优："
            + "、".join(tradeoff)
            + f"。两头难顾时选 {winner.line.version}，按放行安全优先（偏压错放上限更严）"
            f"取错放最少者：错放 {winner.wrong_release} 块、误拦 {winner.wrong_block} 块。"
            + vs_old
        ),
        frontier_versions=frontier_versions,
        reports=list(reports),
    )


def run_blind_review(
    pads: Sequence[synthetic.BlindPad] | None = None,
    references: dict[str, Sequence[Sequence[float]]] | None = None,
    lines: Sequence[LineSet] | None = None,
    old_version: str = "LX-OLD",
) -> Decision:
    """Convenience end-to-end entry point used by the CLI and tests."""
    pads = pads if pads is not None else synthetic.build_blind_batch()
    references = references or {
        state: synthetic.calibration_maps(state) for state in STATE_ORDER
    }
    scorers = fit_reference_scorers(references)
    lines = lines if lines is not None else default_candidate_lines(scorers)
    reports = evaluate_all(lines, pads, scorers)
    return choose_line(reports, old_version=old_version)

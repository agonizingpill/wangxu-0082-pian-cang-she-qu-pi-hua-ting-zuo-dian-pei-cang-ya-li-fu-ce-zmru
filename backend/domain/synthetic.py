"""Deterministic synthetic bench maps for the pressure-review workspace.

The whole workspace uses synthetic bench data (see the project README): the 24
six-point calibration maps per load state are the training/reference set, and
the blind batch below is the same hull profile whose pads the line master already
judged as 正压 (``positive``, normal pressure distribution) or 偏压
(``biased``, left-side offset anomaly).

The blind maps are generated here for the offline blind review and are imported
into the database by ``line_switch.install_blind_scenario``. They are scored only
against models fitted on :func:`calibration_points`; they never enter training.

The batch is a fixed, reproducible bench scenario (seed below): ten 正压 pads
``BLIND-Z01..Z10`` and ten 偏压 pads ``BLIND-P01..P10``. Nine positive pads sit
inside the calibration envelope; ``BLIND-Z10`` is a high-spread but still normal
pad that sits near a strict line. The biased pads carry the README's left-side
anomaly with a severity ladder, including two mild cases that create the
strict-vs-loose scoring-line trade-off the work order asks to resolve.
"""
import random
from dataclasses import dataclass, field

HULL_PROFILE = "SEAT-DECK"
HULL_CODE = "KAYAK-BR7"

#: Master labels handed down by the line master (师傅判过的正压/偏压).
LABEL_POSITIVE = "positive"  # 正压：分布正常，两态应判通过、应予放行
LABEL_BIASED = "biased"      # 偏压：左侧异常偏载，两态合判应拦截

LABEL_ZH = {LABEL_POSITIVE: "正压", LABEL_BIASED: "偏压"}

BATCH_CODE = "BLIND-B20261207"
BLIND_SEED = 20261207
N_POSITIVE = 10
N_BIASED = 10
POINT_COUNT = 6

EMPTY_BASE = [6, 5, 6, 5, 5, 6]
LOADED_BASE = [120, 114, 138, 132, 111, 107]

#: Controlled profile of the one high-spread positive pad (BLIND-Z10), applied
#: to the empty-state map as a centered spread pattern (not a left bias).
Z10_EMPTY_BUMP_SCALE = 1.35
Z10_EMPTY_BUMP_PATTERN = [1.0, -0.8, 0.55, -0.55, 0.85, -0.85]

#: Mild left-anomaly strengths for the two least severe biased pads.
P01_EMPTY_ANOMALY = 0.55
P01_LOADED_ANOMALY = 5.2
P02_EMPTY_ANOMALY = 1.5
P02_LOADED_ANOMALY = 6.4


def calibration_points(load_state: str, i: int) -> list[float]:
    """The i-th calibration map (0-based) for one load state.

    Kept numerically identical to the original ``domain.seed`` generator so the
    seeded reference tables and the offline review share exactly one source.
    """
    base = EMPTY_BASE if load_state == "empty" else LOADED_BASE
    a = (i % 7 - 3) * 0.52
    b = (i * 5 % 11 - 5) * 0.37
    if load_state == "empty":
        noise = [a, b, a + b, -a + b, a - b, -a]
    else:
        noise = [a * 3, b * 4, (a + b) * 3, (-a + b) * 3, (a - b) * 3, -a * 4]
    return [round(x + y, 3) for x, y in zip(base, noise, strict=True)]


def calibration_maps(load_state: str, count: int = 24) -> list[list[float]]:
    return [calibration_points(load_state, i) for i in range(count)]


@dataclass(frozen=True)
class BlindPad:
    code: str
    label: str
    maps: dict[str, list[float]] = field(default_factory=dict)


def _positive_maps(rng: random.Random, index: int) -> dict[str, list[float]]:
    empty = [round(b + rng.uniform(-0.85, 0.85), 3) for b in EMPTY_BASE]
    loaded = [round(b + rng.uniform(-2.6, 2.6), 3) for b in LOADED_BASE]
    if index == N_POSITIVE - 1:
        # BLIND-Z10: a normal but high-spread pad; the empty-state spread pushes
        # its standardized residual into the borderline band (~0.65).
        empty = [
            round(point + Z10_EMPTY_BUMP_SCALE * pattern, 3)
            for point, pattern in zip(empty, Z10_EMPTY_BUMP_PATTERN, strict=True)
        ]
    return {"empty": empty, "loaded": loaded}


def _biased_maps(rng: random.Random, index: int) -> dict[str, list[float]]:
    jitter_empty = [rng.uniform(-1.0, 1.0) for _ in range(POINT_COUNT)]
    jitter_loaded = [rng.uniform(-3.0, 3.0) for _ in range(POINT_COUNT)]

    if index == 0:
        # BLIND-P01: mildest offset, sits just under the incumbent line so a
        # loose/old line can wrongly release it (the 错放 trade-off case).
        empty_left, loaded_left = P01_EMPTY_ANOMALY, P01_LOADED_ANOMALY
        severity = 0.6
    elif index == 1:
        # BLIND-P02: mild-moderate offset, above the 0.70 loose line but below
        # the 0.80 wide line.
        empty_left, loaded_left = P02_EMPTY_ANOMALY, P02_LOADED_ANOMALY
        severity = 0.7167
    else:
        severity = 0.6 + 1.05 * index / 9.0
        empty_left = 1.35 * severity
        loaded_left = 10.0 * severity

    anomaly_empty = [
        -empty_left, -empty_left * 0.72, 0.25 * severity, 0.15 * severity,
        0.0, 0.2 * severity,
    ]
    anomaly_loaded = [
        -loaded_left, -loaded_left * 0.70, 2.2 * severity, 1.6 * severity,
        0.0, 2.0 * severity,
    ]
    empty = [
        round(b + j + a, 3)
        for b, j, a in zip(EMPTY_BASE, jitter_empty, anomaly_empty, strict=True)
    ]
    loaded = [
        round(b + j + a, 3)
        for b, j, a in zip(LOADED_BASE, jitter_loaded, anomaly_loaded, strict=True)
    ]
    return {"empty": empty, "loaded": loaded}


def build_blind_batch(seed: int = BLIND_SEED) -> list[BlindPad]:
    """Return the master-labeled blind batch in stable code order.

    Codes: ``BLIND-Z01..Z10`` for 正压 (zheng) and ``BLIND-P01..P10`` for
    偏压 (pian). The RNG draw order is fixed (all positive pads first, then
    biased; empty jitter before loaded jitter per pad) so every review
    reproduces the same maps and counts.
    """
    rng = random.Random(seed)
    pads: list[BlindPad] = []
    for i in range(N_POSITIVE):
        pads.append(
            BlindPad(code=f"BLIND-Z{i + 1:02d}", label=LABEL_POSITIVE,
                     maps=_positive_maps(rng, i))
        )
    for i in range(N_BIASED):
        pads.append(
            BlindPad(code=f"BLIND-P{i + 1:02d}", label=LABEL_BIASED,
                     maps=_biased_maps(rng, i))
        )
    return pads

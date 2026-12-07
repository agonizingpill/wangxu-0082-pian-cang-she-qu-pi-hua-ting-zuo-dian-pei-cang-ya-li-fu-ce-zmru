#!/usr/bin/env python3
"""Run the blind scoring-line review offline and write the decision report.

This entry point needs no PostgreSQL/Redis: it rebuilds the same deterministic
calibration maps (training set) and the master-labeled blind batch shipped in
``domain.synthetic``, fits the RBF Kernel PCA scorers on calibration maps only,
evaluates every candidate line set with the two-state AND release rule and the
per-ten caps, and applies the work-order selection policy.

Outputs:
  artifacts/blind_line_review.json   full machine-readable results
  artifacts/BLIND_LINE_DECISION.md   human-readable report
  BLIND_LINE_DECISION.md             same report at the repository root
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

from domain import synthetic  # noqa: E402
from domain.blind_review import run_blind_review  # noqa: E402


def render_markdown(decision) -> str:
    lines: list[str] = []
    lines.append("# 换线盲验决策报告（空载 + 带载判分线）")
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    lines.append(f"- 艇型剖面：`{synthetic.HULL_PROFILE}`（同艇型 KAYAK-BR7）")
    lines.append(f"- 盲验批次：`{synthetic.BATCH_CODE}`，"
                 f"正压 {synthetic.N_POSITIVE} 块、偏压 {synthetic.N_BIASED} 块（师傅已判标签）")
    lines.append("- 训练集：每状态 24 组六点校准图（`pressure_references`）；"
                 "**盲验垫测图不进训练**，Kernel PCA 仅在校准图上拟合。")
    lines.append("- 放行规则：空载、带载两态残差均不超过该版本判分线才放行（两态都过才算放行）。")
    lines.append("- 上限：每 10 块偏压垫最多错放 1 块；每 10 块正压垫最多误拦 2 块。")
    lines.append("")
    lines.append("## 候选判分线盲验结果")
    lines.append("")
    lines.append("| 版本 | 空载线 | 带载线 | 错放（偏压放行） | 误拦（正压拦截） | 上限判定 |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for report in decision.reports:
        s = report.summary()
        cap = "达标" if s["caps_met"] else (
            "超标：" + "、".join(
                (["错放率"] if not s["wrong_release_cap_ok"] else [])
                + (["误拦率"] if not s["wrong_block_cap_ok"] else [])
            )
        )
        wr_pads = "、".join(s["wrong_release_pads"]) or "—"
        wb_pads = "、".join(s["wrong_block_pads"]) or "—"
        lines.append(
            f"| `{s['version']}`{'（旧版）' if s['is_old'] else ''} "
            f"| {s['empty_cutoff']} | {s['loaded_cutoff']} "
            f"| {s['wrong_release']}（{wr_pads}） | {s['wrong_block']}（{wb_pads}） | {cap} |"
        )
    lines.append("")
    lines.append("## 选型结论")
    lines.append("")
    lines.append(f"- 动作：**{decision.action}**；选用版本：**`{decision.selected_version}`**；"
                 f"决策路径：`{decision.reason}`")
    lines.append(f"- 帕累托前沿：{', '.join(f'`{v}`' for v in decision.frontier_versions) or '无'}")
    lines.append(f"- 说明：{decision.rationale}")
    chosen = next(r for r in decision.reports if r.line.version == decision.selected_version)
    lines.append("")
    lines.append(f"## 选用线 `{chosen.line.version}` 逐垫两态判分")
    lines.append("")
    lines.append("| 垫号 | 师傅标签 | 空载残差 | 空载过线 | 带载残差 | 带载过线 | 合判放行 | 差错 |")
    lines.append("|---|---|---:|:---:|---:|:---:|:---:|---|")
    for score in chosen.scores:
        label_zh = synthetic.LABEL_ZH[score.label]
        wrong = {"release_error": "错放", "block_error": "误拦", None: "—"}[score.wrong_kind]
        lines.append(
            f"| `{score.code}` | {label_zh} | {score.empty_residual:.4f} "
            f"| {'过' if score.empty_pass else '拦'} | {score.loaded_residual:.4f} "
            f"| {'过' if score.loaded_pass else '拦'} "
            f"| {'放行' if score.released else '拦截'} | {wrong} |"
        )
    lines.append("")
    lines.append("## 提交与版本固化")
    lines.append("")
    lines.append(
        "换线与判分通过 `POST /line-switch`（`{\"version\": \""
        + decision.selected_version + "\"}` 或 `{\"auto\": true}`）在同一事务提交："
        "激活版本并把该版本空载/带载 cutoff 快照写入 `score_line_switch` 任务载荷；"
        "worker 及 `POST /line-switch/orders/{id}/retry` 重试均按入队快照判两态，"
        "之后修改现行线或重试都不会改换这套线。"
    )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    decision = run_blind_review()
    markdown = render_markdown(decision)

    artifacts = REPO_ROOT / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "batch": synthetic.BATCH_CODE,
        "profile": synthetic.HULL_PROFILE,
        "decision": decision.to_dict(),
        "line_reports": [report.to_dict() for report in decision.reports],
    }
    (artifacts / "blind_line_review.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (artifacts / "BLIND_LINE_DECISION.md").write_text(markdown, encoding="utf-8")
    (REPO_ROOT / "BLIND_LINE_DECISION.md").write_text(markdown, encoding="utf-8")

    print(markdown)
    print("\n[blind-review] JSON ->", artifacts / "blind_line_review.json")
    print("[blind-review] report ->", REPO_ROOT / "BLIND_LINE_DECISION.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

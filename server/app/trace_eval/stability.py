"""稳定性评测：pass^k 与效率分布。

为什么用 pass^k 而不是 pass@k：
  * pass@k：k 次采样里**一次**过就算过 —— 偏乐观，生产不可用。
  * pass^k：k 次采样**全部**过才算过 —— 接近生产要求。
  步骤多且脆弱的 Agent 在 pass@k 下能过关，在 pass^k 下会现原形，
  因为「全过」概率随步数指数下降。

步数与 token 看 P95 不看均值——生产事故来自尾部。
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Any, Callable

from .model import TraceVerdict


@dataclass
class StabilityReport:
    """一个任务在 k 次采样下的稳定性结论。"""

    task_id: int
    k: int
    samples: int
    passed_count: int
    pass_at_k: float
    pass_at_k_strict: float
    step_p50: float
    step_p95: float
    token_p50: float
    token_p95: float
    duration_p95: float
    verdict: str
    detail: str = ""
    per_sample: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "k": self.k,
            "samples": self.samples,
            "passed_count": self.passed_count,
            "pass_at_k": self.pass_at_k,
            "pass_at_k_strict": self.pass_at_k_strict,
            "step_p50": self.step_p50,
            "step_p95": self.step_p95,
            "token_p50": self.token_p50,
            "token_p95": self.token_p95,
            "duration_p95": self.duration_p95,
            "verdict": self.verdict,
            "detail": self.detail,
            "per_sample": self.per_sample,
        }


def _percentile(values: list[float], pct: float) -> float:
    """百分位。样本少时取最近秩，不做插值——避免小数点带来的虚假精度。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = max(1, min(len(ordered), int(round(pct / 100 * len(ordered) + 0.5))))
    return float(ordered[rank - 1])


def evaluate_stability(task_id: int, verdicts: list[TraceVerdict], k: int = 3) -> StabilityReport:
    """计算一个任务的 pass^k 与效率分布。

    `k` 是要求的「全过」次数；`samples` 是实际采样次数。
    采样不足 k 次时 pass^k 记为 None 语义（此处以 0.0 呈现并在 verdict 标注），
    不允许用不足的采样宣称稳定。
    """
    samples = len(verdicts)
    passed_count = sum(1 for v in verdicts if v.passed)

    pass_at_k = round(passed_count / samples, 4) if samples else 0.0
    # 严格 pass^k：前 k 次采样全过才算通过
    strict_ok = 0
    if samples >= k:
        window = verdicts[:k]
        strict_ok = 1 if all(v.passed for v in window) else 0
        pass_at_k_strict = float(strict_ok)
    else:
        pass_at_k_strict = 0.0

    steps = [float(v.step_count) for v in verdicts]
    tokens = [float(v.total_tokens) for v in verdicts]
    durations = [float(v.duration_ms) for v in verdicts]

    step_p50 = _percentile(steps, 50)
    step_p95 = _percentile(steps, 95)
    token_p50 = _percentile(tokens, 50)
    token_p95 = _percentile(tokens, 95)
    duration_p95 = _percentile(durations, 95)

    if samples < k:
        verdict = "insufficient_samples"
        detail = f"采样 {samples} 次，不足 k={k}，不得宣称稳定"
    elif strict_ok:
        verdict = "stable"
        detail = f"前 {k} 次采样全部通过"
    elif pass_at_k >= 0.8:
        verdict = "mostly_stable"
        detail = f"整体通过率 {pass_at_k:.0%}，但未达全过要求"
    elif pass_at_k >= 0.5:
        verdict = "flaky"
        detail = f"通过率 {pass_at_k:.0%}，存在明显抖动"
    else:
        verdict = "unstable"
        detail = f"通过率仅 {pass_at_k:.0%}"

    return StabilityReport(
        task_id=task_id, k=k, samples=samples, passed_count=passed_count,
        pass_at_k=pass_at_k, pass_at_k_strict=pass_at_k_strict,
        step_p50=step_p50, step_p95=step_p95,
        token_p50=token_p50, token_p95=token_p95,
        duration_p95=duration_p95,
        verdict=verdict, detail=detail,
        per_sample=[{"passed": v.passed, "step_count": v.step_count,
                     "total_tokens": v.total_tokens,
                     "primary": (v.primary.code.value if v.primary else None)}
                    for v in verdicts],
    )


def run_suite(task_verdicts: dict[int, list[TraceVerdict]], k: int = 3) -> dict[str, Any]:
    """跑一组任务的稳定性评测，输出汇总。

    汇总量化三件事：
      * 整体稳定率——多少任务在 k 次采样下全过；
      * 脆弱任务清单——哪些任务 pass^k 挂了，是优化的第一优先级；
      * 效率尾部——步数/token 的 P95，事故来自尾部。
    """
    reports = [evaluate_stability(tid, vs, k=k)
               for tid, vs in sorted(task_verdicts.items())]

    if not reports:
        return {"tasks": 0, "k": k, "summary": {}, "reports": []}

    strict_stable = [r for r in reports if r.verdict == "stable"]
    flaky = [r for r in reports if r.verdict in ("flaky", "unstable")]
    insufficient = [r for r in reports if r.verdict == "insufficient_samples"]

    return {
        "tasks": len(reports),
        "k": k,
        "summary": {
            "stable_tasks": len(strict_stable),
            "stable_rate": round(len(strict_stable) / len(reports), 4),
            "flaky_tasks": len(flaky),
            "insufficient_samples": len(insufficient),
            "mean_pass_at_k": round(
                statistics.fmean([r.pass_at_k for r in reports]), 4),
            "step_p95_max": max(r.step_p95 for r in reports),
            "token_p95_max": max(r.token_p95 for r in reports),
            "duration_p95_max": max(r.duration_p95 for r in reports),
        },
        "flaky_task_ids": [r.task_id for r in flaky],
        "reports": [r.as_dict() for r in reports],
    }

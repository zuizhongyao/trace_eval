"""评测主流程：Trace → 断言 → 归因 → 结论。

以及报告输出。报告是给人和 CI 看的，所以必须同时给出：
  * 结论（通过与否）；
  * 首要归因与修复归属；
  * 断言明细；
  * 归因分布——回答「下一版该优化什么」。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .assertions import assertion_summary, run_assertions
from .attribution import attribute_trace, summarize_attribution
from .guard_state import (
    GUARD_EFFECTIVE,
    check_attribution_against_injection,
    detect_guard_state,
)
from .model import Trace, TraceVerdict, dumps


@dataclass
class EvalResult:
    """一次评测运行的完整结果。"""

    verdicts: list[TraceVerdict]
    report: dict[str, Any]

    @property
    def ok(self) -> bool:
        return all(v.passed for v in self.verdicts)

    def as_dict(self) -> dict[str, Any]:
        return self.report


def evaluate_trace(trace: Trace) -> TraceVerdict:
    """评测单条轨迹：跑断言 + 做归因，得出结论。

    防护状态参与判定：**防护生效的轨迹不算失败**——
    置信度门拦下、矛盾检测转人工、审批闸挂起，都是系统的正确行为。
    把防护正常工作判成失败，评测器就失去了区分能力。
    """
    assertions = run_assertions(trace)
    attributions = attribute_trace(trace)
    guard = detect_guard_state(trace)

    error_failed = [a for a in assertions if not a.passed and a.severity == "error"]
    passed = not error_failed and not attributions

    # 防护生效但仍有错误断言时，仍算不通过（防护点本身不是豁免）。
    # 防护生效且无错误断言时，即使存在归因也不算失败——
    # 例如低置信度被门拦下，归因记录了「证据不足」，但结论没造成后果。
    if guard.effective and not error_failed:
        passed = True

    verdict = TraceVerdict(
        trace_id=trace.trace_id,
        task_id=trace.task_id,
        passed=passed,
        assertions=assertions,
        attributions=attributions,
        step_count=trace.step_count,
        total_tokens=trace.total_tokens,
        duration_ms=trace.total_duration_ms,
    )
    verdict.guard = guard
    verdict.injection_check = check_attribution_against_injection(trace, verdict)
    return verdict


def evaluate_traces(traces: Iterable[Trace]) -> EvalResult:
    """评测一批轨迹并生成报告。"""
    verdicts = [evaluate_trace(t) for t in traces]
    report = build_report(verdicts)
    return EvalResult(verdicts=verdicts, report=report)


def build_report(verdicts: list[TraceVerdict]) -> dict[str, Any]:
    """生成评测报告。"""
    if not verdicts:
        return {
            "total": 0,
            "passed": 0,
            "failed": 0,
            "pass_rate": 0.0,
            "attribution": {},
            "assertions": {},
            "note": "无轨迹输入",
        }

    all_assertions = [a for v in verdicts for a in v.assertions]
    all_attributions = [a for v in verdicts for a in v.attributions]

    passed = sum(1 for v in verdicts if v.passed)
    steps = sorted(v.step_count for v in verdicts)
    tokens = sorted(v.total_tokens for v in verdicts)

    def pct(values: list[int], p: float) -> float:
        if not values:
            return 0.0
        if len(values) == 1:
            return float(values[0])
        rank = max(1, min(len(values), int(round(p / 100 * len(values) + 0.5))))
        return float(values[rank - 1])

    failure_owner = summarize_attribution(all_attributions)["by_fix_owner"]

    return {
        "total": len(verdicts),
        "passed": passed,
        "failed": len(verdicts) - passed,
        "pass_rate": round(passed / len(verdicts), 4),
        "efficiency": {
            "step_p50": pct(steps, 50),
            "step_p95": pct(steps, 95),
            "token_p50": pct(tokens, 50),
            "token_p95": pct(tokens, 95),
        },
        "assertions": assertion_summary(all_assertions),
        "attribution": summarize_attribution(all_attributions),
        "fix_owner_distribution": failure_owner,
        "failed_traces": [
            {
                "trace_id": v.trace_id,
                "task_id": v.task_id,
                "primary_code": v.primary.code.value if v.primary else None,
                "primary_family": v.primary.family.value if v.primary else None,
                "fix_owner": v.fix_owner,
                "confidence": v.primary.confidence if v.primary else 0.0,
                "evidence": list(v.primary.evidence) if v.primary else [],
                "failed_assertions": [a.name for a in v.failed_assertions],
                "step_count": v.step_count,
                "total_tokens": v.total_tokens,
            }
            for v in verdicts if not v.passed
        ],
        "note": ("轨迹层指标不等于端到端业务指标；评测集来源与真实覆盖度需如实标注"),
    }


def render_markdown(report: dict[str, Any]) -> str:
    """把报告渲染成 Markdown，便于贴进文档或 PR。"""
    lines: list[str] = []
    lines.append("# 轨迹评测报告")
    lines.append("")
    lines.append(f"- 轨迹总数：**{report.get('total', 0)}**")
    lines.append(f"- 通过：**{report.get('passed', 0)}**　失败：**{report.get('failed', 0)}**")
    lines.append(f"- 通过率：**{report.get('pass_rate', 0):.2%}**")

    eff = report.get("efficiency") or {}
    if eff:
        lines.append(f"- 步数 P50/P95：**{eff.get('step_p50', 0):g} / {eff.get('step_p95', 0):g}**")
        lines.append(f"- token P50/P95：**{eff.get('token_p50', 0):g} / {eff.get('token_p95', 0):g}**")

    assertion = report.get("assertions") or {}
    if assertion:
        lines.append("")
        lines.append("## 断言")
        lines.append("")
        lines.append(f"共 {assertion.get('total', 0)} 条，通过 {assertion.get('passed', 0)}，"
                     f"失败 {assertion.get('failed', 0)}"
                     f"（error {assertion.get('error_failed', 0)} / warn {assertion.get('warn_failed', 0)}）")
        lines.append("")
        for item in assertion.get("failed_detail", []):
            lines.append(f"- `{item.get('name')}` — {item.get('message') or '未通过'}")

    attribution = report.get("attribution") or {}
    if attribution and attribution.get("total"):
        lines.append("")
        lines.append("## 归因分布")
        lines.append("")
        lines.append("| 失败类别 | 次数 | 修复归属 |")
        lines.append("|---|---:|---|")
        owner_by_code = {}
        for code, count in attribution.get("by_code", {}).items():
            owner_by_code[code] = count
        for code, count in list(attribution.get("by_code", {}).items()):
            lines.append(f"| `{code}` | {count} | — |")
        lines.append("")
        lines.append("### 按修复归属")
        lines.append("")
        for owner, count in attribution.get("by_fix_owner", {}).items():
            lines.append(f"- `{owner}`：{count}")

    failed = report.get("failed_traces") or []
    if failed:
        lines.append("")
        lines.append("## 失败轨迹")
        lines.append("")
        for item in failed:
            lines.append(f"### `{item.get('trace_id')}`")
            lines.append("")
            lines.append(f"- 首要归因：`{item.get('primary_code')}`"
                         f"（置信度 {item.get('confidence')}）")
            lines.append(f"- 修复归属：`{item.get('fix_owner')}`")
            lines.append(f"- 失败断言：{', '.join(item.get('failed_assertions') or []) or '无'}")
            for ev in item.get("evidence") or []:
                lines.append(f"  - 证据：{ev}")
            lines.append("")

    if report.get("note"):
        lines.append("---")
        lines.append(f"> {report['note']}")
    return "\n".join(lines)


def save_report(path: str | Path, report: dict[str, Any]) -> str:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dumps(report), encoding="utf-8")
    return str(target)


def save_markdown(path: str | Path, report: dict[str, Any]) -> str:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown(report), encoding="utf-8")
    return str(target)

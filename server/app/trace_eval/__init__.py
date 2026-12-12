"""轨迹评测与失败归因基线。

补上多智能体链路的**轨迹层**评测：把「这次为什么错了」变成可归因、
可回归、可门禁的工程结论。

诚实口径（重要）：
  * 内置评测集是人工编写的轨迹约束用例，**不是真实线上故障**；
    真实回归集需接入线上 badcase 后合并进来。
  * 归因是规则层判定，不是模型复核；规则集需随业务白名单维护。
  * 轨迹层指标 ≠ 端到端业务 GMV，业务收益只认分桶 A/B。
"""
from __future__ import annotations

from .assertions import ALL_ASSERTIONS, assertion_summary, run_assertions
from .attribution import attribute_span, attribute_trace, summarize_attribution
from .collector import build_trace, build_trace_from_task, span_from_row
from .dataset import EvalCase, EvalSuite, SuiteKind, build_suite
from .evidence import LAYER_DESCRIPTION, adjacent, describe as describe_layer
from .evaluator import (
    EvalResult,
    build_report,
    evaluate_trace,
    evaluate_traces,
    render_markdown,
    save_markdown,
    save_report,
)
from .gate import (
    ZERO_TOLERANCE_METRICS,
    build_metrics,
    evaluate_gate,
    load_baseline,
    save_baseline,
)
from .guard_state import (
    GUARD_BYPASSED,
    GUARD_EFFECTIVE,
    GUARD_NA,
    INJECTED_EXPECTATION,
    GuardState,
    check_attribution_against_injection,
    detect_guard_state,
)
from .model import (
    Attribution,
    EvidenceLayer,
    FailureCode,
    FailureFamily,
    Span,
    Trace,
    TraceVerdict,
    new_trace_id,
)
from .stability import evaluate_stability, run_suite
from .taxonomy import (
    FAILURE_SPEC,
    FAMILY_SPEC,
    describe,
    family_of,
    fix_owner,
    signal,
    taxonomy_table,
)

__all__ = [
    "ALL_ASSERTIONS", "Attribution", "EvalCase", "EvalResult", "EvalSuite",
    "EvidenceLayer", "FAILURE_SPEC", "FAMILY_SPEC", "FailureCode",
    "FailureFamily", "GUARD_BYPASSED", "GUARD_EFFECTIVE", "GUARD_NA",
    "GuardState", "INJECTED_EXPECTATION", "LAYER_DESCRIPTION", "Span",
    "SuiteKind", "Trace", "TraceVerdict", "ZERO_TOLERANCE_METRICS",
    "adjacent", "assertion_summary", "attribute_span", "attribute_trace",
    "build_metrics", "build_report", "build_suite", "build_trace",
    "build_trace_from_task", "check_attribution_against_injection", "describe",
    "describe_layer", "detect_guard_state", "evaluate_gate",
    "evaluate_stability", "evaluate_trace", "evaluate_traces",
    "family_of", "fix_owner", "load_baseline", "new_trace_id", "render_markdown",
    "run_assertions", "run_suite", "save_baseline", "save_markdown",
    "save_report", "signal", "span_from_row", "summarize_attribution",
    "taxonomy_table",
]

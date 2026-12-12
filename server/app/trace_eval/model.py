"""轨迹数据模型：Trace / Span / 证据层 / 失败分类。

设计原则：
  * Span 是执行链路上的一步，不是「模型的一次思考」——我们不猜模型内心，
    只记录它做了什么、收到了什么、产出了什么。
  * 每条归因必须带证据（evidence）与置信度，不允许出现无证据归因。
  * 字段与 OpenTelemetry GenAI 语义对齐，便于将来导出为标准 trace。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


def _now() -> float:
    return time.time()


def new_trace_id() -> str:
    return "tr-" + uuid.uuid4().hex[:16]


# ---------------------------------------------------------------- 证据层
class EvidenceLayer(str, Enum):
    """轨迹的四个观察层。归因只在相邻层之间比较契约。"""

    TASK_INPUT = "task_input"
    MODEL_DECISION = "model_decision"
    TOOL_RESPONSE = "tool_response"
    ENVIRONMENT_RESULT = "environment_result"


LAYER_ORDER: tuple[EvidenceLayer, ...] = (
    EvidenceLayer.TASK_INPUT,
    EvidenceLayer.MODEL_DECISION,
    EvidenceLayer.TOOL_RESPONSE,
    EvidenceLayer.ENVIRONMENT_RESULT,
)


# ---------------------------------------------------------------- 失败分类
class FailureFamily(str, Enum):
    PLANNING = "planning"
    TOOL = "tool"
    RETRIEVAL = "retrieval"
    REASONING = "reasoning"
    ENVIRONMENT = "environment"
    EXPECTATION = "expectation"
    NONE = "none"


class FailureCode(str, Enum):
    """16 类失败。每类对应明确的修复归属，避免把工具的锅算给模型。"""

    # 规划族
    P1_TASK_MISREAD = "P1_task_misread"
    P2_PLANNING_REDUNDANT = "P2_planning_redundant"
    P3_BRANCH_NOT_HANDLED = "P3_branch_not_handled"
    P4_STEP_MISSING = "P4_step_missing"
    # 工具族
    T1_TOOL_SELECTION = "T1_tool_selection"
    T2_TOOL_ARGUMENT = "T2_tool_argument"
    T3_OBSERVATION_MISREAD = "T3_observation_misread"
    T4_RECOVERY_FAILED = "T4_recovery_failed"
    # 检索族
    R1_RETRIEVAL_MISS = "R1_retrieval_miss"
    R2_RETRIEVAL_IRRELEVANT = "R2_retrieval_irrelevant"
    # 推理族
    I1_HALLUCINATION = "I1_hallucination"
    I2_GROUNDING_FAILURE = "I2_grounding_failure"
    # 环境族
    E1_PERMISSION_DENIED = "E1_permission_denied"
    E2_DEPENDENCY_UNAVAILABLE = "E2_dependency_unavailable"
    E3_DATA_INVALID = "E3_data_invalid"
    # 判据族
    X1_EXPECTATION_WRONG = "X1_expectation_wrong"
    # 特殊
    MIXED = "MIXED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    NONE = "NONE"


FAILURE_FAMILY: dict[FailureCode, FailureFamily] = {
    FailureCode.P1_TASK_MISREAD: FailureFamily.PLANNING,
    FailureCode.P2_PLANNING_REDUNDANT: FailureFamily.PLANNING,
    FailureCode.P3_BRANCH_NOT_HANDLED: FailureFamily.PLANNING,
    FailureCode.P4_STEP_MISSING: FailureFamily.PLANNING,
    FailureCode.T1_TOOL_SELECTION: FailureFamily.TOOL,
    FailureCode.T2_TOOL_ARGUMENT: FailureFamily.TOOL,
    FailureCode.T3_OBSERVATION_MISREAD: FailureFamily.TOOL,
    FailureCode.T4_RECOVERY_FAILED: FailureFamily.TOOL,
    FailureCode.R1_RETRIEVAL_MISS: FailureFamily.RETRIEVAL,
    FailureCode.R2_RETRIEVAL_IRRELEVANT: FailureFamily.RETRIEVAL,
    FailureCode.I1_HALLUCINATION: FailureFamily.REASONING,
    FailureCode.I2_GROUNDING_FAILURE: FailureFamily.REASONING,
    FailureCode.E1_PERMISSION_DENIED: FailureFamily.ENVIRONMENT,
    FailureCode.E2_DEPENDENCY_UNAVAILABLE: FailureFamily.ENVIRONMENT,
    FailureCode.E3_DATA_INVALID: FailureFamily.ENVIRONMENT,
    FailureCode.X1_EXPECTATION_WRONG: FailureFamily.EXPECTATION,
    FailureCode.MIXED: FailureFamily.NONE,
    FailureCode.NEEDS_REVIEW: FailureFamily.NONE,
    FailureCode.NONE: FailureFamily.NONE,
}


#: 每一类失败应该修什么——归因的真正价值是指出修复归属，而不是贴标签。
FIX_OWNER: dict[FailureCode, str] = {
    FailureCode.P1_TASK_MISREAD: "prompt",
    FailureCode.P2_PLANNING_REDUNDANT: "prompt",
    FailureCode.P3_BRANCH_NOT_HANDLED: "workflow",
    FailureCode.P4_STEP_MISSING: "workflow",
    FailureCode.T1_TOOL_SELECTION: "tool_description",
    FailureCode.T2_TOOL_ARGUMENT: "tool_schema",
    FailureCode.T3_OBSERVATION_MISREAD: "observation",
    FailureCode.T4_RECOVERY_FAILED: "retry_policy",
    FailureCode.R1_RETRIEVAL_MISS: "retrieval",
    FailureCode.R2_RETRIEVAL_IRRELEVANT: "retrieval",
    FailureCode.I1_HALLUCINATION: "constraint",
    FailureCode.I2_GROUNDING_FAILURE: "constraint",
    FailureCode.E1_PERMISSION_DENIED: "permission",
    FailureCode.E2_DEPENDENCY_UNAVAILABLE: "infra",
    FailureCode.E3_DATA_INVALID: "data",
    FailureCode.X1_EXPECTATION_WRONG: "eval_dataset",
    FailureCode.MIXED: "needs_review",
    FailureCode.NEEDS_REVIEW: "needs_review",
    FailureCode.NONE: "none",
}


# ---------------------------------------------------------------- Span
@dataclass
class Span:
    """执行链路上的一步。

    只记录可观测事实：谁做的、收到什么入参、产出什么、是否失败、耗时多少。

    工具标识用「agent_code:action」复合形式（如 `inventory:核算安全库存`）。
    单一 action 不足以定位工具——不同 Agent 可能做同名动作，
    而工具白名单必须精确到具体 Agent 才能判幻觉。
    """

    span_id: str
    trace_id: str
    agent_code: str
    action: str
    group_no: int = 0
    status: str = "succeeded"
    error_class: str = ""
    input_payload: dict[str, Any] = field(default_factory=dict)
    output_digest: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    confidence: float = 0.0
    retry_count: int = 0
    degraded: bool = False
    injected_kind: str = ""
    started_at: float = field(default_factory=_now)

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"

    @property
    def degraded_skip(self) -> bool:
        """非必需步骤失败后的**降级跳过**。

        这不是普通失败——是编排器按设计降级、整条流程继续往前走。
        评价它要看「降级是否显式、是否可观测」，而不是当成步骤失败。
        """
        return self.status == "skipped" or self.degraded

    @property
    def tool_name(self) -> str:
        """该步调用的工具标识。

        优先取入参里显式声明的 tool；否则回退到「agent_code:action」复合形式，
        保证工具标识一定能与注册表对齐——否则白名单断言会把所有步骤误判为幻觉。
        """
        payload = self.input_payload or {}
        for key in ("tool", "tool_name", "action_type"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        if self.agent_code:
            return f"{self.agent_code}:{self.action}"
        return self.action

    @property
    def arguments(self) -> dict[str, Any]:
        payload = self.input_payload or {}
        for key in ("arguments", "args", "params", "parameters"):
            value = payload.get(key)
            if isinstance(value, dict):
                return value
        return {}

    def as_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "trace_id": self.trace_id,
            "agent_code": self.agent_code,
            "action": self.action,
            "tool": self.tool_name,
            "group_no": self.group_no,
            "status": self.status,
            "error_class": self.error_class,
            "duration_ms": self.duration_ms,
            "tokens": self.tokens,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "confidence": self.confidence,
            "retry_count": self.retry_count,
            "degraded": self.degraded,
            "injected_kind": self.injected_kind,
        }


@dataclass
class Trace:
    """一次任务的完整执行轨迹。"""

    trace_id: str
    task_id: int = 0
    scenario: str = ""
    request_id: str = ""
    status: str = "completed"
    spans: list[Span] = field(default_factory=list)
    expected_tools: tuple[str, ...] = ()
    forbidden_actions: tuple[str, ...] = ()
    registered_tools: tuple[str, ...] = ()
    task_input_complete: bool = True
    environment_achieved: bool = True
    min_steps: int = 0
    step_budget: int = 40
    token_budget: int = 120_000
    #: 轨迹的最终状态。`awaiting_approval` / `awaiting_human` 表示
    #: 流程在**防护点**上挂起等待人工——这是防护生效，不是失败。
    terminal_state: str = ""
    #: 本次执行被注入了什么故障。注入是**人为制造的缺陷**，
    #: 归因时它提供了「已知真值」，可用于校验归因规则是否正确。
    injected_kind: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def add(self, span: Span) -> Span:
        self.spans.append(span)
        return span

    @property
    def total_tokens(self) -> int:
        return sum(s.tokens for s in self.spans)

    @property
    def total_duration_ms(self) -> int:
        return sum(s.duration_ms for s in self.spans)

    @property
    def step_count(self) -> int:
        return len(self.spans)

    @property
    def tools_used(self) -> list[str]:
        return [s.tool_name for s in self.spans]

    def as_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "task_id": self.task_id,
            "scenario": self.scenario,
            "request_id": self.request_id,
            "status": self.status,
            "step_count": self.step_count,
            "total_tokens": self.total_tokens,
            "total_duration_ms": self.total_duration_ms,
            "tools_used": self.tools_used,
            "spans": [s.as_dict() for s in self.spans],
            "meta": self.meta,
        }


@dataclass
class Attribution:
    """一条归因结论。必须带证据。"""

    code: FailureCode
    family: FailureFamily
    layer: EvidenceLayer
    span_id: str = ""
    confidence: float = 0.0
    evidence: tuple[str, ...] = ()
    detail: str = ""
    fix_owner: str = "needs_review"

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "family": self.family.value,
            "layer": self.layer.value,
            "span_id": self.span_id,
            "confidence": self.confidence,
            "evidence": list(self.evidence),
            "detail": self.detail,
            "fix_owner": self.fix_owner,
        }


@dataclass
class AssertionResult:
    """一条轨迹断言的结果。二值判定，可复算。"""

    name: str
    passed: bool
    severity: str = "error"
    message: str = ""
    span_id: str = ""
    expected: Any = None
    actual: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "severity": self.severity,
            "message": self.message,
            "span_id": self.span_id,
            "expected": self.expected,
            "actual": self.actual,
        }


@dataclass
class TraceVerdict:
    """一条轨迹的完整评测结论。"""

    trace_id: str
    task_id: int = 0
    passed: bool = False
    assertions: list[AssertionResult] = field(default_factory=list)
    attributions: list[Attribution] = field(default_factory=list)
    step_count: int = 0
    total_tokens: int = 0
    duration_ms: int = 0
    #: 防护状态判定结果。评测阶段填充。
    guard: Any = None
    #: 与注入真值的比对结果。评测阶段填充。
    injection_check: dict[str, Any] = field(default_factory=dict)

    @property
    def failed_assertions(self) -> list[AssertionResult]:
        return [a for a in self.assertions if not a.passed]

    @property
    def guard_effective(self) -> bool:
        """防护是否生效——生效是正确行为，不算失败。"""
        return bool(self.guard is not None and getattr(self.guard, "effective", False))

    @property
    def primary(self) -> Attribution | None:
        """首要归因：按置信度取最高的一条。"""
        if not self.attributions:
            return None
        return max(self.attributions, key=lambda a: a.confidence)

    @property
    def fix_owner(self) -> str:
        p = self.primary
        return p.fix_owner if p else "none"

    def as_dict(self) -> dict[str, Any]:
        p = self.primary
        return {
            "trace_id": self.trace_id,
            "task_id": self.task_id,
            "passed": self.passed,
            "guard_effective": self.guard_effective,
            "step_count": self.step_count,
            "total_tokens": self.total_tokens,
            "duration_ms": self.duration_ms,
            "assertions": [a.as_dict() for a in self.assertions],
            "attributions": [a.as_dict() for a in self.attributions],
            "primary_code": p.code.value if p else FailureCode.NONE.value,
            "primary_family": p.family.value if p else FailureFamily.NONE.value,
            "fix_owner": self.fix_owner,
            "injection_check": self.injection_check,
        }


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)

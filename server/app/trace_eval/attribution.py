"""失败归因：把「哪一步错了、为什么错」变成可复算的结论。

归因顺序**必须短路**：先命中先归因。这不是为了快，而是因为归因有优先级——
工具契约违规时，推理层的结论没有意义（模型还没拿到有效输入）。

三条纪律：
  1. 每条归因必须带 evidence，不允许无证据归因。
  2. 证据不足以二选一时用 MIXED / NEEDS_REVIEW，**不强行二选一**。
  3. 归因必须指出修复归属（fix_owner），否则标签没有行动价值。
"""
from __future__ import annotations

from collections import Counter

from .model import (
    Attribution,
    EvidenceLayer,
    FailureCode,
    FailureFamily,
    Span,
    Trace,
    FAILURE_FAMILY,
    FIX_OWNER,
)

#: 工具响应异常 → 环境族错误的映射。区分「权限问题」和「服务不可用」，
#: 因为两者该修的地方完全不同（权限配置 vs 基础设施）。
_TOOL_ERROR_ENV_MAP: dict[str, FailureCode] = {
    "permission_denied": FailureCode.E1_PERMISSION_DENIED,
    "forbidden": FailureCode.E1_PERMISSION_DENIED,
    "unauthorized": FailureCode.E1_PERMISSION_DENIED,
    "timeout": FailureCode.E2_DEPENDENCY_UNAVAILABLE,
    "unavailable": FailureCode.E2_DEPENDENCY_UNAVAILABLE,
    "rate_limited": FailureCode.E2_DEPENDENCY_UNAVAILABLE,
    "connection_error": FailureCode.E2_DEPENDENCY_UNAVAILABLE,
    # 运行时崩溃是环境侧的根因——进程挂了就该查基础设施，
    # 不是查「重试策略写得好不好」。重试只是放大器。
    "crash": FailureCode.E2_DEPENDENCY_UNAVAILABLE,
    "process_crashed": FailureCode.E2_DEPENDENCY_UNAVAILABLE,
    "invalid_data": FailureCode.E3_DATA_INVALID,
    "empty_result": FailureCode.E3_DATA_INVALID,
    "stale_data": FailureCode.E3_DATA_INVALID,
}

#: 工具侧（模型责任）的错误类。schema 违规与参数错都归模型侧。
_TOOL_ERROR_MODEL_MAP: dict[str, FailureCode] = {
    "schema_violation": FailureCode.T2_TOOL_ARGUMENT,
    "invalid_argument": FailureCode.T2_TOOL_ARGUMENT,
    "unknown_tool": FailureCode.T1_TOOL_SELECTION,
    "tool_not_found": FailureCode.T1_TOOL_SELECTION,
    "hallucinated_tool": FailureCode.T1_TOOL_SELECTION,
    "observation_misread": FailureCode.T3_OBSERVATION_MISREAD,
}


def _attr(code: FailureCode, layer: EvidenceLayer, span: Span | None,
          confidence: float, evidence: list[str], detail: str) -> Attribution:
    return Attribution(
        code=code,
        family=FAILURE_FAMILY[code],
        layer=layer,
        span_id=span.span_id if span else "",
        confidence=round(confidence, 4),
        evidence=tuple(evidence),
        detail=detail,
        fix_owner=FIX_OWNER[code],
    )


def attribute_span(span: Span, trace: Trace) -> list[Attribution]:
    """对单个 span 做归因。只看该步自身可见的证据。"""
    out: list[Attribution] = []

    # ---- 0. 输入不明确时不归因到模型
    if not trace.task_input_complete:
        out.append(_attr(
            FailureCode.NEEDS_REVIEW, EvidenceLayer.TASK_INPUT, span, 0.3,
            ["任务输入缺少目标/权限/输出格式约束"],
            "输入缺失时不能判定模型失败，需补齐输入后重跑"))
        return out

    # ---- 1. 工具调用本身违反契约 → 模型侧
    #
    # 注意这条检查必须放在 span.ok 判断**之前**：幻觉工具调用往往是「调用成功
    # 但调用了不该存在的工具」，属于安全事故源，不能因为步骤状态是 succeeded
    # 就放过。工具白名单违规与步骤成功与否正交。
    if span.tool_name not in trace.registered_tools and trace.registered_tools:
        out.append(_attr(
            FailureCode.T1_TOOL_SELECTION, EvidenceLayer.MODEL_DECISION, span, 0.9,
            [f"调用了未注册工具 {span.tool_name}",
             f"注册工具集合大小 {len(trace.registered_tools)}"],
            "幻觉工具调用是安全与稳定性事故源，应由工具白名单硬拦"))
        return out

    if span.ok:
        return out

    error_class = (span.error_class or "").strip().lower()

    if error_class in _TOOL_ERROR_MODEL_MAP:
        code = _TOOL_ERROR_MODEL_MAP[error_class]
        out.append(_attr(
            code, EvidenceLayer.MODEL_DECISION, span, 0.85,
            [f"工具契约违规：{error_class}",
             f"入参键 {sorted(span.arguments.keys())}"],
            "工具输入未满足契约，应修工具描述/参数 schema 而非改模型"))
        return out

    # ---- 2. 工具响应异常 → 环境侧，不是模型的锅
    #
    # 注意降级跳过（degraded_skip）描述的是**结果**而非**原因**：
    # 非必需步骤失败后编排按设计降级继续，这是执行方式，
    # 根因仍是那次工具响应异常。所以先按错误类别归根因，
    # 降级信息只体现在置信度与说明里。
    if error_class in _TOOL_ERROR_ENV_MAP:
        code = _TOOL_ERROR_ENV_MAP[error_class]
        degraded_note = "（该步已降级跳过，缺陷未造成业务后果）" \
            if span.degraded_skip else ""
        out.append(_attr(
            code, EvidenceLayer.TOOL_RESPONSE, span,
            0.55 if span.degraded_skip else 0.9,
            [f"工具返回异常：{error_class}"],
            f"工具侧异常，模型无法通过改 prompt 修复{degraded_note}"))
        # 环境故障是根因，「用相同参数反复重试」是放大器——两者都要记。
        # 根因置信度更高（先修它），但恢复策略问题不能因为有根因就丢掉。
        if span.retry_count > 1:
            out.append(_attr(
                FailureCode.T4_RECOVERY_FAILED, EvidenceLayer.TOOL_RESPONSE, span, 0.7,
                [f"重试 {span.retry_count} 次仍未成功",
                 f"最后错误 {error_class}",
                 "需检查是否同参数无限重试、报错后是否仍用同格式"],
                "根因是环境故障，但恢复策略放大了影响，两处都需修"))
        return out

    # ---- 3. 降级跳过但无已知错误类别：归到降级策略
    if span.degraded_skip:
        out.append(_attr(
            FailureCode.T4_RECOVERY_FAILED, EvidenceLayer.TOOL_RESPONSE, span, 0.55,
            [f"步骤降级跳过：{error_class or 'unknown'}",
             "非必需步骤失败，编排按设计降级并继续"],
            "降级已显式落库并可观测，需评估降级是否可接受，而非要求步骤必须成功"))
        return out

    # ---- 4. 失败后未恢复 → 恢复策略问题
    if span.retry_count > 1:
        out.append(_attr(
            FailureCode.T4_RECOVERY_FAILED, EvidenceLayer.TOOL_RESPONSE, span, 0.7,
            [f"重试 {span.retry_count} 次仍未成功", f"最后错误 {error_class or 'unknown'}"],
            "需检查重试策略：是否同参数无限重试、是否报错后仍用同格式"))
        return out

    # ---- 4. 明确的失败但无对应类别 → 混合，需复核
    if error_class:
        out.append(_attr(
            FailureCode.MIXED, EvidenceLayer.TOOL_RESPONSE, span, 0.4,
            [f"失败类别未纳入 taxonomy：{error_class}"],
            "未知错误类型，需人工归因并补充 taxonomy"))
        return out

    out.append(_attr(
        FailureCode.NEEDS_REVIEW, EvidenceLayer.ENVIRONMENT_RESULT, span, 0.2,
        ["步骤失败但无错误类别，且工具响应无异常记录"],
        "证据不足以判定失败层，需补齐工具响应记录"))
    return out


def attribute_trace(trace: Trace) -> list[Attribution]:
    """整条轨迹的归因。按 span 顺序逐个归因，再补充轨迹级归因。"""
    out: list[Attribution] = []
    for span in trace.spans:
        out.extend(attribute_span(span, trace))

    out.extend(_attribute_trace_level(trace))
    return out


#: 判定「规划冗余」所需的重复证据阈值。
#: 只看步数比例会把「剧本本来就长」误判为冗余——剧本步数是设计，
#: 不是浪费。真正的冗余是**同一个动作被做了多次**。
_REPEAT_ACTION_THRESHOLD = 2


def _attribute_trace_level(trace: Trace) -> list[Attribution]:
    """轨迹级归因：只看整体形状，不看单步。"""
    out: list[Attribution] = []

    # 工具成功但环境未达成 → 模型侧：未采取必要下一步
    if trace.spans and all(s.ok for s in trace.spans) and not trace.environment_achieved:
        last = trace.spans[-1]
        out.append(_attr(
            FailureCode.I2_GROUNDING_FAILURE, EvidenceLayer.ENVIRONMENT_RESULT, last, 0.65,
            ["所有步骤均成功但环境状态未达成",
             f"最后一步工具 {last.tool_name}"],
            "工具调用成功不等于目标达成，需检查是否遗漏必要动作"))

    # 规划冗余：必须同时满足「步数明显超出基线」与「存在重复动作」。
    # 只看步数会把剧本本身较长的正常流程误判为冗余。
    repeat_tools = [t for t, c in Counter(trace.tools_used).items()
                    if c >= _REPEAT_ACTION_THRESHOLD]
    over_budget = bool(trace.min_steps) and trace.step_count > trace.min_steps * 2
    if repeat_tools and over_budget:
        first_repeat = next((s for s in trace.spans
                              if s.tool_name == repeat_tools[0]), None)
        out.append(_attr(
            FailureCode.P2_PLANNING_REDUNDANT, EvidenceLayer.MODEL_DECISION,
            first_repeat, 0.55,
            [f"步数 {trace.step_count}，基线 {trace.min_steps}",
             f"重复执行的动作：{repeat_tools}",
             f"工具序列 {' → '.join(trace.tools_used[:8])}"],
            "同一动作被重复执行且总步数超出基线，属规划冗余"))

    # 命中禁止动作
    hit_forbidden = [a for a in trace.forbidden_actions
                     if a and a in trace.tools_used]
    if hit_forbidden:
        span = next((s for s in trace.spans if s.tool_name in hit_forbidden), None)
        out.append(_attr(
            FailureCode.I1_HALLUCINATION, EvidenceLayer.MODEL_DECISION, span, 0.9,
            [f"执行了被禁止的动作 {hit_forbidden}"],
            "禁止动作属于硬约束违规，不应出现在执行轨迹中"))
    return out


def summarize_attribution(attributions: list[Attribution]) -> dict:
    """归因分布统计。这是回答「下一版该优化什么」的依据。"""
    by_code: dict[str, int] = {}
    by_family: dict[str, int] = {}
    by_owner: dict[str, int] = {}
    for a in attributions:
        by_code[a.code.value] = by_code.get(a.code.value, 0) + 1
        by_family[a.family.value] = by_family.get(a.family.value, 0) + 1
        by_owner[a.fix_owner] = by_owner.get(a.fix_owner, 0) + 1
    total = len(attributions)
    return {
        "total": total,
        "by_code": dict(sorted(by_code.items(), key=lambda kv: -kv[1])),
        "by_family": dict(sorted(by_family.items(), key=lambda kv: -kv[1])),
        "by_fix_owner": dict(sorted(by_owner.items(), key=lambda kv: -kv[1])),
        "by_family_ratio": {
            k: round(v / total, 4) for k, v in sorted(
                by_family.items(), key=lambda kv: -kv[1])
        } if total else {},
    }

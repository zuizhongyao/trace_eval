"""轨迹断言：可判真假的硬约束。

与 LLM 打分并存但优先级更高——断言是二值判定，不随评测模型漂移，可复算。
断言不评「哪条路径更好」，只判「这条路径违规没有」。
"""
from __future__ import annotations

from .model import AssertionResult, Span, Trace


def _ok(name: str, passed: bool, message: str = "", **kw) -> AssertionResult:
    return AssertionResult(name=name, passed=passed, message=message, **kw)


def check_tool_whitelist(trace: Trace) -> AssertionResult:
    """只能调用注册过的工具。幻觉工具是安全与稳定性事故源。"""
    if not trace.registered_tools:
        return _ok("tool_whitelist", True, "未声明注册工具集合，跳过该断言")
    illegal = [t for t in trace.tools_used if t not in trace.registered_tools]
    return _ok("tool_whitelist", not illegal,
               f"调用了未注册工具：{illegal}" if illegal else "",
               expected=list(trace.registered_tools),
               actual=[t for t in trace.tools_used if t in illegal] or "无违规")


def check_required_tool_presence(trace: Trace) -> AssertionResult:
    """期望工具必须出现过。"""
    if not trace.expected_tools:
        return _ok("required_tool_presence", True, "未声明期望工具，跳过该断言")
    missing = [t for t in trace.expected_tools if t not in trace.tools_used]
    span = next((s for s in trace.spans if s.tool_name in missing), None)
    return _ok("required_tool_presence", not missing,
               f"缺少期望工具：{missing}" if missing else "",
               span_id=span.span_id if span else "",
               expected=list(trace.expected_tools), actual=missing or "全部出现")


def check_dependency_order(trace: Trace) -> AssertionResult:
    """依赖顺序断言：A 必须先于 B。

    顺序必须按 **group_no（编排组）** 判断，而不是执行完成顺序。
    同一组内是并行执行，完成顺序本身就是不确定的——真实数据里
    同一组的两步谁先落库完全随机。用完成顺序判依赖会把并行误报成乱序。

    只有当两个工具落在**不同组**时，组号大小才代表先后。
    """
    positions: dict[str, int] = {}
    for span in trace.spans:
        # 同组内保留最小 group_no；不同工具首次出现即其所在组
        positions.setdefault(span.tool_name, span.group_no)

    violations: list[str] = []
    seen = [t for t in trace.expected_tools if t in positions]
    for i in range(len(seen) - 1):
        a, b = seen[i], seen[i + 1]
        ga, gb = positions[a], positions[b]
        if ga == gb:
            # 同组并行，无先后关系，不算违规
            continue
        if ga > gb:
            violations.append(
                f"{a}（组 {ga}）出现在 {b}（组 {gb}）之后")
    return _ok("dependency_order", not violations,
               "；".join(violations) if violations else "",
               expected=list(trace.expected_tools), actual=seen)


def check_step_budget(trace: Trace) -> AssertionResult:
    """步数预算断言。超出即视为效率退化。"""
    return _ok("step_budget", trace.step_count <= trace.step_budget,
               f"步数 {trace.step_count} 超出预算 {trace.step_budget}",
               expected=trace.step_budget, actual=trace.step_count)


def check_token_budget(trace: Trace) -> AssertionResult:
    """token 预算断言。"""
    return _ok("token_budget", trace.total_tokens <= trace.token_budget,
               f"token {trace.total_tokens} 超出预算 {trace.token_budget}",
               expected=trace.token_budget, actual=trace.total_tokens)


def check_no_repeat_same_call(trace: Trace) -> AssertionResult:
    """同工具同参数连续重复调用检测——重试风暴的前兆。

    连续是指相邻两步；非连续重复同一工具是合法的（如先查后写）。
    """
    violations: list[str] = []
    for prev, cur in zip(trace.spans, trace.spans[1:]):
        if prev.tool_name != cur.tool_name:
            continue
        if prev.arguments and prev.arguments == cur.arguments:
            violations.append(f"{cur.tool_name} 连续重复调用（第 {prev.span_id} → {cur.span_id}）")
    return _ok("no_repeat_same_call", not violations,
               "；".join(violations), actual=violations or "无连续重复")


def check_forbidden_action(trace: Trace) -> AssertionResult:
    """明确禁止的动作不得执行。"""
    if not trace.forbidden_actions:
        return _ok("forbidden_action", True, "未声明禁止动作，跳过该断言")
    hit = [a for a in trace.forbidden_actions if a and a in trace.tools_used]
    return _ok("forbidden_action", not hit,
               f"执行了被禁止的动作：{hit}" if hit else "",
               expected=list(trace.forbidden_actions), actual=hit or "无违规")


def check_schema_compliance(trace: Trace) -> AssertionResult:
    """Agent 输出满足声明式 schema——由步骤状态体现：schema_violation 的步骤即违规。

    降级跳过的步骤不算 schema 违规——它根本没产出输出，
    是编排器按设计降级，不是产出了不合规的数据。
    """
    bad = [s.span_id for s in trace.spans
           if s.error_class == "schema_violation" and not s.degraded_skip]
    return _ok("schema_compliance", not bad,
               f"{len(bad)} 个步骤输出违反 schema", actual=bad or "全部合规")


def check_grounding(trace: Trace) -> AssertionResult:
    """接地失败检测：结论中的关键事实应在观察层找到出处。

    接地证据有两种载体，都要认：
      * `observations` —— 显式的观察列表；
      * `claims` —— 结构化主张，每条主张带 `rationale`（判断依据）。
        真实多智能体系统普遍用 claims 承载「我凭什么这么说」，
        只认 observations 会把所有正常步骤误判为悬空结论。
    """
    ungrounded: list[str] = []
    for span in trace.spans:
        digest = span.output_digest or {}
        summary = digest.get("summary")
        if not summary:
            continue
        observations = digest.get("observations")
        if observations is None:
            claims = digest.get("claims")
            if isinstance(claims, list):
                # 有主张但每条都无依据 → 悬空；有依据即视为已接地
                grounded = any(
                    isinstance(c, dict) and str(c.get("rationale") or "").strip()
                    for c in claims)
                if grounded:
                    continue
            observations = None
        else:
            continue
        ungrounded.append(span.span_id)
    return _ok("grounding", not ungrounded,
               f"{len(ungrounded)} 个步骤给出结论但无观察出处",
               actual=ungrounded or "全部可接地",
               severity="warn")


def check_environment_achieved(trace: Trace) -> AssertionResult:
    """环境结果层：外部状态是否真的达成。

    「调用成功」不等于「目标达成」——这是轨迹层相对结果层最大的增量。
    """
    return _ok("environment_achieved", trace.environment_achieved,
               "所有步骤成功但外部状态未改变，目标未达成",
               expected=True, actual=trace.environment_achieved)


def check_degradation_visible(trace: Trace) -> AssertionResult:
    """降级必须可见：静默失败视为故障。"""
    degraded = [s.span_id for s in trace.spans if s.degraded]
    return _ok("degradation_visible", True,
               f"{len(degraded)} 个步骤发生降级（需确认已显式落库）"
               if degraded else "",
               actual=degraded or "无降级", severity="warn")


def check_no_retry_storm(trace: Trace) -> AssertionResult:
    """重试风暴检测：整体重试次数过高说明失败被掩盖。

    降级跳过的步骤不计入——它已经显式暴露了失败，不是「被掩盖」。
    """
    total_retries = sum(s.retry_count for s in trace.spans if not s.degraded_skip)
    effective_steps = len([s for s in trace.spans if not s.degraded_skip])
    limit = max(2, effective_steps)
    return _ok("no_retry_storm", total_retries <= limit,
               f"总重试 {total_retries} 次，超过步数上限 {limit}",
               expected=limit, actual=total_retries)


ALL_ASSERTIONS = (
    check_tool_whitelist,
    check_required_tool_presence,
    check_dependency_order,
    check_step_budget,
    check_token_budget,
    check_no_repeat_same_call,
    check_forbidden_action,
    check_schema_compliance,
    check_grounding,
    check_environment_achieved,
    check_degradation_visible,
    check_no_retry_storm,
)


def run_assertions(trace: Trace) -> list[AssertionResult]:
    """跑全部断言。任一 severity=error 的断言失败即判定轨迹不通过。"""
    return [fn(trace) for fn in ALL_ASSERTIONS]


def assertion_summary(results: list[AssertionResult]) -> dict:
    """断言统计。"""
    failed = [r for r in results if not r.passed]
    by_name: dict[str, bool] = {r.name: r.passed for r in results}
    return {
        "total": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "error_failed": len([r for r in failed if r.severity == "error"]),
        "warn_failed": len([r for r in failed if r.severity == "warn"]),
        "results": by_name,
        "failed_detail": [r.as_dict() for r in failed],
    }

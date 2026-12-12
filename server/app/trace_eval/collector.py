"""轨迹采集：从已有的步骤级执行记录组装 Trace。

关键设计：**不新建埋点管道**。已有的执行链路天然产出了轨迹所需的全部信号：

    agent_code / action   → L2 模型决策：选了谁、做什么
    status / error_class  → L3 工具响应：契约是否满足
    input_payload         → L2：参数构造是否正确
    output_digest         → L4：环境结果是否达成
    duration_ms / tokens  → 效率断言
    retry_count           → 恢复失败与重试风暴检测
    group_no              → 依赖顺序断言

所以本模块只做一件事：把扁平的步骤记录还原成有序的轨迹。
"""
from __future__ import annotations

from typing import Any, Iterable

from .model import Span, Trace, new_trace_id


def span_from_row(row: Any, trace_id: str, index: int) -> Span:
    """从一条步骤记录构造 Span。

    兼容 ORM 对象与 dict 两种输入，避免强绑数据库层。
    """

    def get(name: str, default: Any = None) -> Any:
        if isinstance(row, dict):
            return row.get(name, default)
        return getattr(row, name, default)

    span_id = get("span_id") or f"sp-{index:03d}"
    return Span(
        span_id=str(span_id),
        trace_id=trace_id,
        agent_code=str(get("agent_code", "") or ""),
        action=str(get("action", "") or ""),
        group_no=int(get("group_no", 0) or 0),
        status=str(get("status", "succeeded") or "succeeded"),
        error_class=str(get("error_class", "") or ""),
        input_payload=dict(get("input_payload") or {}),
        output_digest=dict(get("output_digest") or {}),
        duration_ms=int(get("duration_ms", 0) or 0),
        tokens=int(get("tokens", 0) or 0),
        prompt_tokens=int(get("prompt_tokens", 0) or 0),
        completion_tokens=int(get("completion_tokens", 0) or 0),
        confidence=float(get("confidence", 0.0) or 0.0),
        retry_count=int(get("retry_count", 0) or 0),
        degraded=bool(get("degraded", False)),
        injected_kind=str(get("injected_kind", "") or ""),
    )


def build_trace(rows: Iterable[Any], *,
                task_id: int = 0,
                scenario: str = "",
                request_id: str = "",
                status: str = "completed",
                trace_id: str | None = None,
                expected_tools: tuple[str, ...] = (),
                forbidden_actions: tuple[str, ...] = (),
                registered_tools: tuple[str, ...] = (),
                task_input_complete: bool = True,
                environment_achieved: bool = True,
                min_steps: int = 0,
                step_budget: int = 40,
                token_budget: int = 120_000,
                terminal_state: str = "",
                injected_kind: str = "",
                meta: dict[str, Any] | None = None) -> Trace:
    """把步骤记录组装成一条完整轨迹。

    步骤按 group_no 排序——同组内是并行，组间有先后。组内保持原始顺序，
    因为并行步骤的完成顺序不应影响依赖顺序判定。
    """
    tid = trace_id or new_trace_id()
    ordered = sorted(
        enumerate(rows),
        key=lambda pair: (int(getattr(pair[1], "group_no", 0)
                               or (pair[1].get("group_no", 0) if isinstance(pair[1], dict) else 0)),
                          pair[0]),
    )
    trace = Trace(
        trace_id=tid, task_id=task_id, scenario=scenario, request_id=request_id,
        status=status,
        expected_tools=expected_tools, forbidden_actions=forbidden_actions,
        registered_tools=registered_tools,
        task_input_complete=task_input_complete,
        environment_achieved=environment_achieved,
        min_steps=min_steps, step_budget=step_budget, token_budget=token_budget,
        terminal_state=terminal_state,
        injected_kind=injected_kind,
        meta=meta or {},
    )
    for index, row in ordered:
        trace.add(span_from_row(row, tid, index))
    # 轨迹级注入类型：取任一被标记的步骤
    if not trace.injected_kind:
        marked = [s.injected_kind for s in trace.spans if s.injected_kind]
        if marked:
            trace.injected_kind = marked[0]
    return trace


def build_trace_from_task(task: Any, rows: Iterable[Any], **kwargs: Any) -> Trace:
    """从任务对象 + 其步骤记录组装轨迹。

    任务对象提供 scenario / status / request_id 等元信息。
    """
    def get(name: str, default: Any = None) -> Any:
        if isinstance(task, dict):
            return task.get(name, default)
        return getattr(task, name, default)

    kwargs.setdefault("task_id", int(get("id", 0) or 0))
    kwargs.setdefault("scenario", str(get("scenario", "") or ""))
    kwargs.setdefault("request_id", str(get("request_id", "") or ""))
    kwargs.setdefault("status", str(get("status", "completed") or "completed"))
    return build_trace(rows, **kwargs)

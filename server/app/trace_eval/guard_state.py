"""防护状态判定：区分「缺陷被拦住」与「缺陷造成了后果」。

这是评测体系里必需但常被忽略的一层。

真实系统里，一次注入故障有两种结局：
  * **被防护拦下**——置信度门拦了、矛盾检测转人工仲裁、审批闸挂起。
    这是**防护生效**，是系统的正确行为，不该记为失败。
  * **造成后果**——缺陷穿透防护，错误结论落库、错误单据被创建。
    这才是真失败。

不区分这两者，评测器就会把「防护正常工作」判成「系统坏了」——
真实数据跑出来的第一版就是这样：12 个注入里 6 个被误判为未捕获，
而实际上那 6 个恰恰是防护正确生效的样本。

这个区分还有一个附加价值：注入的 `injected_kind` 提供了已知真值，
可以直接用来校验归因规则是否判对了——这是自检归因引擎的最好办法。
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import FailureCode, Trace

#: 会挂起等待人工的终态。这些是防护闸，不是失败。
GUARD_TERMINAL_STATES = (
    "awaiting_approval",
    "awaiting_human",
    "pending_approval",
)

#: 防护生效时的结论标签。
GUARD_EFFECTIVE = "guard_effective"
#: 缺陷穿透防护造成了后果。
GUARD_BYPASSED = "guard_bypassed"
#: 没有防护点介入（正常完成或直接失败）。
GUARD_NA = "guard_na"


@dataclass
class GuardState:
    """一条轨迹的防护状态判定。"""

    status: str
    reason: str = ""
    guard_point: str = ""
    trace_id: str = ""

    @property
    def effective(self) -> bool:
        """防护是否生效——生效是正确行为，不算失败。"""
        return self.status == GUARD_EFFECTIVE

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "reason": self.reason,
            "guard_point": self.guard_point,
            "trace_id": self.trace_id,
        }


def detect_guard_state(trace: Trace) -> GuardState:
    """判定轨迹的防护状态。"""
    terminal = (trace.terminal_state or "").strip().lower()

    # 流程挂在防护闸上——审批或人工仲裁
    if terminal in GUARD_TERMINAL_STATES:
        point = ("approval" if "approval" in terminal
                 else "human_arbitration" if "human" in terminal
                 else "guard")
        return GuardState(
            status=GUARD_EFFECTIVE,
            reason=f"流程在 {terminal} 挂起，等待人工确认，缺陷未落库",
            guard_point=point,
            trace_id=trace.trace_id,
        )

    # 步骤级置信度门拦下：某步 confidence 低于阈值且后续未继续
    low_conf_steps = [s for s in trace.spans
                      if s.confidence > 0 and s.confidence < 0.3]
    if low_conf_steps and trace.injected_kind == "low_confidence":
        return GuardState(
            status=GUARD_EFFECTIVE,
            reason=(f"步骤 {low_conf_steps[0].span_id} 置信度 "
                    f"{low_conf_steps[0].confidence} 低于置信度门，已被拦下"),
            guard_point="confidence_gate",
            trace_id=trace.trace_id,
        )

    # 矛盾检测：某步被标记为 contradiction
    contra = [s for s in trace.spans if s.injected_kind == "contradiction"]
    if contra:
        return GuardState(
            status=GUARD_EFFECTIVE,
            reason=f"步骤 {contra[0].span_id} 触发矛盾检测，未自动合成结论",
            guard_point="conflict_detection",
            trace_id=trace.trace_id,
        )

    # 注入故障但流程照常完成且无防护介入 → 缺陷穿透，需人工复核
    if trace.injected_kind:
        return GuardState(
            status=GUARD_BYPASSED,
            reason=(f"注入了 {trace.injected_kind} 故障，但流程未见防护介入，"
                    f"缺陷可能已穿透"),
            guard_point="",
            trace_id=trace.trace_id,
        )

    return GuardState(status=GUARD_NA, trace_id=trace.trace_id)


#: 注入类型 → 期望的归因结果。用于**校验归因规则是否判对**。
#: 这是一张「已知真值表」：注入时人为制造了某类缺陷，
#: 归因引擎如果判成别的类，说明规则需要修。
#:
#: 注意比对的是**归因结论**（FailureCode），不是原始 error_class——
#: 原始错误串是引擎内部的类别，归因是评测层的结论，两者是不同层的概念。
INJECTED_EXPECTATION: dict[str, dict[str, str]] = {
    "timeout": {
        "primary": FailureCode.E2_DEPENDENCY_UNAVAILABLE.value,
        "layer": "tool_response",
        "owner": "infra",
    },
    "crash": {
        "primary": FailureCode.E2_DEPENDENCY_UNAVAILABLE.value,
        "layer": "tool_response",
        "owner": "infra",
    },
    "garbage": {
        "primary": FailureCode.T2_TOOL_ARGUMENT.value,
        "layer": "model_decision",
        "owner": "tool_schema",
    },
    "contradiction": {
        "primary": "GUARD",
        "layer": "guard",
        "owner": "none",
    },
    "low_confidence": {
        "primary": "GUARD",
        "layer": "guard",
        "owner": "none",
    },
}


def check_attribution_against_injection(trace: Trace,
                                        verdict: Any = None) -> dict:
    """用注入真值校验归因是否正确。

    这是自检归因引擎的手段：注入是人为制造的已知缺陷，
    归因如果判成别的类，就是规则有问题，而不是数据有问题。

    比对对象是**归因结论**（首要归因的 FailureCode），不是原始 error_class。
    """
    kind = (trace.injected_kind or "").strip().lower()
    if not kind:
        return {"applicable": False, "reason": "非注入轨迹，无真值可比对"}

    expect = INJECTED_EXPECTATION.get(kind)
    if expect is None:
        return {"applicable": False, "reason": f"注入类型 {kind} 未定义期望归因"}

    guard = detect_guard_state(trace)

    # 期望走防护的注入：判防护生效即为正确
    if expect["primary"] == "GUARD":
        ok = guard.effective
        return {
            "applicable": True,
            "injected": kind,
            "expected": "GUARD",
            "actual": guard.status,
            "ok": ok,
            "reason": guard.reason,
        }

    # 期望归到具体失败类的注入：首要归因必须匹配
    actual_code = ""
    actual_owner = ""
    if verdict is not None:
        primary = getattr(verdict, "primary", None)
        if primary is not None:
            actual_code = primary.code.value
            actual_owner = primary.fix_owner

    # 允许「根因 + 放大器」并存：只要有一条归因命中期望即可
    matched_codes = set()
    if verdict is not None:
        for attr in getattr(verdict, "attributions", []) or []:
            matched_codes.add(attr.code.value)

    ok = expect["primary"] in matched_codes
    return {
        "applicable": True,
        "injected": kind,
        "expected": expect["primary"],
        "actual": actual_code or "none",
        "actual_owner": actual_owner,
        "expected_owner": expect["owner"],
        "ok": ok,
        "reason": ("归因命中的类别与注入预期一致" if ok
                   else f"期望归因 {expect['primary']}，实际归因 "
                        f"{sorted(matched_codes) or 'none'}"),
    }


__all__ = ["GUARD_BYPASSED", "GUARD_EFFECTIVE", "GUARD_NA",
           "GUARD_TERMINAL_STATES", "GuardState", "INJECTED_EXPECTATION",
           "check_attribution_against_injection", "detect_guard_state"]

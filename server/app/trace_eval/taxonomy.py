"""失败分类学：16 类失败 + 修复归属。

单独成文件的原因：
  * 分类与归属是**资产**，会被报告、看板、迭代计划共同引用，
    不能散落在归因逻辑的 if 分支里；
  * 每类失败对应明确的修复归属（该改 prompt、工具描述、检索还是基础设施），
    这是归因区别于「贴标签」的关键；
  * 新增类型时只改这一处，归因逻辑与文档同步受益。
"""
from __future__ import annotations

from .model import (
    FAILURE_FAMILY,
    FIX_OWNER,
    FailureCode,
    FailureFamily,
)

#: 每类失败的中文名与识别信号。
FAILURE_SPEC: dict[FailureCode, tuple[str, str]] = {
    FailureCode.P1_TASK_MISREAD: ("任务理解错误", "目标与最终动作无关"),
    FailureCode.P2_PLANNING_REDUNDANT: ("规划冗余", "该查不查、顺序颠倒、绕路"),
    FailureCode.P3_BRANCH_NOT_HANDLED: ("条件分支缺失", "「若 A 则 X，否则 Y」未做判断"),
    FailureCode.P4_STEP_MISSING: ("步骤缺失", "缺少必要步骤直接得出结论"),

    FailureCode.T1_TOOL_SELECTION: ("工具选择错误", "需要 A 用了 B；需要工具却未调用"),
    FailureCode.T2_TOOL_ARGUMENT: ("参数构造错误", "类型/格式/范围/语义不正确"),
    FailureCode.T3_OBSERVATION_MISREAD: ("返回结果误读", "工具成功但结论与数据含义不符"),
    FailureCode.T4_RECOVERY_FAILED: ("工具失败恢复失败", "不重试 / 同参数无限重试 / 报错后仍同格式"),

    FailureCode.R1_RETRIEVAL_MISS: ("召回缺失", "语料中存在但未进入上下文"),
    FailureCode.R2_RETRIEVAL_IRRELEVANT: ("召回不相关", "进入上下文但与任务无关"),

    FailureCode.I1_HALLUCINATION: ("幻觉编造", "编造事实/工具/参数"),
    FailureCode.I2_GROUNDING_FAILURE: ("接地失败", "结论与已检索证据矛盾"),

    FailureCode.E1_PERMISSION_DENIED: ("权限拒绝", "无权限、租户不匹配、令牌失效"),
    FailureCode.E2_DEPENDENCY_UNAVAILABLE: ("依赖不可用", "超时、限流、网络错误"),
    FailureCode.E3_DATA_INVALID: ("数据错误", "空结果、过期内容、格式异常"),

    FailureCode.X1_EXPECTATION_WRONG: ("期望值错误", "Agent 其实对，是评测集写错"),

    FailureCode.MIXED: ("混合错误", "证据不足以二选一"),
    FailureCode.NEEDS_REVIEW: ("待复核", "证据不足，需人工确认"),
    FailureCode.NONE: ("无失败", ""),
}

#: 五个族的说明。
FAMILY_SPEC: dict[FailureFamily, str] = {
    FailureFamily.PLANNING: "规划族：Agent 想错了",
    FailureFamily.TOOL: "工具族：Agent 用错了工具",
    FailureFamily.RETRIEVAL: "检索族：证据没到位",
    FailureFamily.REASONING: "推理族：Agent 编了或用错了证据",
    FailureFamily.ENVIRONMENT: "环境族：不是 Agent 的问题",
    FailureFamily.EXPECTATION: "判据族：评测集本身写错了",
    FailureFamily.NONE: "",
}


def describe(code: FailureCode) -> str:
    """失败类别的中文名与识别信号。"""
    spec = FAILURE_SPEC.get(code)
    return spec[0] if spec else code.value


def signal(code: FailureCode) -> str:
    """识别信号。"""
    spec = FAILURE_SPEC.get(code)
    return spec[1] if spec else ""


def fix_owner(code: FailureCode) -> str:
    """该类失败应该修哪里。"""
    return FIX_OWNER.get(code, "needs_review")


def family_of(code: FailureCode) -> FailureFamily:
    return FAILURE_FAMILY.get(code, FailureFamily.NONE)


def taxonomy_table() -> list[dict]:
    """导出完整分类表，供文档与接口使用。"""
    rows: list[dict] = []
    for code in FailureCode:
        if code in (FailureCode.NONE, FailureCode.MIXED,
                    FailureCode.NEEDS_REVIEW):
            continue
        rows.append({
            "code": code.value,
            "name": describe(code),
            "family": family_of(code).value,
            "signal": signal(code),
            "fix_owner": fix_owner(code),
        })
    return rows


__all__ = ["FAILURE_SPEC", "FAMILY_SPEC", "describe", "family_of",
           "fix_owner", "signal", "taxonomy_table"]

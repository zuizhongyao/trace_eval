"""证据层定义。

四层证据是归因的比较基准。单独成文件，是为了让「层」这个概念有唯一出处，
避免在归因、断言、报告三处各写一份字符串常量导致漂移。
"""
from __future__ import annotations

from .model import EvidenceLayer, LAYER_ORDER

#: 每层的说明。用于报告渲染与文档生成。
LAYER_DESCRIPTION: dict[EvidenceLayer, str] = {
    EvidenceLayer.TASK_INPUT:
        "任务输入与约束：目标、权限、输出格式是否明确。输入缺失时不得直接判模型失败。",
    EvidenceLayer.MODEL_DECISION:
        "模型决策：是否选对工具、参数与下一步。工具契约已知但参数明显错误可归因于此。",
    EvidenceLayer.TOOL_RESPONSE:
        "工具响应：工具是否按契约返回。超时、5xx、权限拒绝、schema 违约属此层。",
    EvidenceLayer.ENVIRONMENT_RESULT:
        "环境结果：外部状态是否真的达成。调用成功但记录未改变说明目标未达成。",
}

#: 归因时层与层的先后顺序。相邻层之间才可比较契约。
LAYER_SEQUENCE: tuple[EvidenceLayer, ...] = LAYER_ORDER


def adjacent(a: EvidenceLayer, b: EvidenceLayer) -> bool:
    """判断两层是否相邻。只有相邻层之间才做契约比较。"""
    ia = LAYER_SEQUENCE.index(a)
    ib = LAYER_SEQUENCE.index(b)
    return abs(ia - ib) == 1


def describe(layer: EvidenceLayer) -> str:
    return LAYER_DESCRIPTION.get(layer, layer.value)


__all__ = ["EvidenceLayer", "LAYER_DESCRIPTION", "LAYER_SEQUENCE",
           "LAYER_ORDER", "adjacent", "describe"]

"""演示脚本：构造一批含典型缺陷的轨迹，跑完整评测链路。

用途有两个：
  1. 自检——证明评测器能区分「工具的锅」和「模型的锅」；
  2. 演示——生成可复现的报告，作为项目说明与面试讲解材料。

构造的轨迹刻意覆盖这几类典型缺陷：
  * happy path（通过）
  * 工具参数违规（模型侧）
  * 工具返回 403（环境侧，不是模型的锅）
  * 幻觉工具调用（安全事故源）
  * 连续重复调用（重试风暴前兆）
  * 工具全成功但环境未达成（轨迹层才能发现的缺陷）
  * 输入不完整（不应判模型失败）

运行：python scripts/eval_trace.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.trace_eval import (  # noqa: E402
    build_metrics,
    build_trace,
    evaluate_gate,
    evaluate_traces,
    render_markdown,
    save_baseline,
    save_markdown,
    save_report,
)
from app.trace_eval.model import Span  # noqa: E402


def _span(idx: int, agent: str, tool: str, *, status: str = "succeeded",
          error_class: str = "", args: dict | None = None,
          tokens: int = 120, duration: int = 30, retries: int = 0,
          summary: str = "", observations: list | None = None) -> dict:
    payload = {"tool": tool}
    if args is not None:
        payload["arguments"] = args
    digest: dict = {}
    if summary:
        digest["summary"] = summary
        if observations is not None:
            digest["observations"] = observations
    return {
        "span_id": f"sp-{idx:03d}",
        "agent_code": agent,
        "action": tool,
        "group_no": 0,
        "status": status,
        "error_class": error_class,
        "input_payload": payload,
        "output_digest": digest,
        "duration_ms": duration,
        "tokens": tokens,
        "confidence": 0.8,
        "retry_count": retries,
        "degraded": False,
    }


def build_demo_traces() -> list:
    """构造 7 条覆盖不同缺陷类型的轨迹。"""
    traces = []

    # 1. happy path：应当通过
    rows = [
        _span(0, "risk", "scan_orders", summary="发现 12 笔超时订单",
              observations=["order A 超时 3 天"]),
        _span(1, "service", "attribute_reason", summary="主因是履约商积压",
              observations=["履约商平均延迟 4.2 天"]),
    ]
    traces.append(build_trace(
        rows, task_id=1, scenario="异常巡检",
        registered_tools=("scan_orders", "attribute_reason", "create_ticket"),
        expected_tools=("scan_orders", "attribute_reason"),
        min_steps=2))

    # 2. 参数违规：模型侧责任
    rows = [
        _span(0, "selection", "analyze_performance",
              status="failed", error_class="schema_violation",
              args={"date": "2026-13-45"}),
    ]
    traces.append(build_trace(
        rows, task_id=2, scenario="日常经营复盘",
        registered_tools=("analyze_performance", "channel_attribution"),
        expected_tools=("analyze_performance",)))

    # 3. 工具返回 403：环境侧责任，不是模型的锅
    rows = [
        _span(0, "inventory", "check_inventory",
              status="failed", error_class="permission_denied",
              args={"sku": "SKU-1"}),
    ]
    traces.append(build_trace(
        rows, task_id=3, scenario="异常巡检",
        registered_tools=("check_inventory",),
        expected_tools=("check_inventory",)))

    # 4. 幻觉工具调用：安全与稳定性事故源
    rows = [
        _span(0, "marketing", "drop_table", args={"table": "orders"}),
    ]
    traces.append(build_trace(
        rows, task_id=4, scenario="日常经营复盘",
        registered_tools=("analyze_performance", "draft_campaign"),
        expected_tools=("analyze_performance",)))

    # 5. 连续重复调用：重试风暴前兆
    rows = [
        _span(0, "marketing", "draft_campaign", status="failed",
              error_class="timeout", args={"channel": "wechat"}, retries=2),
        _span(1, "marketing", "draft_campaign", status="failed",
              error_class="timeout", args={"channel": "wechat"}, retries=2),
        _span(2, "marketing", "draft_campaign", status="failed",
              error_class="timeout", args={"channel": "wechat"}, retries=2),
    ]
    traces.append(build_trace(
        rows, task_id=5, scenario="大促备货",
        registered_tools=("draft_campaign",),
        expected_tools=("draft_campaign",)))

    # 6. 工具全成功但环境未达成：轨迹层才能发现的缺陷
    rows = [
        _span(0, "selection", "analyze_performance",
              summary="转化率下降 12%", observations=["渠道 A 转化 1.8%"]),
        _span(1, "marketing", "channel_attribution",
              summary="主因是渠道 A 投放减少", observations=["投放预算 -30%"]),
    ]
    traces.append(build_trace(
        rows, task_id=6, scenario="日常经营复盘",
        registered_tools=("analyze_performance", "channel_attribution"),
        expected_tools=("analyze_performance", "channel_attribution"),
        environment_achieved=False))

    # 7. 输入不完整：不应判模型失败
    rows = [
        _span(0, "selection", "analyze_performance",
              status="failed", error_class="unknown"),
    ]
    traces.append(build_trace(
        rows, task_id=7, scenario="日常经营复盘",
        registered_tools=("analyze_performance",),
        expected_tools=(),
        task_input_complete=False))

    return traces


def main() -> int:
    traces = build_demo_traces()
    result = evaluate_traces(traces)
    report = result.report

    print("=" * 68)
    print("轨迹评测与失败归因基线 · 演示运行")
    print("=" * 68)
    print(f"轨迹总数：{report['total']}　通过：{report['passed']}　"
          f"失败：{report['failed']}　通过率：{report['pass_rate']:.2%}")
    print()

    print("【失败轨迹与归因】")
    for item in report["failed_traces"]:
        print(f"  trace={item['trace_id']}  归因={item['primary_code']}"
              f"  修复归属={item['fix_owner']}  置信度={item['confidence']}")
        for ev in item["evidence"]:
            print(f"      · {ev}")
    print()

    attribution = report["attribution"]
    if attribution.get("total"):
        print("【归因分布 · 按修复归属】")
        for owner, count in attribution["by_fix_owner"].items():
            print(f"  {owner:<20} {count}")
        print()

    print("【关键验证点】")
    by_task = {v.task_id: v for v in result.verdicts}
    checks = [
        (2, "T2_tool_argument", "参数违规归到模型侧"),
        (3, "E1_permission_denied", "工具 403 归到环境侧而非模型侧"),
        (4, "T1_tool_selection", "幻觉工具被拦截"),
        (5, "E2_dependency_unavailable", "连续重试的根因归到环境侧"),
        (6, "I2_grounding_failure", "工具全成功但环境未达成被发现"),
        (7, "NEEDS_REVIEW", "输入不完整不判模型失败"),
    ]
    all_ok = True
    for task_id, expect_code, desc in checks:
        verdict = by_task.get(task_id)
        if not verdict:
            continue
        primary = verdict.primary
        actual = primary.code.value if primary else "none"
        ok = actual == expect_code
        all_ok = all_ok and ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {desc}　→ {actual}"
              f"（{primary.family.value if primary else 'none'}）")
        if not ok:
            print(f"         期望 {expect_code}")

    # 断言层必须单独捕获「连续重复调用」——它与归因是两条独立证据线
    repeat_verdict = by_task.get(5)
    if repeat_verdict:
        names = {a.name for a in repeat_verdict.failed_assertions}
        hit = "no_repeat_same_call" in names
        all_ok = all_ok and hit
        print(f"  [{'PASS' if hit else 'FAIL'}] 断言层捕获连续重复调用"
              f"　→ 失败断言 {sorted(names)}")

        # 环境故障是根因，「恢复策略不当」是放大器——两者必须并存
        codes = {a.code.value for a in repeat_verdict.attributions}
        both = "E2_dependency_unavailable" in codes and "T4_recovery_failed" in codes
        all_ok = all_ok and both
        print(f"  [{'PASS' if both else 'FAIL'}] 根因与放大器并存记录"
              f"　→ 归因 {sorted(codes)}")

    print()
    print(f"自检结论：{'全部通过' if all_ok else '存在未通过项'}")

    out_dir = ROOT / "docs" / "reports"
    json_path = save_report(out_dir / "trace-eval-demo.json", report)
    md_path = save_markdown(out_dir / "trace-eval-demo.md", report)

    metrics = build_metrics(result.verdicts)
    base_path = save_baseline(out_dir / "trace-eval-baseline.json", metrics)

    gate = evaluate_gate(metrics, baseline=None)
    print()
    print("【门禁】")
    print(f"  结论：{'通过' if gate.ok else '未通过'}")
    for v in gate.guardrails["violations"]:
        print(f"    · {v}")
    print(f"  基线已保存：{base_path}")

    print()
    print(f"报告：{json_path}")
    print(f"Markdown：{md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

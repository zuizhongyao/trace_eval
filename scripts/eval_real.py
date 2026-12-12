"""对灵枢真实执行记录跑轨迹评测。

这一步的目的是**校验归因规则在真实数据上是否成立**。
构造数据能证明机制存在，真实数据才能暴露规则缺陷——
如果连灵枢自己产生的失败都归不对，说明规则集需要打磨。

用法：
    python scripts/eval_real.py
"""
from __future__ import annotations

import json
import sys
from collections import Counter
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

TRACES_PATH = ROOT / "docs" / "reports" / "lingshu-traces.json"
#: 灵枢的真实 Agent 与工具映射。工具名 = agent_code + 动作，用于注册表。
REGISTERED_TOOLS = (
    "selection:挖掘潜力商品", "inventory:核算安全库存", "pricing:校验毛利空间",
    "risk:履约风险校验", "marketing:生成活动草稿", "service:归因售后工单",
    "risk:扫描异常订单", "service:售后归因", "selection:商品表现分析",
    "marketing:渠道归因", "inventory:检查库存影响", "risk:风险复核",
)

#: 各场景的期望工具序列（灵枢的 SCENARIOS 定义即剧本契约）。
EXPECTED_BY_SCENARIO = {
    "大促备货": ("selection:挖掘潜力商品", "inventory:核算安全库存"),
    "异常巡检": ("risk:扫描异常订单", "service:归因售后工单"),
    "日常经营复盘": ("selection:商品表现分析", "marketing:渠道归因"),
}


def tool_key(step: dict) -> str:
    """把步骤映射成「agent:action」形式。"""
    return f"{step['agent_code']}:{step['action']}"


def load_traces(path: Path | None = None) -> list[dict]:
    target = path or TRACES_PATH
    if not target.is_file():
        raise SystemExit(f"[!] 未找到轨迹文件：{target}\n"
                         f"    请先运行 scripts/collect_from_lingshu.py")
    return json.loads(target.read_text(encoding="utf-8"))


def _match_injection(raw: str) -> str:
    """从注入标记里反查注入类型。

    注入类型含下划线（low_confidence），按 "_" 盲切会得到 "low"。
    用真值表做最长前缀匹配，保证拿到完整的类型名。
    """
    from app.trace_eval import INJECTED_EXPECTATION
    best = ""
    for kind in INJECTED_EXPECTATION:
        if raw.startswith(kind) and len(kind) > len(best):
            best = kind
    return best or raw


def build_traces(raw: list[dict]) -> list:
    """把采集到的记录组装成待评测的轨迹。

    注册工具表按场景实际出现的步骤动态构造——因为注入故障后
    某些步骤可能未执行，用全集反而会造成误判。
    """
    traces = []
    for task in raw:
        steps = task["steps"]
        seen = {tool_key(s) for s in steps}
        registered = tuple(t for t in REGISTERED_TOOLS if t in seen) or tuple(seen)
        expected = EXPECTED_BY_SCENARIO.get(task["scenario"], ())
        expected = tuple(t for t in expected if t in seen) or expected
        # 注入类型：任务级标记优先，其次取任一被标记的步骤。
        # tag 可能是 inject_timeout，也可能是多注入组合 inject_timeout_crash。
        # 注意注入类型本身含下划线（low_confidence），不能按 "_" 盲切——
        # 必须用真值表反查最长匹配前缀。
        injected = ""
        tag = task["tag"]
        if tag.startswith("inject_"):
            injected = _match_injection(tag[len("inject_"):])
        traces.append(build_trace(
            steps,
            task_id=task["task_id"],
            scenario=task["scenario"],
            status=task["status"],
            terminal_state=task["status"],
            injected_kind=injected,
            registered_tools=registered,
            expected_tools=expected,
            forbidden_actions=(),
            min_steps=len(expected),
            meta={"tag": task["tag"]},
        ))
    return traces


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--traces", default=None,
                        help="轨迹文件路径，默认 docs/reports/lingshu-traces.json")
    parser.add_argument("--label", default="real",
                        help="报告标签，用于区分不同数据来源")
    args = parser.parse_args()

    trace_path = Path(args.traces) if args.traces else None
    raw = load_traces(trace_path)
    traces = build_traces(raw)
    result = evaluate_traces(traces)
    report = result.report

    print("=" * 72)
    print("灵枢真实执行记录 · 轨迹评测")
    print("=" * 72)
    print(f"真实任务：{report['total']}　真实步骤：{sum(len(t.spans) for t in traces)}")
    print(f"通过：{report['passed']}　失败：{report['failed']}　"
          f"通过率：{report['pass_rate']:.2%}")
    print()

    print("【逐任务结论】")
    by_task = {v.task_id: v for v in result.verdicts}
    tag_map = {t["task_id"]: t["tag"] for t in raw}
    for task in raw:
        verdict = by_task.get(task["task_id"])
        if not verdict:
            continue
        primary = verdict.primary
        code = primary.code.value if primary else "none"
        failed = [a.name for a in verdict.failed_assertions]
        print(f"  task {task['task_id']:>2} {task['scenario']:<8} "
              f"{tag_map[task['task_id']]:<24} {task['status']:<18} "
              f"→ {code:<26} {','.join(failed) or '-'}")
    print()

    attribution = report["attribution"]
    print("【真实归因分布】")
    if attribution.get("total"):
        for code, count in attribution["by_code"].items():
            print(f"  {code:<28} {count}")
    else:
        print("  （无归因）")
    print()

    print("【按修复归属】")
    for owner, count in attribution.get("by_fix_owner", {}).items():
        print(f"  {owner:<20} {count}")
    print()

    # 校验一：注入真值 → 归因是否判对。
    # 注入是人为制造的已知缺陷，归因如果判成别的类，是规则错了。
    print("【校验一：归因 vs 注入真值】")
    checks = [(t["task_id"], t["tag"]) for t in raw
              if t["tag"].startswith("inject_")]
    ok_list, bad_list = [], []
    for task_id, tag in checks:
        verdict = by_task.get(task_id)
        if not verdict:
            continue
        chk = verdict.injection_check or {}
        # 归因可能有「根因 + 放大器」多条，全部列出才准确
        all_codes = sorted({a.code.value for a in verdict.attributions})
        actual = "+".join(all_codes) if all_codes else chk.get("actual", "-")
        line = (f"  task {task_id:>2} {tag:<26} 期望={chk.get('expected', '-'):<28} "
                f"实际={actual:<40} "
                f"{'PASS' if chk.get('ok') else 'FAIL'}")
        print(line)
        (ok_list if chk.get("ok") else bad_list).append((task_id, tag, chk))
    print(f"  → 命中 {len(ok_list)}/{len(checks)}")
    if bad_list:
        for task_id, tag, chk in bad_list:
            print(f"     未命中：task {task_id} {tag} — {chk.get('reason')}")
    print()

    # 校验二：防护生效的轨迹不应算失败
    print("【校验二：防护生效不计为失败】")
    guard_tasks = [(t["task_id"], t["tag"], t["status"]) for t in raw
                   if t["status"] in ("awaiting_approval", "awaiting_human")]
    guard_ok = []
    for task_id, tag, status in guard_tasks:
        verdict = by_task.get(task_id)
        if not verdict:
            continue
        effective = verdict.guard_effective
        guard_ok.append(effective)
        print(f"  task {task_id:>2} {tag:<26} status={status:<18} "
              f"防护生效={effective} 判定={'通过' if verdict.passed else '失败'}")
    if guard_ok and all(guard_ok):
        print("  [PASS] 防护生效的轨迹均未被判为失败")
    elif guard_ok:
        print(f"  [FAIL] {len(guard_ok) - sum(guard_ok)} 个防护轨迹被误判为失败")
    print()

    # 校验三：正常路径不应被误判
    print("【校验三：正常路径不被误判】")
    normal = [t for t in raw if t["tag"] == "normal"]
    wrong = []
    for t in normal:
        verdict = by_task.get(t["task_id"])
        if not verdict:
            continue
        fails = [a.name for a in verdict.failed_assertions if a.severity == "error"]
        print(f"  task {t['task_id']}: "
              f"{'→ 无错误断言' if not fails else '→ ' + ','.join(fails)}")
        if fails:
            wrong.append(t["task_id"])
    if wrong:
        print(f"  [FAIL] {len(wrong)} 个正常任务被错误断言拦截")
    else:
        print("  [PASS] 正常路径未被误判")
    print()

    # 校验四：防护挂起类任务（正常流程走到审批/仲裁闸）不应被误判
    guard_tagged = [t for t in raw if t["tag"].startswith("guard_")]
    if guard_tagged:
        bad = []
        for t in guard_tagged:
            verdict = by_task.get(t["task_id"])
            if not verdict:
                continue
            fails = [a.name for a in verdict.failed_assertions if a.severity == "error"]
            if fails:
                bad.append((t["task_id"], fails))
        print("【校验四：防护挂起类不被误判】")
        for t in guard_tagged:
            verdict = by_task.get(t["task_id"])
            fails = ([a.name for a in verdict.failed_assertions
                      if a.severity == "error"] if verdict else ["?"])
            print(f"  task {t['task_id']} {t['tag']:<24} "
                  f"{'→ 无错误断言' if not fails else '→ ' + ','.join(fails)}")
        print(f"  [{'PASS' if not bad else 'FAIL'}] 防护挂起类"
              f"{'未被误判' if not bad else f'{len(bad)} 个被误判'}")
        print()

    metrics = build_metrics(result.verdicts)
    gate = evaluate_gate(metrics, baseline=None)
    print("【门禁】")
    print(f"  结论：{'通过' if gate.ok else '未通过'}")
    for v in gate.guardrails["violations"]:
        print(f"    · {v}")

    out_dir = ROOT / "docs" / "reports"
    json_path = save_report(out_dir / f"trace-eval-{args.label}.json", report)
    md_path = save_markdown(out_dir / f"trace-eval-{args.label}.md", report)
    base_path = save_baseline(out_dir / f"trace-eval-{args.label}-baseline.json", metrics)

    print()
    print(f"报告：{json_path}")
    print(f"Markdown：{md_path}")
    print(f"基线：{base_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

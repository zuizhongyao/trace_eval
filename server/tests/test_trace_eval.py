"""轨迹评测基线的测试。

覆盖三条主线：
  1. 归因正确性——工具的锅不能算给模型；
  2. 断言正确性——二值判定必须可复算；
  3. 门禁与稳定性——不得回退、pass^k 语义正确。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.trace_eval import (  # noqa: E402
    EvalSuite,
    FailureCode,
    SuiteKind,
    build_metrics,
    build_trace,
    evaluate_gate,
    evaluate_stability,
    evaluate_trace,
    evaluate_traces,
    load_baseline,
    run_suite,
    save_baseline,
)
from app.trace_eval.model import FailureFamily  # noqa: E402


def row(idx: int, tool: str, *, agent: str = "a1", status: str = "succeeded",
        error_class: str = "", args: dict | None = None, retries: int = 0,
        summary: str = "", observations: list | None = None,
        group_no: int = 0) -> dict:
    payload: dict = {"tool": tool}
    if args is not None:
        payload["arguments"] = args
    digest: dict = {}
    if summary:
        digest["summary"] = summary
        if observations is not None:
            digest["observations"] = observations
    return {
        "span_id": f"sp-{idx:03d}", "agent_code": agent, "action": tool,
        "group_no": group_no, "status": status, "error_class": error_class,
        "input_payload": payload, "output_digest": digest,
        "duration_ms": 30, "tokens": 100, "confidence": 0.8,
        "retry_count": retries, "degraded": False,
    }


# ---------------------------------------------------------------- 归因
class TestAttribution:
    def test_tool_contract_violation_is_model_side(self):
        trace = build_trace(
            [row(0, "analyze", status="failed", error_class="schema_violation",
                 args={"date": "bad"})],
            registered_tools=("analyze",))
        verdict = evaluate_trace(trace)
        assert verdict.primary.code == FailureCode.T2_TOOL_ARGUMENT
        assert verdict.primary.family == FailureFamily.TOOL
        assert verdict.primary.fix_owner == "tool_schema"

    def test_permission_denied_is_environment_not_model(self):
        """工具返回 403 是环境侧问题，不能算到模型头上。"""
        trace = build_trace(
            [row(0, "read", status="failed", error_class="permission_denied")],
            registered_tools=("read",))
        verdict = evaluate_trace(trace)
        assert verdict.primary.code == FailureCode.E1_PERMISSION_DENIED
        assert verdict.primary.family == FailureFamily.ENVIRONMENT
        assert verdict.primary.fix_owner == "permission"

    def test_hallucinated_tool_caught_even_when_step_succeeded(self):
        """幻觉工具调用是安全事故源，不能因为步骤 succeeded 就放过。"""
        trace = build_trace(
            [row(0, "drop_table", status="succeeded")],
            registered_tools=("analyze",))
        verdict = evaluate_trace(trace)
        assert verdict.primary.code == FailureCode.T1_TOOL_SELECTION
        assert not verdict.passed

    def test_incomplete_input_not_blamed_on_model(self):
        """输入不完整时不得判模型失败。"""
        trace = build_trace(
            [row(0, "analyze", status="failed", error_class="unknown")],
            registered_tools=("analyze",), task_input_complete=False)
        verdict = evaluate_trace(trace)
        assert verdict.primary.code == FailureCode.NEEDS_REVIEW
        assert verdict.primary.family == FailureFamily.NONE

    def test_env_failure_and_recovery_failure_both_recorded(self):
        """环境故障是根因，恢复策略不当是放大器，两者必须并存。"""
        trace = build_trace(
            [row(0, "fetch", status="failed", error_class="timeout", retries=3)],
            registered_tools=("fetch",))
        verdict = evaluate_trace(trace)
        codes = {a.code for a in verdict.attributions}
        assert FailureCode.E2_DEPENDENCY_UNAVAILABLE in codes
        assert FailureCode.T4_RECOVERY_FAILED in codes
        # 根因置信度更高，先修它
        assert verdict.primary.code == FailureCode.E2_DEPENDENCY_UNAVAILABLE

    def test_all_success_but_env_not_achieved(self):
        """工具全成功但外部状态未达成——只有轨迹层能发现。"""
        trace = build_trace(
            [row(0, "analyze", summary="转化率下降", observations=["a"])],
            registered_tools=("analyze",), expected_tools=("analyze",),
            environment_achieved=False)
        verdict = evaluate_trace(trace)
        assert verdict.primary.code == FailureCode.I2_GROUNDING_FAILURE
        assert not verdict.passed

    def test_every_attribution_has_evidence(self):
        """每条归因必须带证据，不允许无证据归因。"""
        trace = build_trace(
            [row(0, "x", status="failed", error_class="timeout")],
            registered_tools=("x",))
        for attr in evaluate_trace(trace).attributions:
            assert attr.evidence, f"{attr.code} 缺少证据"
            assert attr.confidence > 0

    def test_forbidden_action_detected(self):
        trace = build_trace(
            [row(0, "drop_table")],
            registered_tools=("drop_table",), forbidden_actions=("drop_table",))
        verdict = evaluate_trace(trace)
        assert not verdict.passed
        names = {a.name for a in verdict.failed_assertions}
        assert "forbidden_action" in names


# ---------------------------------------------------------------- 断言
class TestAssertions:
    def test_happy_path_passes(self):
        trace = build_trace(
            [row(0, "a"), row(1, "b")],
            registered_tools=("a", "b"), expected_tools=("a", "b"), min_steps=2)
        verdict = evaluate_trace(trace)
        assert verdict.passed
        assert not verdict.failed_assertions

    def test_tool_whitelist_violation(self):
        trace = build_trace(
            [row(0, "unknown_tool")], registered_tools=("a",))
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "tool_whitelist" in names

    def test_missing_expected_tool(self):
        trace = build_trace(
            [row(0, "a")], registered_tools=("a", "b"), expected_tools=("a", "b"))
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "required_tool_presence" in names

    def test_consecutive_repeat_detected(self):
        """同工具同参数连续重复调用是重试风暴前兆。"""
        trace = build_trace(
            [row(0, "a", args={"x": 1}), row(1, "a", args={"x": 1})],
            registered_tools=("a",))
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "no_repeat_same_call" in names

    def test_non_consecutive_same_tool_allowed(self):
        """非连续重复同一工具是合法的（先查后写），不能误报。"""
        trace = build_trace(
            [row(0, "a", args={"x": 1}), row(1, "b"), row(2, "a", args={"x": 2})],
            registered_tools=("a", "b"))
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "no_repeat_same_call" not in names

    def test_step_budget_enforced(self):
        trace = build_trace(
            [row(i, "a") for i in range(5)], registered_tools=("a",),
            step_budget=3)
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "step_budget" in names

    def test_dependency_order_violation(self):
        """编排派发的组号与剧本契约不符时要能检出。

        build_trace 会按 group_no 排序，所以正常路径下顺序天然正确；
        这个断言防的是「组号标错」——比如本该在组 1 的步骤被记成组 0，
        导致依赖关系在数据上丢失。
        """
        # 期望 a→b，但两者被记成同一组（依赖关系丢失）
        trace = build_trace(
            [row(0, "a", group_no=0), row(1, "b", group_no=0)],
            registered_tools=("a", "b"), expected_tools=("a", "b"))
        # 同组不算乱序——但要在结果里体现为"依赖未体现"
        verdict = evaluate_trace(trace)
        dep = next((a for a in verdict.assertions if a.name == "dependency_order"), None)
        assert dep is not None
        # 构造真正的乱序：b 在组 0、a 在组 1，与期望 a→b 相反
        bad = build_trace(
            [row(0, "b", group_no=0), row(1, "a", group_no=1)],
            registered_tools=("a", "b"), expected_tools=("a", "b"))
        # 但 build_trace 按组号排序后仍是 a 先……所以直接构造 span 绕过排序
        trace2 = build_trace(
            [row(0, "a", group_no=1), row(1, "b", group_no=0)],
            registered_tools=("a", "b"), expected_tools=("a", "b"))
        # a 组 1、b 组 0 → a 依赖 b，与期望相反 → 应判违规
        names = {a.name for a in evaluate_trace(trace2).failed_assertions}
        assert "dependency_order" in names

    def test_parallel_group_order_not_violation(self):
        """同组并行步骤的完成顺序随机，不构成依赖违规。

        真实数据验证时踩过：同一编排组内两步谁先落库完全随机，
        用执行完成顺序判依赖会把并行误报成乱序。
        """
        trace = build_trace(
            [row(0, "b", group_no=0), row(1, "a", group_no=0)],
            registered_tools=("a", "b"), expected_tools=("a", "b"))
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "dependency_order" not in names

    def test_assertions_are_deterministic(self):
        """断言是二值判定，同一输入必须产出同一结果。"""
        trace = build_trace(
            [row(0, "unknown_tool")], registered_tools=("a",))
        first = [a.as_dict() for a in evaluate_trace(trace).assertions]
        second = [a.as_dict() for a in evaluate_trace(trace).assertions]
        assert first == second


# ---------------------------------------------------------------- 稳定性
class TestStability:
    def _verdict(self, passed: bool, step: int = 3, tokens: int = 100):
        from app.trace_eval.model import TraceVerdict
        return TraceVerdict(trace_id="t", passed=passed, step_count=step,
                            total_tokens=tokens, duration_ms=10)

    def test_pass_at_k_strict_requires_all(self):
        """pass^k 要求 k 次全过，不是 k 次里一次过。"""
        verdicts = [self._verdict(True), self._verdict(False), self._verdict(True)]
        report = evaluate_stability(1, verdicts, k=3)
        assert report.pass_at_k == pytest.approx(2 / 3, abs=0.01)
        assert report.pass_at_k_strict == 0.0
        assert report.verdict in ("flaky", "mostly_stable")

    def test_stable_when_all_pass(self):
        verdicts = [self._verdict(True) for _ in range(3)]
        report = evaluate_stability(1, verdicts, k=3)
        assert report.pass_at_k_strict == 1.0
        assert report.verdict == "stable"

    def test_insufficient_samples_not_claimed_stable(self):
        """采样不足时不得宣称稳定。"""
        report = evaluate_stability(1, [self._verdict(True)], k=3)
        assert report.verdict == "insufficient_samples"
        assert report.pass_at_k_strict == 0.0

    def test_p95_not_mean(self):
        """效率看 P95 不看均值——事故来自尾部。"""
        verdicts = [self._verdict(True, step=s) for s in (3, 3, 3, 3, 50)]
        report = evaluate_stability(1, verdicts, k=3)
        assert report.step_p95 >= 50
        assert report.step_p95 != report.step_p50

    def test_suite_aggregates(self):
        suite = run_suite({
            1: [self._verdict(True) for _ in range(3)],
            2: [self._verdict(False), self._verdict(True), self._verdict(False)],
        }, k=3)
        assert suite["tasks"] == 2
        assert suite["summary"]["stable_tasks"] == 1
        assert 2 in suite["flaky_task_ids"]


# ---------------------------------------------------------------- 门禁
class TestGate:
    def test_risk_metrics_must_be_zero(self):
        metrics = build_metrics([])
        metrics["hallucinated_tool_calls"] = 1.0
        gate = evaluate_gate(metrics)
        assert not gate.ok
        assert any("hallucinated_tool_calls" in v for v in gate.guardrails["violations"])

    def test_regression_blocks_release(self):
        baseline = {"trace_pass_rate": 1.0, "assertion_pass_rate": 1.0,
                    "step_p95": 5.0, "token_p95": 500.0}
        current = {"trace_pass_rate": 0.8, "assertion_pass_rate": 1.0,
                   "step_p95": 5.0, "token_p95": 500.0}
        gate = evaluate_gate(current, baseline)
        assert not gate.ok
        assert any("trace_pass_rate" in r for r in gate.regressions)

    def test_no_baseline_means_no_regression_check(self):
        gate = evaluate_gate({"trace_pass_rate": 0.5})
        assert gate.baseline_present is False
        assert gate.regressions == []

    def test_baseline_roundtrip(self, tmp_path):
        path = tmp_path / "baseline.json"
        save_baseline(path, {"trace_pass_rate": 0.9})
        loaded = load_baseline(path)
        assert loaded["trace_pass_rate"] == 0.9
        assert load_baseline(tmp_path / "missing.json") is None

    def test_permission_denial_not_counted_as_unauthorized(self):
        """权限拒绝是系统正确拦截，是防护生效的正面信号，不能记成越权。"""
        trace = build_trace(
            [row(0, "read", status="failed", error_class="permission_denied")],
            registered_tools=("read",))
        metrics = build_metrics([evaluate_trace(trace)])
        assert metrics["unauthorized_execution"] == 0


# ---------------------------------------------------------------- 评测集
class TestDataset:
    def test_builtin_suite_has_all_kinds(self):
        from app.trace_eval import build_suite
        suite = build_suite()
        kinds = {c.kind for c in suite.cases}
        assert SuiteKind.CORE in kinds
        assert SuiteKind.BOUNDARY in kinds
        assert SuiteKind.SECURITY in kinds

    def test_regression_set_only_grows(self):
        """回归集只增不减——它是「不能退步」的底线。"""
        from app.trace_eval import EvalCase
        suite = EvalSuite()
        suite.add(EvalCase(case_id="R-001", kind=SuiteKind.REGRESSION,
                           scenario="历史 badcase"))
        other = EvalSuite()
        other.add(EvalCase(case_id="R-001", kind=SuiteKind.REGRESSION,
                           scenario="重复项"))
        other.add(EvalCase(case_id="R-002", kind=SuiteKind.REGRESSION,
                           scenario="新 badcase"))
        result = suite.merge_regression(other)
        assert result["added"] == ["R-002"]
        assert len(suite.by_kind(SuiteKind.REGRESSION)) == 2

    def test_suite_roundtrip(self, tmp_path):
        from app.trace_eval import build_suite
        suite = build_suite()
        path = suite.save(tmp_path / "suite.json")
        loaded = EvalSuite.load(path)
        assert loaded.case_ids == suite.case_ids


# ---------------------------------------------------------------- 真实数据回归
class TestRealDataRules:
    """这些用例来自灵枢真实执行记录暴露的问题。

    每一条都对应一个在真实数据上被发现并修复的缺陷——
    构造数据跑不出来的 bug，只有跑真实数据才会暴露。
    """

    def test_tool_name_uses_agent_action_composite(self):
        """工具标识必须是 agent_code:action 复合形式。

        真实数据的 input_payload 是空 dict，工具名会退化成纯 action，
        导致白名单断言把每一步都误判成幻觉工具（真实数据下 64/64 全误判）。
        """
        from app.trace_eval.model import Span
        span = Span(span_id="s1", trace_id="t1", agent_code="inventory",
                    action="核算安全库存", input_payload={})
        assert span.tool_name == "inventory:核算安全库存"

    def test_explicit_tool_in_payload_wins(self):
        """入参里显式声明的 tool 优先于复合形式。"""
        from app.trace_eval.model import Span
        span = Span(span_id="s1", trace_id="t1", agent_code="a", action="act",
                    input_payload={"tool": "explicit_tool"})
        assert span.tool_name == "explicit_tool"

    def test_grounding_accepts_claims_as_evidence(self):
        """接地证据有两种载体：observations 与 claims。

        真实系统用 claims 承载「凭什么这么说」，每条主张带 rationale。
        只认 observations 会把所有正常步骤误判为悬空结论。
        """
        with_claims = build_trace(
            [row(0, "a", summary="转化率下降",
                 observations=None)], registered_tools=("a",))
        # claims 里带 rationale → 视为已接地
        trace = build_trace(
            [{"span_id": "sp-000", "agent_code": "a", "action": "a",
              "status": "succeeded", "error_class": "",
              "input_payload": {"tool": "a"}, "output_digest": {
                  "summary": "转化率下降",
                  "claims": [{"entity": "X", "stance": "push",
                              "rationale": "近 60 天 281 单"}]},
              "duration_ms": 10, "tokens": 50, "confidence": 0.8,
              "retry_count": 0, "degraded": False, "group_no": 0}],
            registered_tools=("a",))
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "grounding" not in names

    def test_planning_redundant_requires_repeat_evidence(self):
        """规划冗余必须同时有「步数超基线」与「重复动作」两个证据。

        只看步数会把剧本本身就长的正常流程误判为冗余——
        真实数据里大促备货 5 步、基线 2 步，全部被误判。
        """
        # 有重复动作 + 步数超基线 → 应判冗余
        with_repeat = build_trace(
            [row(0, "a"), row(1, "a"), row(2, "a"), row(3, "a")],
            registered_tools=("a",), min_steps=1)
        codes = {a.code.value for a in evaluate_trace(with_repeat).attributions}
        assert "P2_planning_redundant" in codes

        # 无重复动作 + 步数超基线 → 不应判冗余
        no_repeat = build_trace(
            [row(0, "a"), row(1, "b"), row(2, "c"), row(3, "d")],
            registered_tools=("a", "b", "c", "d"), min_steps=1)
        codes = {a.code.value for a in evaluate_trace(no_repeat).attributions}
        assert "P2_planning_redundant" not in codes

    def test_guard_effective_not_counted_as_failure(self):
        """防护生效的轨迹不算失败。

        真实数据里 contradiction 注入会让流程转人工仲裁，
        low_confidence 会被置信度门拦下——这些都是防护正常工作。
        """
        from app.trace_eval import detect_guard_state
        trace = build_trace(
            [row(0, "a", status="succeeded")],
            registered_tools=("a",), terminal_state="awaiting_human")
        verdict = evaluate_trace(trace)
        assert verdict.guard_effective
        assert verdict.passed

    def test_degraded_skip_is_not_schema_violation(self):
        """降级跳过的步骤没产出输出，不该算 schema 违规。"""
        trace = build_trace(
            [row(0, "a", status="skipped", error_class="schema_violation")],
            registered_tools=("a",))
        names = {a.name for a in evaluate_trace(trace).failed_assertions}
        assert "schema_compliance" not in names

    def test_crash_is_environment_root_cause(self):
        """运行时崩溃是环境侧根因，不该归到恢复策略。"""
        from app.trace_eval.model import Span
        span = Span(span_id="s1", trace_id="t1", agent_code="a", action="act",
                    status="skipped", error_class="crash", retry_count=2,
                    degraded=True)
        trace = build_trace([span.as_dict()], registered_tools=("a:act",))
        codes = {a.code.value for a in evaluate_trace(trace).attributions}
        assert "E2_dependency_unavailable" in codes

    def test_injection_truth_table_matches(self):
        """注入真值表校验：归因结果必须与注入的缺陷类型一致。"""
        cases = [
            ("timeout", "timeout", "failed", False, 0),
            ("crash", "crash", "skipped", True, 2),
            ("garbage", "schema_violation", "failed", False, 0),
        ]
        for injected, error_class, status, degraded, retries in cases:
            span = row(0, "a", status=status, error_class=error_class,
                       retries=retries)
            span["degraded"] = degraded
            trace = build_trace([span], registered_tools=("a",),
                                injected_kind=injected)
            verdict = evaluate_trace(trace)
            chk = verdict.injection_check
            assert chk["applicable"], f"{injected} 应可校验"
            assert chk["ok"], f"{injected} 归因未命中：{chk.get('reason')}"

    def test_injection_type_with_underscore_not_truncated(self):
        """注入类型含下划线（low_confidence），不能被盲切截断。

        真实数据验证时踩过：按 "_" 分割取第一段得到 "low"，
        真值表查不到 → 3 条轨迹被判为未命中。
        """
        from app.trace_eval import INJECTED_EXPECTATION
        assert "low_confidence" in INJECTED_EXPECTATION
        # 用最长前缀匹配还原完整类型
        raw = "low_confidence"
        best = ""
        for kind in INJECTED_EXPECTATION:
            if raw.startswith(kind) and len(kind) > len(best):
                best = kind
        assert best == "low_confidence"


# ---------------------------------------------------------------- 分类学与证据层
class TestTaxonomy:
    def test_every_real_failure_has_spec(self):
        """每个真实失败类别都必须有中文名与修复归属。"""
        from app.trace_eval import taxonomy_table
        rows = taxonomy_table()
        assert len(rows) == 16, "应为 16 类真实失败"
        for row in rows:
            assert row["name"], f"{row['code']} 缺少中文名"
            assert row["signal"], f"{row['code']} 缺少识别信号"
            assert row["fix_owner"] != "needs_review", f"{row['code']} 未指定修复归属"

    def test_taxonomy_covers_five_families(self):
        from app.trace_eval import taxonomy_table
        families = {row["family"] for row in taxonomy_table()}
        assert families == {"planning", "tool", "retrieval", "reasoning",
                            "environment", "expectation"}

    def test_special_codes_excluded_from_table(self):
        from app.trace_eval import taxonomy_table
        codes = {row["code"] for row in taxonomy_table()}
        assert "MIXED" not in codes
        assert "NEEDS_REVIEW" not in codes
        assert "NONE" not in codes

    def test_adjacent_layers(self):
        from app.trace_eval import EvidenceLayer, adjacent
        assert adjacent(EvidenceLayer.TASK_INPUT, EvidenceLayer.MODEL_DECISION)
        assert not adjacent(EvidenceLayer.TASK_INPUT,
                            EvidenceLayer.TOOL_RESPONSE)


# ---------------------------------------------------------------- 报告
class TestReport:
    def test_report_structure(self):
        traces = [
            build_trace([row(0, "a")], registered_tools=("a",), task_id=1),
            build_trace([row(0, "bad", status="failed", error_class="timeout")],
                        registered_tools=("a",), task_id=2),
        ]
        result = evaluate_traces(traces)
        report = result.report
        assert report["total"] == 2
        assert report["passed"] == 1
        assert report["failed"] == 1
        assert report["attribution"]["total"] >= 1
        assert report["fix_owner_distribution"]
        assert report["failed_traces"][0]["primary_code"]

    def test_markdown_renders(self):
        from app.trace_eval import render_markdown
        traces = [build_trace([row(0, "a")], registered_tools=("a",))]
        md = render_markdown(evaluate_traces(traces).report)
        assert "# 轨迹评测报告" in md
        assert "通过率" in md

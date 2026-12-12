"""从灵枢的真实执行记录中采集轨迹。

这解决的是「评测集来源」问题：轨迹评测不能只在构造数据上证明有效，
必须在真实执行记录上跑一遍，验证归因规则是否成立。

用法：
    python scripts/collect_from_lingshu.py            # 跑真实编排并采集
    python scripts/collect_from_lingshu.py --replay   # 只读已有数据库采集

口径：
  * 数据来源是灵枢编排器**真实执行**产生的 agent_task_steps 记录，
    不是手工构造的样例；
  * 但 LLM 调用走灵枢的确定性 Provider（无 Key 时自动降级），
    所以**模型侧行为不代表真实模型**——轨迹形状、失败路径、审批中断、
    故障注入分支都是真实的；
  * 因此本采集证明的是「评测内核能处理真实执行链路」，
    不证明「真实模型的失败分布」。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINGSHU = Path(r"G:/03_AI_Info/vb_app/灵枢")
sys.path.insert(0, str(ROOT / "server"))


def bootstrap() -> None:
    """环境变量必须在 import app.* 之前钉住（pydantic-settings 优先于 .env）。"""
    # 默认连远程 PG；用 LINGSHU_DATABASE_URL 可覆盖。
    os.environ.setdefault(
        "DATABASE_URL",
        "postgresql+psycopg://linghub:linghub@192.168.150.101:5432/linghub")
    os.environ["AUTO_CREATE_TABLES"] = "false"
    os.environ["INSPECT_INTERVAL_SEC"] = "3600"
    os.environ["RATE_LIMIT_PER_MIN"] = "100000"
    # 注意：这里**不能**清空 LLM_API_KEY / DASHSCOPE_API_KEY。
    # 清掉会让灵枢静默降级到确定性引擎，采到的是模板文案而非真实模型输出——
    # 而且降级不留痕的话根本看不出来，只会觉得「数据怎么都一样」。
    # 要跑确定性引擎对比时，用环境变量 LINGSHU_FORCE_DETERMINISTIC=1 显式开启。
    if os.environ.get("LINGSHU_FORCE_DETERMINISTIC") == "1":
        os.environ["LLM_API_KEY"] = ""
        os.environ["DASHSCOPE_API_KEY"] = ""
        print("[!] LINGSHU_FORCE_DETERMINISTIC=1 → 强制走确定性引擎")


def _slug(text: str) -> str:
    """生成 ASCII 安全的短标识（HTTP 头只能编码 ASCII）。"""
    return "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in text)[:24]


def run_real_orchestration(scenarios: list[str]) -> list[dict]:
    """用灵枢真实编排器跑一轮，产出真实执行记录。

    覆盖三类路径：
      * 正常完成
      * 审批中断（needs_approval 的步骤会真的挂起）
      * 故障注入（timeout / crash / garbage / contradiction / low_confidence）
    """
    if str(LINGSHU / "server") not in sys.path:
        sys.path.insert(0, str(LINGSHU / "server"))

    from fastapi.testclient import TestClient

    from app.db import Base, SessionLocal, engine
    from app.main import app
    from app.seed import ensure_seed

    Base.metadata.create_all(engine)
    ensure_seed()

    collected: list[dict] = []

    def _override():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[__import__("app.db", fromlist=["get_db"]).get_db] = _override

    with TestClient(app) as client:
        # 登录拿 token（ops 账号是 operator 角色，可触发编排）
        resp = client.post("/api/v1/auth/login",
                           json={"username": "ops", "password": "Ops@123"})
        if resp.status_code != 200:
            print(f"[!] 登录失败：{resp.status_code} {resp.text[:200]}")
            return collected
        data = resp.json()
        token = data.get("data", data).get("access_token")
        headers = {"Authorization": f"Bearer {token}"}

        # 真实任务：正常路径 + 各故障注入类型
        # 注入必须打在**该场景真实存在的 Agent** 上，否则注入落空、
        # 轨迹上看不到任何故障，评测器自然无法捕获——那不是评测的锅，
        # 是采集没制造出真实故障。
        SCENARIO_AGENTS = {
            "大促备货": ("marketing", "inventory"),
            "异常巡检": ("inventory", "risk"),
            "日常经营复盘": ("marketing", "risk"),
        }
        jobs = []
        for scenario in scenarios:
            jobs.append({"scenario": scenario, "payload": {"channel": "wechat"},
                         "inject": None, "tag": "normal"})
        for scenario in scenarios:
            target = SCENARIO_AGENTS[scenario][0]
            for kind in ("timeout", "crash", "garbage", "contradiction",
                         "low_confidence"):
                jobs.append({"scenario": scenario, "payload": {"channel": "wechat"},
                             "inject": {target: kind}, "tag": f"inject_{kind}"})

        for job in jobs:
            body = {"scenario": job["scenario"], "payload": job["payload"]}
            if job["inject"]:
                body["inject"] = job["inject"]
            # 写接口必须携带幂等键，否则 400。
            # 注意：幂等键必须可 ASCII 编码，场景名含中文不能直接拼进去。
            scenario_slug = _slug(job["scenario"])
            job_headers = dict(headers)
            job_headers["Idempotency-Key"] = (
                f"trace-{scenario_slug}-{job['tag']}-{uuid.uuid4().hex[:8]}")
            r = client.post("/api/v1/agents/tasks", json=body, headers=job_headers)
            if r.status_code not in (200, 201):
                print(f"[!] 建任务失败 {job['scenario']}/{job['tag']}: "
                      f"{r.status_code} {r.text[:160]}")
                continue
            data = r.json()
            task = data.get("data", data)
            task_id = task.get("id")
            print(f"  · {job['scenario']} / {job['tag']} -> task {task_id} "
                  f"status={task.get('status')}")

            # 把该任务的步骤记录落盘
            from app.db import SessionLocal as _S
            from app.models import AgentTaskStep
            db = _S()
            try:
                rows = db.query(AgentTaskStep).filter(
                    AgentTaskStep.task_id == task_id).all()
                collected.append({
                    "task_id": task_id,
                    "scenario": job["scenario"],
                    "tag": job["tag"],
                    "status": task.get("status", ""),
                    "steps": [{
                        "span_id": f"sp-{i:03d}",
                        "agent_code": s.agent_code,
                        "action": s.action,
                        "group_no": s.group_no,
                        "status": s.status,
                        "error_class": s.error_class,
                        "input_payload": s.input_payload or {},
                        "output_digest": s.output_digest or {},
                        "duration_ms": s.duration_ms,
                        "tokens": s.tokens,
                        "confidence": s.confidence,
                        "retry_count": s.retry_count,
                        "degraded": s.degraded,
                        "injected_kind": s.injected_kind,
                    } for i, s in enumerate(rows)],
                })
            finally:
                db.close()

    return collected


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "docs" / "reports" / "lingshu-traces.json"))
    args = parser.parse_args()

    bootstrap()
    print("=" * 60)
    print("从灵枢真实执行记录采集轨迹")
    print("=" * 60)

    traces = run_real_orchestration(["大促备货", "异常巡检", "日常经营复盘"])
    if not traces:
        print("[!] 未采集到轨迹")
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(traces, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")

    total_steps = sum(len(t["steps"]) for t in traces)
    print()
    print(f"采集任务数：{len(traces)}　步骤数：{total_steps}")
    print(f"输出：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

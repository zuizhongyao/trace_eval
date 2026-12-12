"""连接远程 PostgreSQL，采集灵枢真实执行记录。

与 collect_from_lingshu.py 的区别：
  * 那个脚本**跑**一遍编排产生新数据；
  * 这个脚本**读**数据库里已有的执行记录，包括此前跑过的全部任务。

两种来源互补：
  * 跑出来的新数据带故障注入，可与注入真值比对；
  * 库里已有的数据是真实使用痕迹，反映真实失败分布。

用法：
    python scripts/collect_from_pg.py
    python scripts/collect_from_pg.py --dsn "postgresql+psycopg://linghub:linghub@192.168.150.101:5432/linghub"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

#: 默认连接串。端口按灵枢 docker-compose.yml 声明的 5432。
DEFAULT_DSN = "postgresql+psycopg://linghub:linghub@192.168.150.101:5432/linghub"


def _pick_dsn(explicit: str | None) -> str:
    """连接优先级：显式参数 > 环境变量 > 默认值。"""
    return (explicit or os.environ.get("LINGSHU_DATABASE_URL") or DEFAULT_DSN).strip()


def _derive_tag(inject: dict, status: str) -> str:
    """从 inject 字段还原任务标签。

    `inject` 形如 `{"marketing": "timeout"}`，表示对 marketing Agent 注入了
    timeout 故障。没有 inject 的任务按状态区分——审批/仲裁挂起也是
    「防护生效」的一类样本，不能与正常完成混在一起。
    """
    if inject:
        kinds = sorted(set(str(v) for v in inject.values() if v))
        if kinds:
            return "inject_" + "_".join(kinds)
    if status in ("awaiting_approval", "awaiting_human"):
        return f"guard_{status}"
    return "normal"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", default=None, help="SQLAlchemy 风格 DSN")
    parser.add_argument("--out", default=str(ROOT / "docs" / "reports" / "lingshu-pg-traces.json"))
    parser.add_argument("--limit", type=int, default=500, help="最多取多少个任务")
    args = parser.parse_args()

    dsn = _pick_dsn(args.dsn)
    print("=" * 64)
    print("从远程 PostgreSQL 采集灵枢真实执行记录")
    print("=" *64)
    print(f"DSN：{dsn.replace(dsn.split('@')[-1], '***') if '@' in dsn else dsn}")

    # 环境变量必须在 import app.* 之前钉住
    os.environ["DATABASE_URL"] = dsn
    os.environ["AUTO_CREATE_TABLES"] = "false"
    os.environ["LLM_API_KEY"] = ""

    ling_server = Path(r"G:/03_AI_Info/vb_app/灵枢/server")
    if str(ling_server) not in sys.path:
        sys.path.insert(0, str(ling_server))

    try:
        from app.db import SessionLocal
        from app.models import AgentTask, AgentTaskStep
    except Exception as exc:  # noqa: BLE001
        print(f"[!] 导入灵枢模型失败：{exc}")
        print("    确认灵枢 server 目录存在且依赖已安装（用灵枢的 .venv）")
        return 2

    try:
        db = SessionLocal()
    except Exception as exc:  # noqa: BLE001
        print(f"[!] 数据库连接失败：{exc}")
        print("    检查：容器是否启动、端口是否正确、凭据是否匹配")
        return 2

    try:
        tasks = db.query(AgentTask).order_by(AgentTask.id.desc()).limit(
            args.limit).all()
        if not tasks:
            print("[!] 库里没有任务记录")
            return 1

        collected: list[dict] = []
        for task in tasks:
            rows = db.query(AgentTaskStep).filter(
                AgentTaskStep.task_id == task.id).all()
            if not rows:
                continue
            collected.append({
                "task_id": task.id,
                "scenario": task.scenario or "",
                # 从数据库的 inject 字段还原注入类型——这是「已知真值」的来源，
                # 丢了就没法校验归因规则是否判对。
                "tag": _derive_tag(task.inject or {}, task.status or ""),
                "status": task.status or "",
                "inject": dict(task.inject or {}),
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

        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(collected, ensure_ascii=False, indent=2, default=str),
                       encoding="utf-8")

        total_steps = sum(len(t["steps"]) for t in collected)
        print()
        print(f"采集任务数：{len(collected)}　步骤数：{total_steps}")

        by_status: dict[str, int] = {}
        for t in collected:
            by_status[t["status"]] = by_status.get(t["status"], 0) + 1
        print(f"任务状态分布：{by_status}")

        err_classes: dict[str, int] = {}
        for t in collected:
            for s in t["steps"]:
                if s["error_class"]:
                    err_classes[s["error_class"]] = err_classes.get(s["error_class"], 0) + 1
        if err_classes:
            print(f"错误类别分布：{err_classes}")

        print(f"输出：{out}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

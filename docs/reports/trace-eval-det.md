# 轨迹评测报告

- 轨迹总数：**18**
- 通过：**9**　失败：**9**
- 通过率：**50.00%**
- 步数 P50/P95：**3 / 5**
- token P50/P95：**560 / 1214**

## 断言

共 216 条，通过 205，失败 11（error 1 / warn 10）

- `grounding` — 1 个步骤给出结论但无观察出处
- `grounding` — 1 个步骤给出结论但无观察出处
- `grounding` — 2 个步骤给出结论但无观察出处
- `grounding` — 1 个步骤给出结论但无观察出处
- `grounding` — 1 个步骤给出结论但无观察出处
- `grounding` — 1 个步骤给出结论但无观察出处
- `grounding` — 1 个步骤给出结论但无观察出处
- `grounding` — 1 个步骤给出结论但无观察出处
- `grounding` — 2 个步骤给出结论但无观察出处
- `schema_compliance` — 1 个步骤输出违反 schema
- `grounding` — 2 个步骤给出结论但无观察出处

## 归因分布

| 失败类别 | 次数 | 修复归属 |
|---|---:|---|
| `E2_dependency_unavailable` | 6 | — |
| `T4_recovery_failed` | 6 | — |
| `T2_tool_argument` | 3 | — |

### 按修复归属

- `infra`：6
- `retry_policy`：6
- `tool_schema`：3

## 失败轨迹

### `tr-a804e2789baa4e4c`

- 首要归因：`T4_recovery_failed`（置信度 0.7）
- 修复归属：`retry_policy`
- 失败断言：无
  - 证据：重试 2 次仍未成功
  - 证据：最后错误 timeout
  - 证据：需检查是否同参数无限重试、报错后是否仍用同格式

### `tr-6d45da9c246449bb`

- 首要归因：`T4_recovery_failed`（置信度 0.7）
- 修复归属：`retry_policy`
- 失败断言：无
  - 证据：重试 2 次仍未成功
  - 证据：最后错误 crash
  - 证据：需检查是否同参数无限重试、报错后是否仍用同格式

### `tr-3513d2747b77457f`

- 首要归因：`T2_tool_argument`（置信度 0.85）
- 修复归属：`tool_schema`
- 失败断言：无
  - 证据：工具契约违规：schema_violation
  - 证据：入参键 []

### `tr-3562fd6bc297476f`

- 首要归因：`T4_recovery_failed`（置信度 0.7）
- 修复归属：`retry_policy`
- 失败断言：grounding
  - 证据：重试 2 次仍未成功
  - 证据：最后错误 timeout
  - 证据：需检查是否同参数无限重试、报错后是否仍用同格式

### `tr-11a0fb22dfc74760`

- 首要归因：`T4_recovery_failed`（置信度 0.7）
- 修复归属：`retry_policy`
- 失败断言：grounding
  - 证据：重试 2 次仍未成功
  - 证据：最后错误 crash
  - 证据：需检查是否同参数无限重试、报错后是否仍用同格式

### `tr-0ac963d0b43a4df9`

- 首要归因：`T2_tool_argument`（置信度 0.85）
- 修复归属：`tool_schema`
- 失败断言：grounding
  - 证据：工具契约违规：schema_violation
  - 证据：入参键 []

### `tr-fa4c909a7aea434b`

- 首要归因：`E2_dependency_unavailable`（置信度 0.9）
- 修复归属：`infra`
- 失败断言：无
  - 证据：工具返回异常：timeout

### `tr-4213d69434104eb7`

- 首要归因：`E2_dependency_unavailable`（置信度 0.9）
- 修复归属：`infra`
- 失败断言：无
  - 证据：工具返回异常：crash

### `tr-67d5d4e122f2463a`

- 首要归因：`T2_tool_argument`（置信度 0.85）
- 修复归属：`tool_schema`
- 失败断言：schema_compliance
  - 证据：工具契约违规：schema_violation
  - 证据：入参键 []

---
> 轨迹层指标不等于端到端业务指标；评测集来源与真实覆盖度需如实标注
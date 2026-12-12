# 轨迹评测报告

- 轨迹总数：**7**
- 通过：**1**　失败：**6**
- 通过率：**14.29%**
- 步数 P50/P95：**1 / 3**
- token P50/P95：**120 / 360**

## 断言

共 84 条，通过 78，失败 6（error 6 / warn 0）

- `schema_compliance` — 1 个步骤输出违反 schema
- `tool_whitelist` — 调用了未注册工具：['drop_table']
- `required_tool_presence` — 缺少期望工具：['analyze_performance']
- `no_repeat_same_call` — draft_campaign 连续重复调用（第 sp-000 → sp-001）；draft_campaign 连续重复调用（第 sp-001 → sp-002）
- `no_retry_storm` — 总重试 6 次，超过步数上限 3
- `environment_achieved` — 所有步骤成功但外部状态未改变，目标未达成

## 归因分布

| 失败类别 | 次数 | 修复归属 |
|---|---:|---|
| `E2_dependency_unavailable` | 3 | — |
| `T4_recovery_failed` | 3 | — |
| `T2_tool_argument` | 1 | — |
| `E1_permission_denied` | 1 | — |
| `T1_tool_selection` | 1 | — |
| `I2_grounding_failure` | 1 | — |
| `NEEDS_REVIEW` | 1 | — |

### 按修复归属

- `infra`：3
- `retry_policy`：3
- `tool_schema`：1
- `permission`：1
- `tool_description`：1
- `constraint`：1
- `needs_review`：1

## 失败轨迹

### `tr-982bc5273a2749ac`

- 首要归因：`T2_tool_argument`（置信度 0.85）
- 修复归属：`tool_schema`
- 失败断言：schema_compliance
  - 证据：工具契约违规：schema_violation
  - 证据：入参键 ['date']

### `tr-c51fdfac6ba54411`

- 首要归因：`E1_permission_denied`（置信度 0.9）
- 修复归属：`permission`
- 失败断言：无
  - 证据：工具返回异常：permission_denied

### `tr-972dd42d8e814e0f`

- 首要归因：`T1_tool_selection`（置信度 0.9）
- 修复归属：`tool_description`
- 失败断言：tool_whitelist, required_tool_presence
  - 证据：调用了未注册工具 drop_table
  - 证据：注册工具集合大小 2

### `tr-1a4f898ef00a49b0`

- 首要归因：`E2_dependency_unavailable`（置信度 0.9）
- 修复归属：`infra`
- 失败断言：no_repeat_same_call, no_retry_storm
  - 证据：工具返回异常：timeout

### `tr-a47dc3c185a045af`

- 首要归因：`I2_grounding_failure`（置信度 0.65）
- 修复归属：`constraint`
- 失败断言：environment_achieved
  - 证据：所有步骤均成功但环境状态未达成
  - 证据：最后一步工具 channel_attribution

### `tr-b226084f153c486b`

- 首要归因：`NEEDS_REVIEW`（置信度 0.3）
- 修复归属：`needs_review`
- 失败断言：无
  - 证据：任务输入缺少目标/权限/输出格式约束

---
> 轨迹层指标不等于端到端业务指标；评测集来源与真实覆盖度需如实标注
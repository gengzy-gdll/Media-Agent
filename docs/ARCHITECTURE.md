# 平台与 Agent 架构

## 组件

```text
浏览器
  -> 前端：阅读、判断、对话、反馈、授权
  -> 后端 API：议题、会话、统计、周报和权限
       -> Agent 编排器：状态机、提示词、轮数控制
       -> 资料层：人工审核的议题与来源
       -> 数据库：最少必要的用户授权和会话数据
       -> 模型 API：生成受约束的澄清与挑战
```

## Agent 状态机

```text
READING
  -> INITIAL_JUDGMENT
  -> REASON_CLARIFICATION
  -> COUNTER_ARGUMENT
  -> CONDITION_CHANGE
  -> REJUDGMENT
  -> FEEDBACK
  -> RELATED_READING
```

每次请求都携带 `topic_id`、当前状态、轮数和已审核资料上下文。Agent 不直接决定状态，也不直接发布新议题；状态转换由后端规则执行。

## 推荐接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/topics` | 获取已上线议题 |
| GET | `/api/topics/{id}` | 获取议题、事实和来源 |
| POST | `/api/sessions` | 创建一次体验会话 |
| POST | `/api/sessions/{id}/messages` | 提交理由并获取下一轮挑战 |
| POST | `/api/sessions/{id}/finish` | 结束并生成反馈 |
| DELETE | `/api/sessions/{id}` | 删除用户记录 |
| GET | `/api/statistics/{topic_id}` | 获取满足样本门槛的匿名统计 |

## 最小数据实体

- `topics`：标题、情境、事实、观点、假设、状态、审核人和版本。
- `sources`：标题、链接、来源类型、核查时间和适用议题。
- `sessions`：议题、初始判断、最终判断、轮数、授权状态和时间。
- `messages`：会话消息；只有获得相应授权后保存。
- `consents`：历史、周报和匿名统计的分项授权。

## 失败降级

- 模型超时：提示用户稍后重试，不重复写入会话状态。
- 来源不可核验：停止确定性结论，展示“待核实”。
- 输出违反格式或越界：拦截并返回固定的安全提示。
- 议题被下线：终止新会话，并保留已授权用户的删除入口。

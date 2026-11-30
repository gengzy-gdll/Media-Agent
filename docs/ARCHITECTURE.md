# 平台与 Agent 架构（v2）

> 后端接口或状态变化时必须同步更新本文件（见 CONTRIBUTING.md）。
> v2 变更：账户体系（注册/登录/管理员）、两立场制 + 笃定度追问、数据统计栏目、
> 站内通知、数据权限默认开放。

## 组件

```text
浏览器（frontend/，免构建 SPA，藤蔓画廊艺术风：浅绿纸感 + 藤蔓装饰）
  -> 前端：登录注册 / 议题广场 / 议题阅读 / 判断会话 / 群体反馈 /
          辩论擂台（人机 + 人人匹配）/ 辩论房间 / 数据统计 / 我的（资料·设置·通知） / 议题管理(管理员)
  -> 后端 API（FastAPI）：认证、议题、会话、辩论、统计、我的、管理
       -> 认证（auth）：PBKDF2 口令散列、令牌签发与过期清理
       -> Agent 模块（app/debate）：议题讨论状态机、提示词、轮数控制、人机辩论回复
       -> 匹配器（matching）：人 vs 人 大厅 / 人 vs Agent 即时开局 / 消息保留裁决 / 通知触发
       -> 守卫（guardrails）：输入净化、输出拦截、注入隔离
       -> 聚合（aggregates）：群体统计门槛、分组、画像、周报、历史与清理
       -> 通知（notify）：匹配/轮次/上新提醒（按用户偏好投递）
       -> 资料层：人工审核的议题与来源（content/topics/）
       -> 数据库（SQLite + SQLAlchemy）：账户、授权、会话、辩论、通知与审核日志
       -> 模型 API：OpenAI 兼容 /chat/completions；未配置或失败时降级为议题预设脚本
```

## 认证与角色

- 注册/登录签发 30 天令牌（随机 64 hex），前端经 `X-Auth-Token` 头携带；登出即吊销。
- 口令使用标准库 PBKDF2-HMAC-SHA256（20 万次迭代 + 每用户随机盐）散列，不存明文。
- **首位注册用户自动成为管理员**（课程演示场景）；管理员才可访问 `/api/admin/*` 与前端"议题管理"。
- 浏览议题与群体统计公开；参与（判断/辩论/评论/周报/历史/画像）必须登录。

## 判断会话状态机（后端强制推进，Agent 不决定状态）

```text
initial_judgment（第一判断：支持/反对 + 理由）
  -> reason_clarification（理由不明确时，1 问 1 答）
  -> counter_argument（反方挑战，1–5 轮，用户可调、只能下调）
  -> condition_change（可选，计入挑战额度）
  -> rejudgment（重新判断）
  -> feedback（反馈）-> done
```

- 立场选项由后端校验：**仅 support / oppose 两项**。
- 重新判断：立场改变 → 直接记录；立场不变 → 必须携带 `certainty_shift`
  （more_certain / no_change / understand_other），缺答 422。
- 任何阶段用户都可以：退出讨论（跳到重新判断）、暂不判断、降低强度、删除会话。

- 澄清、反方挑战与条件变化的模型消息可包含 `turn`，其中 `reply` 是对用户理由的回应，`position` 是反方论点和依据（澄清时可为空），`challenge` 是质问或理由确认。开场澄清和旧结构化回合使用 `options`。挑战和条件变化随发言一次生成 `reply_branches`，包含三个从本轮用户立场出发的 `claim`，每项有五条 `reasons`。两层回合的 `options` 为空数组。两层选项校验失败时保留有效发言和手写入口。接口同时返回纯文本 `content`。理由明确时可直接进入挑战。用户明确改判后，后端检查所引原文与对立关系，保存本轮站位，返回 `turn.agent_stance` 及 `agent_stance_label`。假设与局部让步不改变原议题立场。两层回应由用户确认后通过现有发言接口提交最终 `text`。旧消息、复盘及降级脚本通过 `content` 返回。

## 辩论匹配

- **人 vs Agent**：`POST /api/debates {mode:"agent"}` 即时开局；Agent 站到对立立场，
  用户发言后 Agent 同请求内回应；轮数上限与强度由服务端校验。
- **人 vs 人**：`POST /api/debates {mode:"human"}` 进入大厅排队；匹配优先对立立场，
  其次任意立场（不与自己匹配）；`GET /api/debates/lobby/{id}` 轮询；等待 20 秒后建议切换
  人机对战（`POST .../to-agent`），30 分钟自动过期清理。
- 房间内轮流发言（服务端校验当前轮到谁）、每人轮数上限；结束后双方可记录"辩论后立场"
  （同样适用笃定度追问）并自愿分享一句话到观点墙。
- **消息保留**：辩论结束后，仅当所有人类参与方都授权"历史"才保留消息，否则立即删除。
- **通知**：匹配成功 / 轮到你发言 / 辩论被结束 / 新议题上线，按用户偏好投递（站内信 + 铃铛角标）。

## 数据统计栏目（新）

| 内容 | 口径 |
| --- | --- |
| 群体分布（总体/分年龄段） | 只计开启"统计"权限的已完成会话；样本 < 10 只显示计数不显示百分比；分组仅统计填写年龄段者 |
| 改判与笃定度 | 改变立场人数/比例；立场未变者的三项程度变化计数 |
| 个人画像 | 由本人保留记录生成：改判率、少数派次数、笃定度、活跃天数 → 倾向称号（如"愿意修正的思考者"），仅本人可见 |
| 周报 | 近 7 天参与/改判/辩论/少数派/程度变化（需"周报"权限） |
| 判断历史 | 全部会话：初始→最终立场、改判徽章、笃定度、轮数；未完成可删除 |
| 辩论历史 | 全部辩论：对手、立场变化、结束方式、逐条回看（受消息保留规则约束） |
| 我的观点 | 观点墙发言与点赞（含被隐藏状态） |

## 接口一览

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST | `/api/auth/register` | 注册（首位用户自动管理员；数据权限默认开放） |
| POST | `/api/auth/login` / `logout` | 登录 / 吊销令牌 |
| GET | `/api/auth/me` | 当前用户与未读数 |
| GET | `/api/health` | 健康检查（含是否配置模型） |
| GET | `/api/topics?domain=` | 已上线议题（公开；登录后带参与标记） |
| GET | `/api/topics/{id}` | 议题详情：情境/事实/观点/假设/利益相关者/来源 |
| GET/POST | `/api/topics/{id}/opinions` | 观点墙（浏览公开；分享需登录） |
| POST | `/api/topics/opinions/{id}/like` | 观点点赞 |
| POST | `/api/sessions` | 创建判断会话（需登录） |
| GET/PATCH/DELETE | `/api/sessions/{id}` | 查询 / 调强度与轮数（只能下调）/ 删除 |
| POST | `/api/sessions/{id}/judgment` | 提交初始判断（仅支持/反对） |
| POST | `/api/sessions/{id}/messages` | 回应 → 推进状态机 |
| POST | `/api/sessions/{id}/skip` | `end_discussion` / `no_judgment` |
| POST | `/api/sessions/{id}/rejudgment` | 重新判断（立场不变须带 certainty_shift） |
| POST | `/api/sessions/{id}/finish` | 结束并按权限清理，返回反馈与留存说明 |
| POST | `/api/debates` | 创建辩论（agent / human 模式） |
| GET | `/api/debates/{id}` | 辩论状态、消息、当前轮到谁 |
| POST | `/api/debates/{id}/messages` | 发言（服务端校验轮次与上限） |
| POST | `/api/debates/{id}/finish` | 结束辩论并按双方授权清理 |
| POST | `/api/debates/{id}/stance-after` | 辩论后立场（立场不变须带笃定度） |
| POST | `/api/debates/{id}/share` | 分享一句话到观点墙 |
| GET/DELETE | `/api/debates/lobby/{id}` | 轮询 / 取消排队 |
| POST | `/api/debates/lobby/{id}/to-agent` | 等待中切换人机对战 |
| GET/PATCH | `/api/me/profile` | 个人资料（昵称/年龄段/签名） |
| GET/PATCH | `/api/me/settings` | 数据权限（默认开放）+ 通知偏好；关闭即清理 |
| GET | `/api/me/notifications` | 站内通知（含未读数） |
| POST | `/api/me/notifications/read` | 标记已读（单条/全部） |
| DELETE | `/api/me/records` | 无条件删除本人全部记录 |
| GET | `/api/stats/topics/{id}?group_by=age_group` | 群体统计（分组需登录） |
| GET | `/api/stats/me` | 数据统计栏目"我的视角"（画像/周报/全量历史） |
| GET | `/api/statistics/{topic_id}` | 兼容旧路径：总体分布 |
| GET/POST | `/api/admin/topics` | 议题列表（含草稿）/ 新建草稿（仅管理员） |
| POST | `/api/admin/topics/{id}/publish` | 人工审核后发布（记录审核人；推送上新通知） |
| POST | `/api/admin/topics/{id}/offline` | 下线（记录原因） |
| POST | `/api/admin/opinions/{id}/hide` | 隐藏观点 |
| GET | `/api/admin/review-logs` / `users` | 审核日志 / 用户列表 |

用户身份：请求头 `X-Auth-Token`（登录签发）。管理：账户角色 `is_admin`（不再是固定令牌）。

## 数据实体

- `users` / `auth_tokens`：账户（用户名、口令散列、盐、昵称、年龄段、管理员位、通知偏好）与令牌。
- `consents`：历史 / 周报 / 统计三项权限（**默认开放**），关闭即触发对应清理。
- `topics` / `sources`：议题（含两项立场选项、对立映射、挑战脚本、状态、审核人、版本）与来源。
- `sessions` / `messages`：判断会话与消息（含 initial/final 立场、changed、certainty_shift）；
  结束后按权限清理。
- `debates` / `debate_participants` / `debate_messages`：辩论房间、双方（含 Agent）、消息与轮次；
  结束后按双方历史权限裁决保留。
- `lobby`：人 vs 人 匹配队列（超时 30 分钟自动取消）。
- `opinions`：观点墙（昵称展示，管理员可隐藏）。
- `notifications`：站内通知（match / turn / topic / debate_end）。
- `review_logs`：发布/下线/隐藏/创建与管理员初始化的审核留痕。

## 失败降级

- 未配置模型密钥：Agent 全部使用议题预设脚本（界面明确标注"降级模式"）。
- 模型超时/网络错误：重试一次后回退脚本，不重复写状态。
- 输出违反守卫（绝对化、元提示泄露、索要个人信息、外链）：拦截并替换为固定安全提示。
- 来源不可核验：议题内显示"待核实"徽章；系统提示词禁止把待核实信息当事实使用。
- 议题被下线：不接受新会话与辩论；已登录用户保留删除自己记录的入口。
- 排队无对手：超过建议等待时间（20 秒）后可一键切换人机对战；30 分钟僵尸队列自动清理。

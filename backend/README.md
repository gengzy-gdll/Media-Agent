# Backend

后端 API、Agent 编排器、数据模型和权限逻辑（FastAPI + SQLAlchemy + SQLite）。

## 本地启动

```bash
# Python 3.11+（机器上可用 /usr/local/bin/python3，即 3.12）
python3 -m pip install -r requirements.txt

# 从仓库根复制 .env.example 到本目录为 .env，按需填写 MODEL_API_KEY
# 未配置密钥时自动进入降级模式（使用议题预设脚本），演示不受影响

python3 -m uvicorn app.main:app --port 8000
# ↑ 启动成功后，浏览器打开 http://localhost:8000
```

> 注意：命令行内不要把 `#` 注释和命令粘在同一行执行（zsh 会把注释当成参数）。

- 启动时自动建表并从 `content/topics/` 导入议题（幂等）。
- 重置数据库：`python3 -m app.seed --reset`
- 接口文档（自动生成）：<http://localhost:8000/docs>

## 模块说明

| 模块 | 职责 |
| --- | --- |
| `app/main.py` | 应用入口、路由注册、前端静态托管 |
| `app/config.py` | 环境变量与 .env 读取、伦理约束常量 |
| `app/models.py` | ORM：用户/令牌/授权/议题/来源/会话/消息/辩论/队列/观点/通知/审核日志 |
| `app/debate/orchestrator.py` | 判断会话状态机（后端推进，Agent 不决定状态） |
| `app/matching.py` | 辩论匹配：人 vs 人 大厅、人 vs Agent、轮次校验 |
| `app/guardrails.py` | 输入净化、输出拦截、注入隔离包装 |
| `app/llm.py` | OpenAI 兼容调用，超时/重试/降级 |
| `app/prompts.py` | 各阶段系统提示词（角色透明、不评价对错） |
| `app/aggregates.py` | 统计（样本门槛）、周报、历史清理 |
| `app/routers/` | topics / sessions / debates / me / statistics / admin |

## 开发约定

后端改动必须同步更新 `docs/ARCHITECTURE.md`（如接口或状态发生变化）和测试。
前端只依赖文档中约定的 API，不直接依赖内部实现。

测试：在仓库根目录运行 `python3 -m pytest`（测试环境强制降级模式，不访问外部模型）。

## 反方回应日志

在本地 `backend/.env` 设置 `LLM_CHALLENGE_REPLY_LOG_DIR=logs` 并重新加载后端。路径相对于仓库根目录，也支持绝对路径。

收到反方模型回应时，解析前写入一份 `challenge-reply-*.json`。其中包含完整正文、阶段、模型和 `finish_reason`，可用来核对选项是否缺失或输出是否截断。日志可能含模型复述的内容，排查后清理日志并关闭配置。

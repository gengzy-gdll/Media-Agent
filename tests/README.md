# Tests

测试分为三类：

- `unit`：状态机、轮数限制、权限和统计门槛。
- `integration`：前端—后端—模型调用的完整流程，含 `test_challenge_harness.py`（单变量对照、非二元异议、正反立场对称性与边界校验）。
- `tools/eval_challenge_harness.py`：面向真实模型的可复现评测脚本（默认离线降级检查，加 `--live` 调用配置的模型并输出 JSON 报告）。
- `user-study`：任务说明、问卷、访谈记录模板和匿名结果。

真实用户数据不得提交到仓库。

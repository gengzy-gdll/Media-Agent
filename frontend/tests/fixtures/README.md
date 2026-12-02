# stats-v1 响应回放

后端于 2026-12-02 随本地提交 `bbb23cf` 交付的 course-ai 演示响应，原样复制附件。演示年龄组人数为 14 / 13 / 7；小样本响应本身不包含精确人数。

| 文件 | SHA256 |
| --- | --- |
| stats-v1-sample.json | df96f56c179a72f61a1579fb38d91d108bd049841fcba49046b99661fed0ee1d |
| stats-v1-finish-distribution.json | 1bd203bf6a21288b87287fe4faad6e03ae36d837ae77aa92928c0049a2ebf48b |

统计附件含 `overall`、年龄 `groups[]` 和 `options`。完成附件含 `topic_id/min_sample/overall`，测试将其置于 `feedback.distribution`；没有额外补充 options。测试路由使用 demo，响应中的 course-ai 与格子标签保持原样。

回放结果：总览百分比 50/50/0、改变 33/67；年龄组最终比例 50/50/0 与 46/54/0；31-45 组只显示小样本提示；完成反馈 49/51/0、改变 32/68。页面脚本保持 `925ab69` 不变，22 项 JSDOM 测试和 JavaScript 语法检查通过。未运行真实浏览器或在线后端端到端联调。

本次另外发现并交后端处理的事项：

- `bbb23cf` 的 `_distribution_rows` 仅检查组级 suppressed，漏掉部分格子隐藏。只读执行该提交的聚合函数，以初始/最终人数 ban=12、allow=1、undecided=7，ban 与 undecided 各转移 5 人构造 20 条记录：allow/undecided 隐藏，但仍返回 switched=10、no_judgment=0、minority_count=1 和非空 certainty。服务端须检查任一 cell 的 suppressed。
- 小样本附件中 hint 仍称“仅显示计数”，前端忽略该 hint，显示“不展示统计”。
- claims-only 议题响应与现有阅读页 facts/opinions/hypotheses、source_ids、source.verified 不兼容；管理员也仍读写旧三字段。已请求后端提供其提出的只读兼容并明确管理员写入边界。claim 核验状态不能直接当作来源核验状态。

这些附件没有覆盖部分格子隐藏的服务端行为，渲染回放通过不表示上述后端隐私问题已经修复。

## cb9375e 修复复核

2026-12-02：只读抽出该提交的 `_cell_ids`、`_build_group`、`_distribution_rows` 函数执行同一 20 人案例（选项为 support / oppose / undecided）。结果保存为 `stats-v1-partial-cb9375e.json`，这是函数执行结果，非 HTTP 附件：final.suppressed=false，oppose/undecided 两格隐藏，switched/no_judgment/minority_count=null，certainty={}。JSDOM 回放仅显示 60/60/50/50 四条可见比例，不显示精确汇总。

同时只读执行该提交的 legacy_projections / legacy_claims_from_fields：相同文本保留原 id 和 verified，改动文本退回 pending；序列化和管理员路由代码已核对旧三字段映射。未执行管理员 HTTP 写入端到端测试。

前端新增事实级核验标记：覆盖五种状态和缺失状态，同一来源被不同核验状态的事实引用时各自展示，来源不带核验徽章。新增测试修改前失败，修改后通过；合计 24 项前端测试、语法检查通过。真实浏览器视觉检查仍未完成。

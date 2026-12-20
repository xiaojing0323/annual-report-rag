# Rerank 对照实验（T13）

## 结论更新（2026-12-18，新配置 v2 主口径）

**新检索配置下重做对照，结论强化为"明确有害，维持默认关闭"。** 旧实验（2026-12-16，v1 冻结集、无 query_rewrite、无焦点词、召回 top30）显示 MRR 小幅反降；本轮在 v2 主口径（生产过滤 + 焦点词 + 召回 top100 + 表格加权 3.0）重跑，recall 与 MRR 均大幅下降，延迟新增 4s+。

数据：`data/evaluation/runs/ablation_rerank_newconfig.json`（`status=completed`，v2 200 题，含前 20 题精排前后 top5 的 chunk_id/page/分数）。脚本：`scripts/run_rerank_ablation_v2.py`。

| 指标 | 关（RRF 基线） | 开（Cross-Encoder） | 变化 |
| --- | --- | --- | --- |
| recall@5（严格） | 0.5225 | 0.4000 | **-0.1225** |
| recall@5（宽松） | 0.6800 | 0.5600 | -0.1200 |
| MRR（严格） | 0.5215 | 0.2587 | **-0.2628** |
| MRR（宽松） | 0.6445 | 0.3140 | -0.3305 |
| context precision（严格） | 0.1545 | 0.1580 | +0.0035 |
| 精排延迟（avg / p95） | — | 4116ms / 4361ms | 新增开销 |

校验：`rerank_off` 严格 recall@5=0.5225 与主口径 `report_eval_v2_rewrite_diagnosed_focusw2.json` 完全一致，证明对照脚本走的是生产检索路径。精排把相关块往后排的典型例证：G001 的 P111 从第 1 位掉到第 5 位，G003 的 P111 被挤出 top5。

**为何新配置下更差**：召回 top100 + 表格加权后，RRF 已能把资产负债表子块（密集数字+科目名）排进 top5；Cross-Encoder（`bge-reranker-base`）更偏好语义连贯的正文段落，反而把表格块压下、把正文节块抬上来。加上 +4s 延迟，收益为负。维持默认关闭，不再作为候选优化方向。

## 历史结论（2026-12-16 补跑，旧配置）

**Rerank 开/关对照已完成，真实数字显示收益有限且 MRR 反降——按默认关闭交付。**

HuggingFace 环境修复后，`bge-reranker-base` 下载成功并本地 CPU 加载（加载 3.4s，单次精排约 0.5s）。在冻结 golden set（150 条，top_k=10 → top_n=5）上跑开/关对照：

| 指标 | 关（RRF 基线） | 开（Cross-Encoder） | 变化 |
| --- | --- | --- | --- |
| recall@5 | 0.3867 | 0.4000 | +0.0133 |
| MRR | 0.2948 | 0.2869 | **-0.0079（下降）** |
| context precision | 0.1756 | 0.1827 | +0.0071 |
| 精排延迟（avg / p95） | — | 1238.51ms / 1371.37ms | 新增开销 |

数据：`data/evaluation/runs/ablation_rerank.json`（`status=completed`，含前 20 题精排前后 top5 的 chunk_id 与分数变化）。

## 是否值得开

**不值得，维持默认关闭。** 理由：

1. **MRR 反降**：精排把部分相关块往后排（如 G001 中 C3 从第 5 位被挤出 top5），首个相关证据的平均排名变差。
2. **收益微小**：recall@5 +0.013、context precision +0.007，远不足以抵消延迟成本。
3. **延迟代价高**：每条查询增加约 1.2s（p95 1.37s），相对 RRF 基线检索（几十 ms）是一个数量级的开销。
4. **根因不在精排**：T12 已定位检索层瓶颈是索引只覆盖资产负债表父块 7 点，P11/P177/P193 证据页无向量——精排无法召回不存在的块。应先扩索引覆盖，再评估精排。

这是"实验否定了直觉假设"的有效结论：方案 §3.2 把 Rerank 列为 W6 对照变量而非默认能力，正是为了避免无收益的复杂度。

## 已交付内容

- `backend/app/retrieval/rerank.py`：`cross_encoder_rerank()`，含开关语义、before/after 名次、耗时/异常判定；默认关闭。
- 单测 `tests/test_rerank.py`：6 个测试（精排顺序、名次、空候选、不可用抛错、默认关闭、对照文件检查）。
- 对照脚本 `scripts/run_rerank_ablation.py`：模型可用跑完整对照；不可用自动写 BLOCKERS 并用 RRF 基线交付。
- 补跑脚本 `scripts/_download_reranker.py`。

## 早期跳过记录（已解除）

首次执行时模型不可用（demo 缓存权重残缺、HF 下载 `ConnectTimeout [WinError 10060]`），曾按预案记入 `BLOCKERS.md` 并跳过。用户修复 HuggingFace 环境后已补跑成功，BLOCKERS 标记为解除。

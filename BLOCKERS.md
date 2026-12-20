# BLOCKERS

## 已解除

- **T13 Rerank 对照**（2026-12-16）：`BAAI/bge-reranker-base` 最初因 HuggingFace 连接超时（`ConnectTimeout [WinError 10060]`）无法下载，曾按预案跳过并用 RRF 基线交付。用户修复 HuggingFace 环境后已补跑成功：模型下载并完成 150 条开/关对照，结果见 `data/evaluation/runs/ablation_rerank.json`（`status=completed`）与 `docs/实验-rerank对照.md`。结论：Rerank 收益有限且 MRR 反降，维持默认关闭。

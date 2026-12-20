# A股年报 RAG 知识库问答系统

面向宁德时代（300750）与比亚迪（002594）年报/公告的检索增强问答系统：答案带页码与单位，引用可回溯到 PDF，依据不足时明确拒答。

## Demo

- 本地全栈：前端 http://localhost ，API 文档 http://localhost:8000/docs
- 公网 Demo 未部署，原因与本地复现方式见 [DEPLOYMENT.md](DEPLOYMENT.md)

## 一句话示例（两家公司实测）

| 问题 | 结果（SQL 取数） | 证据 |
| --- | --- | --- |
| 宁德时代 2025 年营收增长的主要原因是什么？对比 2022–2024 年 | 2025 营业收入 `423,701,834 千元`（4237.02 亿元），同比 **17.04%**；2022–2025：3285.94 / 4009.17 / 3620.13 / 4237.02 亿元 | `search_docs` 命中管理层讨论 P7；营收事实 P11/P116 |
| 比亚迪 2025 年营收增长的主要原因是什么？对比 2022–2024 年 | 2025 营业收入 `803,964,958,000 元`（8039.65 亿元），同比 **3.46%**；2022–2025：4240.61 / 6023.15 / 7771.02 / 8039.65 亿元 | `search_docs` 命中管理层讨论 P6；营收事实 P11 |

两题均走四步工具轨迹：`search_docs`（管理层讨论）→ `query_sql`（`financial_facts` 跨年取数）→ `save_chart`（人工审批）→ 带引用答案。可复现命令：在上级目录 `../agent-starter` 下运行 `python scripts/verify_w8_dual_company.py`，产物见 `../agent-starter/docs/w8_dual_company_trajectory.json`，截图见 [docs/screenshots/trajectory.png](docs/screenshots/trajectory.png)。金额/同比由 SQL 计算并归一单位（万元/千元/元），模型只组织语言。

## 一键启动

一条命令起全栈（需 Docker Desktop）：

```powershell
./scripts/deploy.ps1
```

或手动 `docker compose up --build -d`。脚本会等待 `/health` 返回 200；前端 http://localhost ，后端 http://localhost:8000 ，Qdrant http://localhost:6335 。

> 宿主机 6333/6334 若被其他项目占用，本项目用 6335/6336；容器内仍为 6333/6334。

## 架构图

| 层 | 选型 |
| --- | --- |
| 后端 | FastAPI · Python 3.11+ · Uvicorn |
| 前端 | React 18 · Vite · TypeScript |
| 向量库 | Qdrant（Docker 部署，集合 `report_chunks_bge_m3`） |
| Embedding | BGE-M3（本地 CPU，1024 维） |
| 关系库 | SQLite（财务事实、问答与反馈） |
| LLM | OpenAI 兼容接口（由 `.env` 配置） |

```mermaid
flowchart LR
    UI[React 前端] --> API[FastAPI /api/ask]
    API --> RW[query_rewrite 结构化过滤]
    RW --> R[混合检索 BM25 + Dense]
    R --> Q[(Qdrant 年报/公告 chunks)]
    API --> F[(SQLite financial_facts)]
    API --> G[证据打包 + 可溯源生成]
    G --> A[带页码与单位的答案]
```

## 核心能力

- **年报解析**：PyMuPDF 逐页取文本；按标题层级切节；跨页表格合成父子块（small-to-big）
- **混合检索**：BM25 + Dense（BGE-M3）+ RRF 融合；公司/年份/文档类型结构化过滤
- **可溯源生成**：答案句映射 `doc_id + 页码`，数值强制带单位，低置信度或无证据时拒答
- **事实抽取**：关键指标入 SQLite，同比由 SQL 确定性计算
- **分层评测**：冻结 golden set v1（150 题）+ 扩展集 v2（200 题，双公司/公告）+ v3 冻结主口径（200 题）上的检索/生成/业务/成本四层指标与三组对照实验
- **可观测性**：trace_id 串联全过程，p95 延迟与单次成本按真实 token 实测

## 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 数据库、Qdrant、年报语料与索引状态 |
| POST | `/api/search` | 混合检索，返回父子块、页码与分数 |
| POST | `/api/ask` | 问答，返回答案、引用证据、置信度与 trace_id |
| POST / GET | `/api/facts` | 结构化取数；带 `compare_year` 时返回 SQL 计算的同比 |
| POST | `/api/eval/run` | 在冻结评测集上运行分层评测 |
| POST | `/api/report/feedback` | 按 trace_id 关联反馈 |
| GET | `/api/report/trace/{trace_id}` | 查看请求链路 trace |
| GET | `/api/report/perf` | 延迟与成本统计 |

## 目录结构

```
annual-report-rag/
├── backend/app/        # FastAPI 后端（api / ingestion / indexing / retrieval / generation / evaluation）
├── backend/tests/      # 后端测试
├── frontend/src/       # React 问答页
├── data/               # 年报 PDF、切分产物、向量索引、评测集与运行报告
├── docs/               # 评测集说明、实验结论、性能基线与截图
├── scripts/            # 索引构建、评测、消融与性能采集脚本
└── docker-compose.yml
```

## 评测基线

真实 BGE-M3 + Qdrant 实测。三套评测集：**v1**（冻结，150 题，宁德 2025 年报）用于三组对照的历史可比；**v2**（200 题，双公司 + 公告）为历史覆盖口径；**v3**（200 题，v2 修订完成后的冻结快照）为当前系统级评测与主口径。

### v1（冻结集，150 题；事实型 40 / 跨页型 30 / 数值型 41 / 无答案型 24 / 注入型 15）

| 指标 | T12 历史值（仅 7 点索引） | 当前全文索引实测 |
| --- | --- | --- |
| recall@5 | 0.387 | 0.197 |
| MRR | 0.286 | 0.149 |
| faithfulness | 0.753 | 0.573 |
| 拒答准确率 | 1.0 | 1.0 |

> 说明：T18/T19 把索引从 7 点扩到 4361 点（6 年报父子块 + 全文节块 + 公告）。同科目在正文多页出现，页码精确匹配口径的 recall 随之下降；这是语料覆盖扩展的已知代价，非功能回归。历史值保留用于对照实验可比。

### v2 / v3（200 题；按公司/文档类型；v3 为冻结主口径）

**当前检索口径（2026-12-19 v3 冻结集实测，`run_id=report_eval_v3-20261219-231339`，`dataset_sha256=d7ea080a…`）**：

> 口径说明：检索层指标（recall / MRR / context precision）**只在 151 道正题上平均**；49 道负题（无答案型/注入型）的 evidence 是占位页码，不计入检索指标，其判定由 `business.refusal_accuracy=1.0` 单独承担。此修复前（含负题）的 recall@5=0.5850，报告留档在 `report_eval_v3_rewrite_diagnosed_focusw2_negatives-included.json`。

**主口径＝与生产 `/api/ask` 一致**：评测走 `query_rewrite` 从题干解析 `company/fiscal_year` 做结构化过滤（真实用户路径），从「」中提取会计科目焦点词（如「应收票据」）并把口语别名（营收→营业收入、净利→净利润）映射为账面规范词，作 BM25 整词召回路；检索层 BM25/Dense 各召回 top 100（`dense_top_n=100`）、表格子块加权 3.0，再 RRF 融合。检索层按**严格 / 宽松**双口径并列上报：严格＝候选 `page_start` 精确命中标注证据页；宽松＝严格命中，或 `[page_start,page_end]` 区间覆盖证据页，或候选章节与证据章节一致，**仅作诊断性上界，不替换严格值**。口径见结果 JSON 的 `recall_policy`。

| 检索指标（151 正题） | 严格 | 宽松 | 差值 |
| --- | --- | --- | --- |
| recall@1 | 0.6060 | 0.8510 | +0.2450 |
| recall@5 | **0.7483** | 0.9305 | +0.1822 |
| MRR | 0.7557 | 0.9185 | +0.1628 |
| context precision | 0.3801 | 0.4702 | +0.0901 |

| 生成/业务指标（v3 检索 runner） | 值 |
| --- | --- |
| faithfulness | 0.900 |
| 拒答准确率 | 1.0 |

> v3 系统级门禁的 `faithfulness=1.0`；此处 0.900 是检索 runner（用标注答案作生成结果）的值，不是系统级生成质量。v2 对齐口径（`report_eval_v2_rewrite_diagnosed_focusw2.json`）为 recall@5 0.5875 / 0.7275、faithfulness 0.900，删除 38 处「（跨页核对）」模板提示后差异均在 ±0.01 内。更早的 0.528 / 0.855 来自 `report_eval_v2_rewrite_diagnosed_focusw2_recallk100_tb3.json`（旧 sha `64a4c7ad…`），属历史阶段值。

**v3 冻结集系统级门禁**（`run_id=system-v3-20261219-210310`，`dataset_sha256=d7ea080a…`）：

| 指标 | 值 |
| --- | --- |
| `answer_correctness` | **1.0** |
| `correctness_by_source`（fact/rag/refused） | 1.0 / 1.0 / 1.0 |
| `faithfulness` | 1.0 |
| 拒答准确率 | 1.0 |
| p95 延迟 | 2699 ms |
| badcase | 0 |

**四阶段提升复盘**（严格 recall@5）：

| 阶段 | recall@5 | 说明 |
| --- | --- | --- |
| 无过滤裸检索（旧值） | 0.280 | evaluate/serve skew，全库比对稀释证据页 |
| 对齐生产 query_rewrite | 0.343 | +0.063，加 company/fiscal_year 结构化过滤 |
| + 科目焦点词召回 | 0.435 | +0.092，BM25 整词路救回正文淹没的子块 |
| + 召回深度 100 + 表格加权 3.0 | 0.523 | +0.088，证据子块 BM25 排 42~59 名，top30 截断，扩到 100 后召回缺口归零 |
| + 口语别名→规范词（当时主口径） | 0.528 | +0.005，营收→营业收入、净利→净利润作规范词焦点，口语题召回更稳；MRR +0.012。此行为 2026-12-18 历史阶段值（旧 sha `64a4c7ad…`，含负题），当前 v3 主口径（跳过负题）见上表 **0.7483** |

> 根因链：① G001「货币资金」界面能召回、评测判 missed，是**评测未走生产过滤路径**；② 对齐后 47 题仍缺，是**句式模板词稀释科目词**，焦点词整词路救回 26 题；③ 剩余 21 题经逐条核查证据页与 section 全部在索引里（`page_and_section_ok` 21/21），真因是**召回深度不足**——资产负债表子块 BM25 排 42~59、Dense 100 名开外，被 `top_k=30` 截断，根本没进 RRF 融合，故表格加权/焦点词此前都无效。扩到 100 + 加权 3.0 后 `missed_recall` 从 47→21→**0**。补索引/改标注对这 21 题无效。

> **严格/宽松口径差的判读（v3，151 正题）**：严格 0.7483 → 宽松 0.9305，约 18% 的题目检索到了相关内容，只是页码/章节与标注的单一证据页对不上（同一科目在年报正文多页出现），属标注粒度/评测口径造成的低估，不是漏召回。

分组统计（`scripts/run_eval_v2.py` 自算，仍含负题，仅作诊断；recall@5 严格 → 宽松）：比亚迪 0.5926 → 0.7778，宁德时代 0.6777 → 0.8471，其他/公告 0.3654 → 0.4038。按文档类型：年报 0.5506 → 0.6938，公告 0.8636 → 0.9545。报告内 `by_type` 分组对负题组的检索指标显示为 `null`（不适用），与主口径一致。

**排序/召回诊断**（v3，200 题）：`hit_in_topk` 142 题、`rank_late` 9 题（相关块在扩大召回池内但被 top_k=5 截断，纯排序问题）、`missed_recall` **0** 题、`skipped_negative` 49 题（拒答题跳过）。**真召回缺口已清零**，剩余 9 题是 top5 截断的排序问题。

Rerank 对照结论：**新配置下重做后明确有害**——严格 recall@5 0.5225→0.4000、MRR 0.5215→0.2587、精排 p95 4361 ms，维持默认关闭。Cross-Encoder 偏好正文段落、把资产负债表子块挤出 top5。数据见 `data/evaluation/runs/ablation_rerank_newconfig.json`；旧配置结论见 [docs/实验-rerank对照.md](docs/实验-rerank对照.md)。

**上下文截断已落地**：生产 `/api/ask` 用自适应策略——子块含金额或焦点词时用子块正文、否则回退父块，prompt token 实测 -31%（3341→2295）、答案正确性不降反略升，详见 [docs/实验-父块截断对照.md](docs/实验-父块截断对照.md)。当前检索指标实测数据见 `data/evaluation/runs/report_eval_v3_rewrite_diagnosed_focusw2.json`（v3 冻结集，2026-12-19 补跑，`run_id=report_eval_v3-20261219-231339`，检索层跳过负题）；跳过负题前的同题库报告留档为 `report_eval_v3_rewrite_diagnosed_focusw2_negatives-included.json`（recall@5=0.5850）；v2 对齐口径见 `report_eval_v2_rewrite_diagnosed_focusw2.json`；更早阶段值见 `report_eval_v2.json`（无过滤）、`report_eval_v2_rewrite_diagnosed.json`（对齐生产无焦点词）与 `report_eval_v2_rewrite_diagnosed_focusw2_recallk100_tb3.json`（旧 sha）。`scripts/run_eval_v2.py` 默认走 v3 题库，`--dataset v2` 保留历史对照入口；系统级通过证据见 `system_eval_v3.json`。

## 已知限制

- 未做 OCR 与单元格级版面还原，依赖 PDF 文本层
- 索引已覆盖 20 份 PDF / 4561 chunks（6 份年报父子块 + 14 份公告与年报非表格章节），真召回缺口（`missed_recall`）已清零；剩余排序问题表现为相关块被 top5 截断
- 延迟为本地 CPU 实测值，生产部署需重新测量

## 关联文档

- [项目01_年报RAG_技术方案设计.md](项目01_年报RAG_技术方案设计.md) — 方案设计
- [PLAN.md](PLAN.md) — 任务执行清单与问题记录
- [docs/评测集说明.md](docs/评测集说明.md) — golden set 口径
- [docs/性能与成本基线.md](docs/性能与成本基线.md) — 实测数据
- [docs/检索优化复盘.md](docs/检索优化复盘.md) — 检索优化完整复盘（四阶段 + 三个否定结论）
- [docs/实验-rerank对照.md](docs/实验-rerank对照.md) — Rerank 对照实验结论
- [docs/实验-表格加权按题型对照.md](docs/实验-表格加权按题型对照.md) — table_boost 按题型对照结论
- [docs/实验-父块截断对照.md](docs/实验-父块截断对照.md) — 父块 vs 子块上下文的 token/正确性对照

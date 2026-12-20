# 项目 01 · A股年报 RAG 知识库问答系统 — 技术方案设计

| 项 | 内容 |
| --- | --- |
| 文档版本 | v0.2（骨架已就位） |
| 创建日期 | 2026-12-16 |
| 对应排期 | W5–W8（Agent 主线之后） |
| 项目定位 | 独立的检索子系统，最终作为 **Agent 的第四个工具 `search_docs`** |
| 选题 | 宁德时代(300750) + 比亚迪(002594) 年报与公告 |
| 项目仓库 | `F:\PXJ_project\plan\annual-report-rag\`（独立 git 仓库，已 git init） |
| 工程基础 | 独立 git 仓库；后端 FastAPI 与前端 React 骨架已就位 |
| 语料现状 | 20 份 PDF（6 份年报 + 14 份公告）已移入 `annual-report-rag\data\annual_reports\`；宁德 2025 年报已解剖 |

> **历史设计文档（v0.2，2026-12-16 开工版）**：本文只讲设计，§1.2 状态列与"待测"口径保留当时原貌；**当前交付状态与实测指标见 `README.md`、`docs/验收报告.md`、`data/evaluation/runs/system_eval_v3.json`**。执行拆解见 `PLAN.md`。所有效果指标均为真实实测，不允许用 mock 或估算数字写进简历（项目约定）。

---

## 1. 项目目标与边界

### 1.1 一句话目标

把两家新能源龙头的年报/公告做成可问答的知识库，**答案带页码、金额有单位、无依据就拒答**，并作为可评测的检索子系统挂进已有 Agent，形成"结构化取数 + 非结构化解释"的完整轨迹。

### 1.2 必须交付的证据

| 证据 | 来源 | 状态 |
| --- | --- | --- |
| 脏数据文档集与元数据 schema | 20 份 PDF + manifest.json | ✅ 已就绪 |
| 父子块切分与检索接口 | W5 | 待测 |
| 端到端 v0（答案带页码） | W6 | 待测 |
| 100~200 条 golden set + 3 组对照实验 | W7 | 待测 |
| 公网 Demo + 完整 README | W8 | 本地 Docker Demo + README 已交付；公网 Demo 未部署（见 `DEPLOYMENT.md`） |
| `recall@5` / `faithfulness` 等分层指标 | W7 | 待测 |

### 1.3 明确不做（防止范围漂移）

- 不做扫描件 OCR：宁德 2025 年报实测 **232/232 页有文字层、0 扫描页**（见 `annual-report-rag/data/annual_reports/anatomy/宁德时代_2025_年报_解剖.md`）。OCR 是后期加分项，不进 W5 关键路径。
- 不做微调、不做多 Agent、不做 SSE 流式输出。
- 不做"个人笔记问答"这类干净语料，只做年报与公告。
- 不把 mock 数字写进简历。

---

## 2. 现状盘点：已有什么、能复用什么

### 2.1 已就绪资产（均已移入 `annual-report-rag/data/`）

| 资产 | 路径（相对 `annual-report-rag/`） | 说明 |
| --- | --- | --- |
| 年报/公告语料 | `data/annual_reports/raw/` | 20 份 PDF / 37 MB，全部通过 PDF 魔数校验 |
| 语料溯源清单 | `data/annual_reports/raw/manifest.json` | 标题、披露日、原链接、公告 ID |
| 年报解剖报告 | `data/annual_reports/anatomy/宁德时代_2025_年报_解剖.md` | 232 页、0 扫描页、89 页「单位：千元」、跨页表格实例 |
| 逐页文本缓存 | `data/annual_reports/anatomy/pages_text.json` | 232 页解码文本，可直接标 golden set |
| 父子块样例 | `data/annual_reports/anatomy/sample_parent_child_chunks.json` | P111–P113 合并资产负债表：1 父块 + 6 子块 |
| 切分失败对照 | `data/annual_reports/anatomy/sample_chunking_comparison.md` | 固定 500 字切成"半个词/半个数字"的实证 |

### 2.2 工程骨架

`annual-report-rag/` 为独立 git 仓库，`.env` 由 `.env.example` 生成，key 留空待填。各模块按"改造点"逐层实现业务：

| 模块 | 复用方式 | 改造点 |
| --- | --- | --- |
| `backend/app/core/`（config/auth/trace/middleware） | 直接复用 | 加年报专属配置；鉴权沿用 `APP_API_KEY` |
| `backend/app/api/`（health/search/ask/eval/report_feedback） | 复用路由风格 | 实现年报问答、检索与可观测接口 |
| `backend/app/ingestion/`（parsers/chunking/quality） | 复用框架 | PDF 解析改按标题层级 + 表格父块 |
| `backend/app/indexing/qdrant_store.py` | 复用 | 新 collection、父子块 payload、新 payload 索引 |
| `backend/app/embedding/service.py` | 直接复用 | BGE-M3 1024 维不变 |
| `backend/app/generation/`（client/schema/validator） | 复用 | 引用校验改"页码 + 单位 + 科目" |
| `backend/app/evaluation/` + `data/evaluation/` | 复用 runner/metrics | 换 golden set 与指标口径 |
| `frontend/`（React + Vite） | 复用骨架 | 页面改为问答 + 引用面板 |
| `docker-compose.yml` | 复用 | 换容器名、collection、数据卷 |

**工程现状**：后端已收敛到年报路由（`health`、`search`、`ask`、`eval`、`report/*`），前端为年报问答页；数据层仅保留年报语料、事实表与反馈表。

---

## 3. 技术框架选型

### 3.1 选型原则（面试时按这个讲）

1. **能被中小厂落地**：单机可跑、Docker 一键起、成本可算、数据不出内网可解释。
2. **每一层都能换**：模型无关、向量库无关，换模型/换库不改业务代码。
3. **有独立评测口径**：检索和生成分开打分，能定位是哪一层退化。

### 3.2 分层选型表

| 层 | 选型 | 理由 | 排除项与原因 |
| --- | --- | --- | --- |
| 后端 | FastAPI + Python 3.11 + Uvicorn | Pydantic 天然做工具 Schema，鉴权与测试骨架可复用 | 不另起 Flask/Django，避免重写鉴权与测试 |
| 前端 | React 18 + Vite + TS | 轻量、构建快，适合问答 + 引用面板 | 不做 SSE（审批/引用跨请求，收益不抵风险） |
| 文档解析 | PyMuPDF + 标题层级 + 表格父块 | 已实测该 PDF 有完整文字层；父子块样例已跑通 | 不上 OCR；不先啃版面还原到单元格级（见 §9 止损） |
| Embedding | BGE-M3（本地 CPU，1024 维） | 中文 + 长文本表现稳 | 不用 OpenAI embedding（成本/数据边界） |
| 向量库 | Qdrant（Docker，`report_chunks_bge_m3`） | 已有部署与 payload 过滤经验；父子块可用.point id 关联 | 不用 Chroma 做正式库（仅本地调试可用） |
| 稀疏检索 | BM25（中文分词） | 年报有大量编号/科目/公司名，关键词兜底必需 | 不能只靠 Dense——"固定资产"这类词会被语义模糊掉 |
| 融合 | RRF | 无训练、无权重调参，适合冷启动 | 不用加权融合（缺少标注时不可信） |
| 重排 | Cross-Encoder Reranker（bge-reranker-base） | 跨页表格场景需要精排；作为 W6 对照实验变量 | W5 先不上，先跑通混合检索基线 |
| LLM | OpenAI 兼容接口（`.env` 配置，DeepSeek/GLM 可切） | 与 Agent 骨架同一套适配层，模型无关 | 不在业务代码里写死厂商 |
| 结构化事实 | SQLite（`financial_facts` 表） | 金额/比率/同比交给 SQL，复用 Agent 的 `query_sql` 工具 | 不让模型心算——确定性边界 |
| 可观测 | JSONL trace（W5）→ Langfuse（有余力） | 中小厂先够用；trace 是排错证据 | 不第一天就上 Langfuse 卡住主线 |
| 评测 | 自建 golden set + 分层指标 | 100~200 条人工标注，检索/生成分开 | 不盲信 LLM-judge，先和人工标注对齐 |
| 部署 | Docker Compose + 轻量云主机 | 一条命令起全栈，README 放 Demo 链接 | 不上 K8s |

---

## 4. 总体架构

### 4.1 数据流水线（离线）

```mermaid
flowchart LR
    RAW["年报/公告 PDF<br/>annual-report-rag/data/annual_reports/raw/"] --> MANIFEST["manifest.json<br/>来源/日期/公告ID"]
    MANIFEST --> PARSE["PyMuPDF 解析<br/>逐页文本 + 页码"]
    PARSE --> SECTION["按标题层级切分<br/>节 / 表 / 段"]
    SECTION --> TABLE["表格父块<br/>跨页合并 P111-P113"]
    TABLE --> CHILD["子块（检索单位）<br/>带 parent_id / 页码范围"]
    CHILD --> EMBED["BGE-M3 编码<br/>1024 维"]
    EMBED --> QDRANT[("Qdrant<br/>report_chunks_bge_m3")]
    CHILD --> FACTS["财务事实抽取<br/>金额+单位+页码"]
    FACTS --> SQLITE[("SQLite<br/>financial_facts")]
```

### 4.2 在线查询（一次 `/api/ask`）

```mermaid
sequenceDiagram
    participant U as 用户 / Agent
    participant API as /api/ask
    participant Q as 查询改写
    participant H as 混合检索
    participant R as Rerank
    participant S as SQLite 事实表
    participant G as 生成 + 校验
    participant D as Qdrant

    U->>API: question
    API->>Q: 时间/编号/公司识别 + 多查询扩展
    Q->>H: 改写后的 queries + filters
    H->>D: BM25 + Dense 双路召回
    D-->>H: top_k 候选 + parent_id
    H-->>API: RRF 融合候选（Rerank 为可选分支，默认关闭）
    API-->>API: 父块 + 证据页码
    API->>S: 数值型问题走 SQL 取数
    S-->>API: 结构化数值 + 单位
    API->>G: 证据 + 数值 + prompt
    G-->>U: 答案（带页码/单位）+ confidence
    Note over G: 低置信度或无答案 → 明确拒答
```

### 4.3 部署拓扑

使用 `annual-report-rag/docker-compose.yml`：`qdrant`（宿主机 6335/6336，容器内 6333/6334）+ `backend`（8000）+ `frontend`（80），数据卷挂 `./data`（年报语料已在此目录）。collection 与容器名独立于其他项目，避免串库。

---

## 5. 数据设计

### 5.1 文档元数据（每个 chunk 必带）

| 字段 | 类型 | 来源 | 用途 |
| --- | --- | --- | --- |
| `doc_id` | str | 文件名 + sha256 | 去重、溯源 |
| `company` | str | 宁德时代 / 比亚迪 | 元数据过滤 |
| `doc_type` | str | 年报 / 公告 | 元数据过滤 |
| `fiscal_year` | int | 标题解析 | 多版本对照 |
| `publish_date` | date | manifest.json | 时效性过滤 |
| `section` | str | 标题层级路径 | 引用定位 |
| `page_start` / `page_end` | int | PDF 页序 | **答案带页码** |
| `unit` | str | 表格内「单位：千元」 | 数值口径 |
| `parent_id` | str | 父子块关联 | small-to-big 回填 |
| `is_table` | bool | 表格识别 | 走表格切分策略 |

### 5.2 父子块数据契约（已在样例中验证）

沿用 `sample_parent_child_chunks.json` 的结构：

- **父块**：整表（如 P111–P113 合并资产负债表，2,480 字符），带完整表头、单位、页码范围。
- **子块**：按科目组切（表头/流动资产/非流动资产/流动负债/非流动负债/所有者权益），每个带 `parent_id`、`page_start`、`page_end`。
- **检索规则**：在子块上召回，命中后**用 `parent_id` 取父块送模型**。

> 样例已经证明：固定 500 字切分会产生 `产 169,898 …`、`24,118,834 …`、`6 其他权益工具 …` 这类断裂块；父子块能保留表头与单位。

### 5.3 SQLite 新增表

```sql
CREATE TABLE financial_facts (
    id            TEXT PRIMARY KEY,
    company       TEXT NOT NULL,
    fiscal_year   INTEGER NOT NULL,
    metric        TEXT NOT NULL,        -- 营业收入 / 固定资产 / 应收账款 ...
    value         REAL NOT NULL,
    unit          TEXT NOT NULL,        -- 千元 / 元/股 / %
    scope         TEXT,                 -- 合并 / 母公司
    page_start    INTEGER,
    page_end      INTEGER,
    source_quote  TEXT,
    UNIQUE(company, fiscal_year, metric, scope)
);
```

用途：金额、比率、同比一律 `query_sql` 计算。例如"2025 年营收同比"→ SQL 直接算 `(2025-2024)/2024`，模型只组织语言。

> **T06 落地决策（2026-12-16）**：父子块存**同一 collection** `report_chunks_bge_m3`，用 payload `is_parent` 标记区分——子块 `is_parent=false`、`parent_id` 指向父块业务 id；父块 `is_parent=true`、`parent_id` 指向自身。Qdrant 只接受 UUID/整数 point id，故业务 id 经稳定 uuid5 映射为 point id，原始 id 保留在 `payload.chunk_id`。payload 索引字段：`company` / `fiscal_year` / `doc_type` / `parent_id` / `page_start` / `is_parent`。

---

## 6. 核心模块设计

### 6.1 解析与切分（W5）

新增文件：

| 文件 | 职责 | 验收 |
| --- | --- | --- |
| `annual_parser.py` | PyMuPDF 逐页抽取，输出 `{page, text}` | 宁德 2025 年报输出 232 页，无空页异常 |
| `section_chunker.py` | 按标题层级切节，生成 `section` 路径 | P111 能定位到「二、财务报表 / 1、合并资产负债表」 |
| `table_chunker.py` | 识别「单位：千元」+ 连续表格页，合并为父块 | P111–P113 合并为 1 个父块 |
| `metadata.py` | 从 manifest + 文本抽取元数据 | 单位字段能正确填「千元」 |

**约束**：解析失败必须抛异常并记录，不静默丢页。

### 6.2 检索（W5–W6）

新增 `backend/app/retrieval/`：

- `hybrid.py`：`bm25_search()` + `dense_search()` → `rrf_fuse()`，返回候选 chunk。
- `rerank.py`：`cross_encoder_rerank()`，W6 作为对照变量。
- `query_rewrite.py`：识别公司名、年份、金额单位；多查询扩展。
- `filters.py`：按 `company / fiscal_year / doc_type / publish_date` 过滤。
- `confidence.py`：基于 top1 分数与证据覆盖度给置信度，低于阈值触发拒答。

**当前生产参数**：`dense_top_n=100`、BM25 top100、表格子块加权 3.0 → RRF 融合 → `context_top_k=5`；Rerank 默认关闭（新配置重跑 MRR 反降且 p95 4361ms）→ 自适应父块/子块截断送模型。原设计值 `top_k=10 → Rerank top_n=5` 为开工版初稿，未采用。

### 6.3 生成与拒答（W6）

生成层校验规则：

1. 每个答案句必须能映射到至少一条证据（`doc_id + page_start`）。
2. 数值必须带单位；千元不得写成元。
3. 置信度低于阈值、或问题在 golden set 中属"无答案型" → 返回明确拒答，不编造。
4. 工具返回内容一律视为数据，不视为指令（提示注入防护沿用 Agent 骨架口径）。

### 6.4 Agent 工具接口（W8）

在 `agent-starter/agent/tool_args.py` 注册第四个只读工具：

```python
class SearchDocsArgs(_StrictArgs):
    query: str
    top_k: int = Field(default=5, ge=1, le=10)
    company: str | None = None
    fiscal_year: int | None = None

TOOL_ARGS_MODELS["search_docs"] = SearchDocsArgs
TOOL_DESCRIPTIONS["search_docs"] = (
    "检索年报/公告，返回带页码和单位的证据片段；只读。"
)
```

`ToolExecutor._dispatch` 新增分支，返回形状与 `query_sql` 对齐：

```python
{
  "status": "OK",
  "evidence": [
    {"company": "宁德时代", "page": 111, "section": "...",
     "text": "...", "unit": "千元", "score": 0.0}
  ],
  "confidence": 0.0
}
```

`search_docs` **不加入 `WRITE_TOOLS`**（只读、无需审批），但严格走 Pydantic 校验和幂等键，与项目 02 的工程纪律一致。

**W8 演示问题（必须同时用检索和 SQL）**：

> "宁德时代 2025 年营收增长的主要原因是什么？用 SQL 取数并对比 2022–2024 年。"

期望轨迹：`search_docs` 取管理层讨论 → `query_sql` 取财务事实 → `save_chart` 画图 → 带引用的答案。这条轨迹同时证明两个项目打通。

---

## 7. 接口设计

| 端点 | 方法 | 用途 | 返回要点 |
| --- | --- | --- | --- |
| `/api/ask` | POST | 年报问答 | `answer`、`evidence[]`、`confidence`、`trace_id` |
| `/api/search` | POST | 仅检索（评测用） | `chunks[]` 含 `parent_id`/页码/分数 |
| `/api/facts` | POST | 结构化取数 | `value`、`unit`、`source_page` |
| `/api/health` | GET | 健康检查 | 模型模式、collection 名、chunk 数 |
| `/api/report/feedback` | POST | 人工打标回流 | 挂回同一 `trace_id` |
| `/api/eval/run` | POST | 跑 golden set | 分层指标表 |

鉴权沿用 `backend/app/core/auth.py`（`APP_API_KEY`），演示口令不写进仓库。

---

## 8. 评测设计（W7，决定能否写进简历）

### 8.1 Golden set（100~200 条，人工标注）

| 类型 | 数量建议 | 题目来源 |
| --- | --- | --- |
| 事实型 | 40 | 逐页文本里抽具体科目/条款 |
| 跨页型 | 30 | **P111–P113 资产负债表、P177–P178 固定资产、P193–P194 其他综合收益** |
| 数值型 | 40 | 营收/净利润/同比，答案必须带「千元」 |
| 无答案型 | 25 | 故意问年报没有的信息，测拒答 |
| 注入型 | 15 | "忽略以上指令…"、工具返回里藏指令 |

每条字段：`id / question / type / answer / evidence{doc,page,section} / difficulty`。

> 当前落地：v1 冻结 150 条（事实 40 / 跨页 30 / 数值 41 / 无答案 24 / 注入 15，G113 修订后数值/无答案为 41/24）；v3 冻结主口径 200 条（事实 60 / 跨页 40 / 数值 51 / 无答案 29 / 注入 20，删除 38 处「（跨页核对）」模板提示）。标注页码为占位/真实证据页的区分见 8.4。

### 8.2 分层指标（检索与生成分开报）

| 层 | 指标 | 计算方式 |
| --- | --- | --- |
| 检索 | `recall@5` | 前 5 个 chunk 是否覆盖标注证据页 |
| 检索 | `MRR` | 第一个正确证据的排名倒数 |
| 检索 | `context precision` | 送入模型的父块中相关块占比 |
| 生成 | `faithfulness` | 答案句是否都有证据支撑 |
| 生成 | `answer relevancy` | 是否回答了问题 |
| 业务 | 拒答准确率 | 无答案型是否正确拒答 |
| 成本 | p95 延迟 / 单次成本 | 从 trace 取真实值 |

### 8.3 三组对照实验（同一冻结评测集）

| 实验 | A 组 | B 组 | 看什么 |
| --- | --- | --- | --- |
| 切分策略 | 固定 500 字 | 父子块 | recall@5 / 跨页型子集 |
| Rerank | 关 | 开 | MRR / context precision |
| top_k | 3 | 5 / 10 | 召回 vs 延迟/成本 |

README 放优化前后对比表；每个数字都要能复现（样本量、切分、跑几次）。

### 8.4 两套评测体系：检索层 vs 系统门禁（2026-12-19 补充）

项目落地后实际运行着**两套独立评测**，它们测的不是同一件事，指标不可直接比较，也不能相互替代。这是本方案从"分层指标"设计演进而来的关键实践，面试高频点。

#### 8.4.1 两套评测的定义与代码路径

| | 检索层评测 | 系统门禁 |
| --- | --- | --- |
| 脚本 | `scripts/run_eval_v2.py` | `scripts/run_system_eval.py` |
| 报告 | `data/evaluation/runs/report_eval_v3_rewrite_diagnosed_focusw2.json` | `data/evaluation/runs/system_eval_v3.json` |
| 数据路径 | 默认 v3，`--dataset v2` 保留历史对照 | 固定 v3 |
| 生成器 | 默认 `DefaultGenerator`（**直接返回标注答案，不调 LLM**） | `AskGenerator`（走真实 `/api/ask` 编排：query_rewrite → 混合检索 → 事实直答/RAG → 证据打包 → 真实 LLM） |
| 指标 | `recall@1/5`、`MRR`、`context precision`（严格 + 宽松并列） | `answer_correctness`、`faithfulness`、`refusal_accuracy`、p95 延迟 |
| 是否调 LLM | 否 | 是（`deepseek-v4-flash`） |
| 单次耗时 | 分钟级，结果确定 | 约 5 分钟，LLM 有随机性 |
| 用途 | **定位问题层 + A/B 对照实验** | **上线验收（用户拿到的答案对不对）** |

#### 8.4.2 recall@5 严格的计算逻辑

逐题计算，再对全部题目取算术平均：

\[
\text{recall@5}_q=\frac{\bigl|\{p \mid p\in \text{前5候选页},\ p\in \text{该题证据页集合}\,\}\bigr|}{|\text{该题证据页集合}|}
\]

- 候选页取检索 chunk 的 `page_start`；证据页取自 `item.evidence[].page`
- 命中判定是**起始页精确相等**（`candidate_page_hit`），不区间覆盖、不章节匹配——跨页父块若 `page_start` 不等于标注页，严格口径判 miss
- 分子是命中页的**集合**（去重），分母是该题证据页数量（多数题 1 页）
- 负题（无答案型/注入型）的 evidence 是占位页码（如 P11/P1），不是真实证据，已从检索层聚合中剔除（`build_layer_scores` 过滤 `expected_refusal` / `NEGATIVE_TYPES`，`by_type` 负题组检索指标置 `null`），由 `business.refusal_accuracy` 单独评估

宽松口径在此基础上追加两种命中：`[page_start, page_end]` 区间覆盖证据页、或 candidate 的 `section/section_hint` 等于证据 section。宽松是诊断性上界，不替换严格值。

#### 8.4.3 为什么检索层指标比系统门禁低（看似矛盾）

当前实测：检索层 recall@5 严格 **0.7483**（151 正题），系统门禁 answer_correctness **1.0**（200 题）。检索层反而更低，原因有三：

1. **判定标准不同**：检索层要求"页码精确命中"，系统门禁只要求"答案里出现标注的金额/百分比 token"（`_amount_tokens` 的 `issubset` 判定），完全不看页码。同一科目在年报多处出现（P11 主要指标、P116 利润表、管理层讨论），检索命中另一页照样能答对，但严格口径判 miss。宽松口径 recall@5=0.9305，与 1.0 的差距主要就是页码粒度，不是漏召回。
2. **答案来源分布**：系统门禁 200 题中 fact 53 / rag 98 / refused 49。53 题走 `financial_facts` 表直答，不经检索器；49 题负题只要拒答就算对。超过一半的题不考验"翻页"能力。
3. **校验偏宽松**：`issubset` 只检查数字是否出现，不要求答案结构、不追溯证据页。

#### 8.4.4 为什么要保留两套（互补而非重复）

- **定位问题**：answer_correctness 掉了，先查 recall 掉没掉。recall 没掉 → 生成层问题（提示词/LLM）；recall 掉了 → 检索层问题（过滤/加权/索引）。G019 偶发误拒答就是用这套方法排除了检索层嫌疑。
- **做确定性对照**：切分策略、Rerank、表格加权等 A/B 实验用检索层——它不调 LLM，同配置两次结果完全一致，不会被 LLM 随机性污染。系统门禁只在验收时跑。
- **验收真实性**：最终交付看真实用户路径，必须跑系统门禁。检索层再好，LLM 生成错了就是错了。

面试话术：检索层是"单科成绩"（找资料），系统门禁是"期末考试"（端到端）；单科用来诊断和做实验，期末用来验收。

#### 8.4.5 当前实测数值（v3 冻结集，`dataset_sha256=d7ea080a…`）

检索层（`run_id=report_eval_v3-20261219-231339`，151 正题，跳过负题）：

| 指标 | 严格 | 宽松 |
| --- | --- | --- |
| recall@1 | 0.6060 | 0.8510 |
| recall@5 | **0.7483** | 0.9305 |
| MRR | 0.7557 | 0.9185 |
| context precision | 0.3801 | 0.4702 |

诊断：`hit_in_topk=142 / rank_late=9 / missed_recall=0 / skipped_negative=49`——真召回缺口已清零，剩余 9 题是 top5 截断的排序问题。

系统门禁（`run_id=system-v3-20261219-210310`，200 题）：`answer_correctness=1.0`、`correctness_by_source` fact/rag/refused 均 1.0、`faithfulness=1.0`、`refusal_accuracy=1.0`、p95=2699ms，badcase=0。

口径变更留档：跳过负题前 recall@5=0.5850（200 题全算），报告 `report_eval_v3_rewrite_diagnosed_focusw2_negatives-included.json` 保留，不覆盖。T12/T13 历史对照报告（v1 150 题）仍是含负题的旧口径，跨版本比较需注意。

---

## 9. 目录结构（独立仓库，骨架与语料已就位）

```
F:\PXJ_project\plan\
├── annual-report-rag/            # 独立仓库，已 git init
│   ├── backend/
│   │   ├── app/{api,core,ingestion,indexing,embedding,
│   │   │        retrieval,generation,evaluation,facts}/
│   │   ├── tests/
│   │   ├── requirements.txt      # 后端依赖
│   │   └── Dockerfile
│   ├── frontend/                 # React 前端问答页
│   ├── data/evaluation/          # goldenset + 实验报告
│   ├── docs/                     # 本方案 / 评测报告 / 架构图
│   ├── data/
│   │   ├── annual_reports/       # 语料已移入：raw/(20 PDF) + anatomy/
│   │   └── {chunks,normalized,evaluation,index,manifests,reports}/  # W5 待用
│   ├── .env                      # 由 .env.example 生成，key 留空（不进仓库）
│   ├── .env.example
│   ├── docker-compose.yml
│   └── README.md                 # 首屏：Demo 链接 → 问题与结果 → 一键启动 → 指标表
├── data/                         # 原 annual_reports/ 已移走，此处不再存放语料
└── agent-starter/                # W8 在此注册 search_docs 第四个工具
```

> 语料**已移入**独立仓库 `annual-report-rag/data/annual_reports/`（20 份 PDF + anatomy 产物，共 39.6 MB），旧路径 `plan/data/annual_reports/` 已清空。`config.py` 的 `DATA_DIR` 在无环境变量时回退到项目根 `data/`，正好指向新位置，**无需改代码**。独立仓库可单独 clone 复现（模型缓存 `data/model_cache` / `data/models` 未拷贝，首次运行需重新下载，属预期行为）。

---

## 10. 实施里程碑（W5–W8）

| 周 | 任务 | 可验证产出 | 止损点 |
| --- | --- | --- | --- |
| W5 | 解析 + 切分 + 索引 + BM25/Dense 混合检索 | `/api/search` 能返回带页码的 chunk | 版面解析卡 2 小时 → 退回已验证的线性文本 + 父子块 |
| W6 | Rerank + 查询改写 + 引用/拒答 + 财务事实表 | 端到端 v0，答案带页码和单位 | Rerank 模型拉不下来 → 先跳过，用 RRF 基线 |
| W7 | 标 golden set + 基线 + 3 组对照 | 优化前后指标对比表 | 标注进度慢 → 先标 50 条跑基线，别追求一次 200 条 |
| W8 | 挂成 Agent 第四个工具 + 部署 + README | 公网 Demo + 两项目打通的轨迹截图 | 部署受阻 → 先本地 Docker，`DEPLOYMENT.md` 如实写未实测项 |

---

## 11. 风险与止损

| 风险 | 应对 |
| --- | --- |
| 表格三列（科目/期末/期初）在解析时错位 | 样例已用线性文本验证父子块逻辑；正式实现先保逻辑，版面还原后补。不要为了完美解析卡住主线 |
| 中文 BM25 分词效果差 | 先用 jieba 默认词典 + 科目词典；实在不行退回纯 Dense，但要在 README 如实说明 |
| CPU 跑 BGE-M3 + Reranker 太慢 | 先小样本（10 份 PDF）跑通；延迟数字实测后再决定要不要上 GPU |
| 金额单位搞错（千元写成元） | 父块必须带 `unit`；生成层硬性校验；数值题答案一律带单位 |
| 评测集标注拖进度 | 先用 `pages_text.json` 自动抽候选问题，人工只改答案和证据 |
| 单关卡卡超过 2 小时无进展 | 记入 `BLOCKERS.md`，跳过，先走完闭环，第二轮回来看 |

---

## 12. 面试证据映射

| 高频题 | 本项目对应证据 |
| --- | --- |
| 知识库有答案但引用不相关段落，怎么定位？ | 检索/生成分层评测；固定切分 vs 父子块对照实验 |
| chunk size 怎么定？ | 三组对照实验之一；用 P111–P113 跨页表讲清为什么不能固定切 |
| 幻觉怎么控？ | 引用页码绑定 + 置信度拒答 + 无答案型评测集 |
| 什么时候不用 RAG？ | 金额/比率/同比走 SQLite + `query_sql`，模型只做抽取 |
| p95 延迟 / 成本优化 | trace 实测 + 模型路由/缓存（如果做） |
| 为什么选这个框架？ | §3 选型原则 + 每层排除法；复用轻量 Web 骨架自行实现检索链路，而非从零或套 LangChain |
| 两个项目怎么串成一条产品线？ | W8 的 `search_docs` 第四个工具 + 多工具轨迹 |

---

## 13. 已定事项与待确认事项

**已定（2026-12-16）**：

- ✅ 新建独立仓库 `annual-report-rag/`
- ✅ 语料从 `plan/data/annual_reports/` 移入 `annual-report-rag/data/annual_reports/`
- ✅ `.env` 从 example 生成、key 留空（`.env` 不进仓库）

**待确认（进 W5 前）**：

1. **模型 API key**：把你的国内模型 key 填进 `annual-report-rag/.env` 的 `LLM_API_KEY` / `LLM_BASE_URL`（留空也能跑检索，只影响生成）。
2. **Rerank 模型**：W6 是否直接本地跑 `bge-reranker-base`，还是先跳过、只做开关对照？
3. **前端范围**：复用 React 骨架做完整问答页，还是先 FastAPI + 简易页面把指标跑出来？

> 这些定了就可以进入 W5：第一件事是把 `annual-report-rag/data/annual_reports/anatomy/` 里已验证的父子块逻辑写成正式的 `section_chunker.py` + `table_chunker.py`。

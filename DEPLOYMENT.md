# 部署说明

## 公网 Demo

**未部署公网 Demo。** 原因：当前未获得可访问的轻量云主机与公网域名/备案信息，无法在真实公网环境完成部署与外网提问验证。本文不把本地 Docker 冒称为公网 Demo。

本地交付物可在任意装有 Docker Desktop 的机器上按下面步骤复现，所有指标均为本地实测。

## 本地一键部署（已实测口径）

前置条件：Docker Desktop 可用；宿主机 8000 / 80 端口空闲；根目录 `.env` 已配置 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`，且 `APP_API_KEY` 与 `ADMIN_API_KEY` 长度 ≥ 16 且不同。

```powershell
# 项目根目录
./scripts/deploy.ps1
# 或：docker compose up --build -d
```

脚本会等待 `http://localhost:8000/health` 返回 200 后输出访问地址：

- 前端：`http://localhost`
- API 文档：`http://localhost:8000/docs`
- 健康检查：`http://localhost:8000/health`
- Qdrant：`http://localhost:6335`

停止：`docker compose down`（**不要加 `-v`**，具名卷 `qdrant_data` 保存已索引的 4561 个 chunk）。

## 端口与安全

- 宿主机 6333/6334 被其他项目占用，本项目映射到 6335/6336；compose 内部仍用 `http://qdrant:6333`。
- `backend/.dockerignore` 与 `frontend/.dockerignore` 排除 `.env`、`.venv`、`node_modules`、`tests`、缓存文件；密钥不进镜像。
- 生产模式下 `APP_API_KEY` / `ADMIN_API_KEY` 必须非空、长度 ≥ 16 且不同，否则后端拒绝启动。

## 模型与数据

- BGE-M3 权重位于 `data/model_cache/`，通过 `./data:/app/data` 挂载进容器；`HF_HUB_OFFLINE=1`，启动不联网下载模型。
- 年报 PDF 与索引数据随 `./data` 挂载；重启容器不会丢索引。
- 未做 OCR 与单元格级版面还原，依赖 PDF 文本层。
- 构建时 `backend/Dockerfile` 接受 `PIP_INDEX_URL`（默认 PyPI），本项目 `.env` 使用清华镜像并设 120s 超时/10 次重试，避免 torch 等大包下载超时；`jieba` 已列入 `requirements.txt`。

## 已知未实测项

- 公网可访问性与外网延迟：未部署，未实测。
- 多机/编排环境（K8s）：未实测，当前仅 Docker Compose 单机。
- 真实生产流量下的 p95 延迟与成本：README 中的 2699 ms 为本地 200 题系统评测实测值，非公网压测结果。

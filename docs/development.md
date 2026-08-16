# 开发与重启参考

项目已封存。以下内容用于识别入口和恢复工作，不表示命令在当前环境中仍然可用。

## 技术栈

- Python 3.11+、FastAPI、Pydantic、SQLAlchemy、SQLite。
- React 18、TypeScript、Vite。
- QQ/NapCat Reverse WebSocket。
- OpenAI-compatible Chat Completions 或 Responses 协议模型。

## 目录入口

- `trpg_service/main.py`：应用工厂与服务装配。
- `trpg_service/config.py`：环境变量配置。
- `trpg_service/api/`：HTTP 与 WebSocket 入口。
- `trpg_service/floor/`：QQ 事件到桌面运行的主路径。
- `trpg_service/runners/`：AI GM 回合执行。
- `trpg_service/stage_sessions/`：创作工作台与阶段会话。
- `trpg_service/artifact_packages/`：Artifact Package v2。
- `trpg_service/storage/`：数据库与制品持久化。
- `web/build-workbench/`：前端工程。
- `tests/`：单元、集成、离线流程和检索评估。

## 历史命令

这些命令仅作为入口提示；恢复项目后应先重新锁定依赖并逐项检查。

```powershell
python -m pip install -e .[dev]
python -m pytest
python -m ruff check .
python -m trpg_service.diagnostics --pretty
python -m trpg_service.smoke.napcat_flow --pretty
uvicorn trpg_service.main:create_app --factory
```

```powershell
cd web/build-workbench
npm install
npm run build
```

## 配置入口

复制 `.env.example` 为本地 `.env`。不要提交 `.env`、数据库、制品目录、访问令牌或真实模型密钥。

主要配置类别：

- `TRPG_DB_URL`、`TRPG_ARTIFACT_ROOT`：SQLite 与制品位置。
- `MODEL_PROVIDER`、`OPENAI_*`：主模型。
- `RUN_OPENAI_*`：可选的跑团专用模型。
- `BUILD_MODEL_*`：创作工作台上下文与输出预算。
- `NAPCAT_ACCESS_TOKEN`：Reverse WebSocket 认证。
- `WEB_SEARCH_*`、`MEMORY_EMBEDDING_*`：可选搜索与向量检索。

## 未来重启清单

1. 重新评估模型是否达到 README 中的恢复门槛，先做真人盲测，不先扩展平台。
2. 审计并更新 Python、Node 和前端依赖，重新建立可复现锁文件。
3. 统一桌面 `RunTurnRunner` 与保留的 run-world StageSession 路径。
4. 为数据库建立正式迁移方案，再考虑保留旧数据。
5. 对规则包执行建立真正的隔离边界，或明确限制为可信本地内容。
6. 重新验证账户、权限、座位私密信息、结算和记录馆的端到端边界。
7. 使用真实 QQ/NapCat 和真实模型做受控测试，并记录延迟、成本、泄漏、人工救场和玩家评价。
8. 在任何公开部署前补齐 CI、部署、监控、备份、速率限制和安全响应流程。

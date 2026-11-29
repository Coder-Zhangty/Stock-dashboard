# Milestones 2–3：图解知识库与数据锚定研报

对应 [`11.30技术文档3.txt`](../11.30技术文档3.txt) §§2–4。

## 使用入口

- **图表顶部 → 图解知识库**：按指标、形态、分类和关键词查卡，卡内可切换「直觉教学」和「量化规则」。主图与其他窗格的指标详情也能直接打开教学卡。
- **AI 助手 → 数据锚定研报**：对当前激活窗格提问。结果展示盘面诊断、形态与指标共振、风险与失效价位、数据时效；展开事实清单可查看最近五柱指标、事件、形态以及 VPVR 和结构位。知识引用可打开原卡。该入口只读，图表编辑仍由图表 Agent 处理。

## 安装和导入

准备安装了 `vector` 扩展的 PostgreSQL 数据库。导入账号须能创建扩展和表，或由数据库管理员预先执行 [`001_knowledge_cards.sql`](../backend/migrations/001_knowledge_cards.sql)。现有账号、配额和工作区继续使用 SQLite。

从 `backend/` 执行：

```powershell
python -m pip install -r requirements.txt
python -m pip install -r requirements-knowledge-local.txt    # 仅本地语义编码时需要
$env:KNOWLEDGE_DATABASE_URL = 'postgresql://USER:PASSWORD@HOST:5432/DATABASE'
$env:KNOWLEDGE_EMBEDDING_LOCAL_MODEL = 'BAAI/bge-small-zh-v1.5'
python -m scripts.import_knowledge --seed --embed
```

本地模型首次加载需要可下载模型文件；可用 `KNOWLEDGE_EMBEDDING_CACHE_DIR` 指定持久缓存。此模型输出 512 维，末尾补零写入 `vector(1536)`，不改变余弦相似度。也可使用 `.env.example` 中的 OpenAI 兼容嵌入设置，服务需要实际返回 1536 维向量。导入和后端进程须使用同一模型配置；切换模型后重跑导入。

`--jsonl path` 导入逐行 JSON，复用同一知识卡契约；`--seed` 生成仓库自带语料。导入检查重复 ID、引用的指标、正反动画和契约字段，向量准备完毕后在一个 PostgreSQL 事务里更新卡片。相同内容和模型可重复导入。未设置知识 DSN 时，显示「内置知识库」并走关键词与精确 ID；已配置 PostgreSQL 但没有可用向量时披露降级。模型回复校验失败时重试；若各段仍有合格结论，会剔除不合格结论并注明。无文本模型或任一段缺少合格结论时，展示明确标记的确定性研报。

## 契约和计算口径

| 入口 | 说明 |
| --- | --- |
| `GET /api/v1/knowledge/cards` | 分页、关键词、类型、分类、指标 ID、形态 ID、趋势上下文；仅返回摘要及来源。 |
| `GET /api/v1/knowledge/cards/{card_id}` | 返回 `intuitive_guide`、`quant_rag_spec` 和出处。 |
| `POST /api/v1/research/fact-sheet` | 已登录，请求带 `X-Workspace-Request: 1`。接受标的、市场、周期、复权、可视区间及当前指标参数。后端取行情、调用指标执行器，并对齐时间。 |
| `POST /api/v1/research/report` | 同样认证；额外接受问题和选填模型。精确元数据、PostgreSQL 全文及 pgvector 余弦召回做 RRF 融合，仅专业层送入模型。模型回复复用业务模型权限和 Deep Agent 配额。 |

共 **521 张指标卡、701 张形态卡**。指标沿用执行器稳定 ID；形态由 **60 个几何原型**及明确的先行趋势和成交量过滤生成，另有独立的放量吞没与 RSI 共振卡。动画数据是合成示例。专业层对主流指标提供直接公式，部分长尾指标给出准确实现名、参数、数据源及适用条件。谐波为候选几何；多周期 MSS、ATR 与 VPVR 真空区联合变体没有作为独立形态规则实现。

事实清单按交易日历区分已收盘、未收盘和未核实；缺失、截断和成交量单位影响结果时会披露。VPVR 按确认柱做 OHLCV 重叠分摊，区间受服务端取数范围约束，`bar_estimate` 表示估计。支撑阻力使用已确认摆动点。研报从服务器引用数值与时间；模型给出的未知 ID、无依据数值、错误比较及不匹配的失效价位或方向会被拒绝。量化校验覆盖引用和结构化断言；自然语言解读仍应结合证据核对。

## 复验

- 后端：从 `backend/` 运行 `python -m pytest -q`。将 `KNOWLEDGE_TEST_DATABASE_URL` 指向已经导入的测试库并启用相同嵌入配置，可同时执行真实 PostgreSQL 集成测试。
- 前端：从 `frontend/` 运行 `npm test`、`npm run build`。对隔离、已启动且能注册账号的同源环境执行 `python qa/milestone23.py --url http://localhost:8030 --require-model`。脚本注册临时账号，以 Yahoo NVDA 日线检查三路召回、动画像素变化、播放和正反切换，以及浏览器中的四段研报。去掉 `--require-model` 时允许确定性输出。
- 最终复验：后端 **129 通过**（含真实 PostgreSQL 集成项），前端 **49 通过**，生产构建通过。PostgreSQL 17.6、pgvector 0.8.1 和本地 BGE 编码器完成 1,222 张卡的向量写入；Chromium 跑通真实 Yahoo NVDA 日线 → 混合检索 → `deepseek-v4-pro` → 证据校验 → 四段报告。
- 固定夹具另覆盖未收盘及缺失柱、未来柱过滤、后端重算、引用数值与比较验证、错误回复重试和降级。

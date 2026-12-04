# 12.3 机构投研与四维情绪：实现及验收

规格：[12.3 技术文档](../12.3技术文档.txt)。本次是本机候选；生产未修改。原产品 Milestones 1–3、V5 实时链路保留，原 Milestone 4 暂停。下表的里程碑只指 12.3 规格。

| 条款 | 候选实现／已核验 | 尚未验收 |
| --- | --- | --- |
| 2.1 F10 排雷、主营、股权与估值 | 图表 `Ctrl+K` 打开机构投研，`Ctrl+Shift+K` 打开标的搜索。茅台与苹果用真实东方财富/SEC 数据核对排雷、估值接口；4 条规则独立返回证据与覆盖缺口。PB、PS、EV/EBITDA、PE、ROE 和增速矩阵；分位按 3/5/10 年分别判定样本，申万/GICS 匹配走已授权分类。主营、股东、质押、解禁可导入；未来 12 个月解禁可在图表事件侧栏显示。定时财报审计按证据版本去重，使用配置标的及获准来源；模型回包用夹具核验。 | Tushare 业务拆分适配器尚未用真实凭据验证；营收占比/毛利率同比、基金/北向季度持仓、质押平仓线及申万/GICS 全覆盖仍未验收。自动审计按轮询跟进财报，尚无上游披露推送或真实模型验收。 |
| 2.2 EDB | 美债 2Y/10Y、10Y−2Y、Fed 资产、RRP、US PPI、油铜，以及中国 CPI、PMI、LPR、PPI、M1−M2。机构投研中可搜索、浏览；有可用时间的序列可挂到图表。真实美债 10Y、利差、RRP 已实查，LPR 通过茅台日线主图独立刻度和副图计算；中国 PPI、M1−M2 各实查 34 期最新值。 | 中国社融、中美利差、锂、国内铜现货、DRAM/NAND、BDI、30 城地产、猪粮比及美国 PMI 需授权实值导入。ALFRED 凭据和完整真实公布历史未联调；缺公布版本的中国 PPI 与 M1−M2 仅用于浏览。 |
| 2.3 产业链 | PostgreSQL 递归查询、交互拓扑、边级来源与可用时间、带引用的事件推演。实测独立库的跨市场三节点、循环及时间截断。经授权的本地披露文本支持 LLM 结构化草稿，须复核后导入。 | 自动抓取招股、年报/互动易、统一发行人自动匹配、依赖敞口及大规模真实事件传导。 |
| 2.4 一致预期和研报 | 按财期、币种、EPS 口径做多机构中位数，以首次披露实际值计算预期差并统计 30 日评级变更。研报支持机构及日期引用；真实 pgvector 实例验证文字检索与固定向量检索。 | 没有实接三年卖方覆盖及券商语料授权；未用真实商业研报运行模型。 |
| 2.5 跨资产 | ETF 份额变动与可证实的隐含净申赎、转债双低与已确认强赎倒计时、同合约 IV 样本分位、机构/沪深股通席位识别。 | 真实 ETF、期权逐笔扫单、完整 IV 历史、席位回报与可转债渠道。净申赎估算不是发行人申赎实值。 |
| 2.6 SDK／公式 | `terminal_sdk.Terminal` 四项 DataFrame 接口和 `TSD` 周度截面；已构建 wheel，API 实查 K 线、EDB、财务；一致预期无数据时返回空框及元数据。 | 全市场批量导出及商业行情许可；当前 `TSD` 单次最多 4 只股票。 |
| 3.1 恐贪 | US/CN/HK/CRYPTO 分市场配方，带先验 252 样本窗、至少 60 条、覆盖门槛、3/10 年历史分位。实测全因子夹具以及缺因子无综合分；接入可获准的 FRED/ALFRED 因子和 BTCUSDT 8 小时 funding 适配器。 | VIX 期限结构、期权 PC、市场宽度、AAII、A 股涨跌停/融资、港股沽空、稳定币/清算等完整生产输入。不能用单一 VIX 或 BTC 费率代表全市场。 |
| 3.2 双语 NLP | FinBERT 与可配置中文三分类离线批处理；保留三类概率、模型、渠道、事件标签。服务计算 1h/24h 极性、热度 Z 分数、分歧及 30 天基线。 | 机器未安装 NLP 依赖、未跑实际英文/中文模型；社交来源许可、定时分类、中文 LLM 补充提取和真实数据质量未闭环。 |
| 3.3 资金背离 | 带来源币种的相反方向、带 3 年三项联合阈值的拥挤度；已启用且数据达标时在图表提示。 | CFTC、FINRA 暗池、SEC 内部人及港中资金来源的自动采集；当前按经过审批的 `positioning` 记录取数。 |
| 3.4 可视化 | 原生情绪曲线、市场宽度、热度柱及 20/80 背景带；日内舆情按 1 小时、日线及以上按 24 小时窗口计算。背离等两根确认柱后生成；主图和对应副图各连两个高点，并在确认柱标注。 | 未用真实高频舆情验收背离及热度。尚无穿越窗格分隔线的跨窗格连线。 |
| 4.1／4.2 存储、FactSheet、会诊 | PostgreSQL + pgvector 加法迁移，EDB 可存同比/环比；FactSheet 汇集技术、机构、情绪及近期解禁/获准的期权墙。三名分析角色并行，红队根据首轮观点复核；模型夹具验证引用及权限隔离。原 FactSheet API 与 521 项原有指标的知识库保留。 | 完整真实输入下的四角色外部模型会诊；同业中位数、关联 EDB 趋势/相关性和完整衍生品事实仍未验收。 |

## 时点和授权

- `available_at` 是该版本的最早合法可用时间。报表期、解禁日期、经济观测期不视为披露时间。仅有日期的来源用下一交易时段；无可靠发布版本的 CSV 可做数据浏览，不做历时回测。配置 `RESEARCH_CENTER_FRED_API_KEY` 后可查询 ALFRED 日期版本；不要将 key 保存到文档、客户端或 Git。
- 同业快照保持原币种和股类。当前市盈率优先采用可核对的单股类总市值／TTM 归母净利润；回退到合格的稀释 EPS 时单独标注方法，分位不拼接方法。分位要求窗口头部有观测且每年至少约 40 条有效周值。
- 展示和模型处理分别以 `RESEARCH_CENTER_SOURCES`、`RESEARCH_CENTER_MODEL_SOURCES` 授权。研究稿、公告、舆情正文等必须经各数据合同允许；录入脚本只读取本机批准的文件，图谱抽取结果是复核草稿。未配置来源时显示缺口，未形成完整覆盖时不输出恐贪分。
- 自动 LLM 财报审计默认关闭。启用 `RESEARCH_CENTER_AUTO_AUDIT`、配置服务端 `AI_*` 凭据和 `RESEARCH_CENTER_REFRESH_SYMBOLS` 后，每 15 分钟检查配置标的。只向模型发送获准的披露证据，公共页面只读已经生成的摘要。
- 批量导入和模型问答不走原行情实时 WS。现有主题、桌面窗口状态和同步协议无需迁移。

## 启用与检查

在独立数据库和本地服务先验收。从 `backend/` 运行：

```powershell
# 设置 KNOWLEDGE_DATABASE_URL 为独立 PostgreSQL/pgvector 库。
$env:RESEARCH_CENTER_FEATURES = 'f10,calendar,screen,macro,institutional,sentiment'
$env:RESEARCH_CENTER_SOURCES = 'sec,eastmoney,yahoo,tencent,fred,hkex'
python -m scripts.import_institutional --migrate
python -m scripts.import_institutional --kind records --file .\approved-records.jsonl
python -m pytest -q tests/test_institutional.py
```

导入契约见 [`schemas/institutional.py`](../backend/app/schemas/institutional.py)：`records`、`edges`、`edb`、`reports` 四类。`reports --embed` 还需已配置的向量服务及模型授权；NLP 依赖在 [`requirements-institutional-nlp.txt`](../backend/requirements-institutional-nlp.txt) 中，只需在采集机安装。Tushare 与 AKShare A 股采集见 [`collect_institutional_cn.py`](../backend/scripts/collect_institutional_cn.py)。在专用测试库设置 `INSTITUTIONAL_TEST_DATABASE_URL` 复跑真实 PostgreSQL 测试。

在仓库根目录执行 `python -m pip install ./backend/terminal_sdk` 安装 SDK；`Terminal(base_url)` 支持 `get_bars`、`get_edb`、`get_financials`、`get_consensus`。时间序列索引按源频率或交易日历，保留复权与来源等 `DataFrame.attrs`，金额默认为服务端十进制字符串。

## 2026-12-03 验收记录

- Web 1280 px、428 px 和真实 Windows 1.0.1 EXE（连接本地候选，绕过离线缓存）通过机构投研、EDB 和情绪缺数状态检查。两个 Web 尺寸还通过从 EDB 页面挂载真实 LPR 的测试；已有双主题、双轴平移、共享时间轴、绘图和账户区 QA 通过。
- 真实苹果、茅台财务及估值 API 通过；真实茅台 `TSD` 查询返回 8 周记录。苹果 PB 和 PS 样本覆盖 3/5/10 年，茅台 PB 覆盖 3 年；个别指标、财期或历史窗仍为缺值。SDK 在同一候选取得 10 根日线、747 个美债收益率观测及 34 项财务行。
- 通过真实 PostgreSQL/pgvector 的重复迁移、图谱、分期和检索用例。四角色会诊通过隔离账号 API，技术与风控走确定性候选流程；没有模型授权或情绪数据时，其他角色显示无证据。此测试不能代替生产模型、真实研报或完整情绪源验收。
- 真实茅台 K 线上挂载情绪测试夹具，验证背景带和主副图背离挂载，截图检查到橙色背离标注。测试夹具无实际投资含义。
- 后端全量回归 **175 通过、1 跳过**（包括本次机构 PostgreSQL 集成）；前端 **73 通过**、Vite 构建通过，桌面状态 **3 通过**。V5 四窗格 12 秒隔离回归：行情链路 100.07 更新/秒，画面中位 60.01 fps。

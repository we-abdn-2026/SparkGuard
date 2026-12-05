# Spark Guard 重构与升级蓝图（功能定位与工程架构）

本文档汇总 Spark Guard 进入下一阶段（V2）重构开发前的深度诊断结论，明确区分**功能优化（决定生态位、创新度与核心价值）**与**工程优化（决定可维护性、并发性能与交互清晰度）**，作为后续分阶段重构开发的统一蓝图。

> **项目契约与证据边界**
>
> - 本文档定义重构目标与架构演进方向，不代表下述规划能力已完成现场实测或效果验收。
> - 重构全过程继续严守既有产品红线：系统定位为工业视觉旁路可观测与人工复核平台；语言模型仅提供多源证据推理、原因假设与核验建议，**严禁直接触发产线控制命令**；缺失、超时、模型报错、证据冲突与证据不足必须显式保留，不得回退为默认正常结论；历史封存实验与已消费验证集原样保留，不覆写或重算为新盲测。

---

## 一、战略重定位：核心痛点与目标生态位

### 1. 当前版本的核心卡点诊断

1. **生态位夹在中间、上下够不着**：
   - 向下：仅靠单帧 OpenCV 硬阈值（清晰度、亮度、对比度、相位相关位移）报警，与工业相机／传统视觉软件自带的基础监控同质化，价值偏薄；
   - 向中：CPU 单模型 `ResNet18 + PaDiM` 在真实多光照域（如 MVTec AD 2 `vial`）下召回率归零，无法与专业 AOI 设备比拼主检检出率；
   - 向上：本地 Spark-X2.5 仅接收全图均值文本与规则预计算的布尔标志（`src/llm/prompt_builder.py`），在现有单帧 5 分类任务上与毫秒级确定性规则（20/20）完全重叠，未能体现大模型不可替代的推理增益。
2. **视觉到语言模型的严重“信息断崖”**：
   - `src/inspection/padim.py` 已提取 `ResNet18` 三层多尺度特征并计算出完整的 `224×224` 空间异常热力图 `anomaly_map`，但 `src/inspection/vision_model.py` 在推理出口通过 `score, _ = self.model.predict(...)` 直接丢弃了整张热力图，仅保留单一标量 `max()`，导致下游 Spark 完全丧失空间位置、几何形态与多尺度语义线索。
3. **人工复核与多工位未形成数据飞轮**：
   - 人工复核结论写入数据库后即告结束，既未沉淀为可复用的本机排障经验，也未用于抑制重复良性误报；多工位入口（Fleet）仅停留在单机页面透传与待办汇总，缺乏跨工位横向对比诊断能力。
4. **三大产品世界耦合在同一单体界面与进程锁中**：
   - 产线日常监测（约占应用代码 61.7%）、离线研发评测实验台（约占 24.7%，含脚本达 37.2%）与多工位集中运维（约占 13.6%）混排在同一套侧边栏、同一个 `src/api/app.py` 闭包及同一把 `Workstation.lock` 下，造成现场操作员认知过载与运行态锁竞争。

### 2. 重构后的产品定位与生态位

- **一句话定位**：面向工业视觉质检产线的**「端侧可观测性（Vision AIOps）、空间语义深度复核与故障记忆平台」**。
- **核心生态位**：不做替代现有商业 AOI 的主检黑盒，而是卡住现有 AOI 与云端 MLOps 之间的高价值空白带——做**上游质检系统的“独立健康黑匣子” + 越用越懂本机台的“本地排障副驾驶” + 车间级“跨工位质量归因雷达”**。

```mermaid
flowchart TB
    A["底层硬件与产线执行：工业相机 / 光源 / 工装 / 外部控制接口"] --> B["主检层：现有商业 AOI / 上游质检流 / 内置轻量视觉探针"]
    B -->|"实时图像帧 + 判定/异常热力图"| C["Spark Guard 端侧核心层"]
    subgraph C["Spark Guard：工业视觉 AIOps × 空间语义复核 × 经验飞轮"]
        C1["可观测性层：恒定内存端侧流式时序预测(TTD/保形区间) + 冻结基座轻适配 + 分布偏移(PSI/MMD) + 人工推翻率"]
        C2["空间语义强化层：热力图拓扑 / 浅深层解耦 / 跨帧空间 IoU 提取"]
        C3["Spark 推理与记忆层：本机故障案例库(CBR) + 多源证据消歧 + 受限工具调用"]
        C4["自愈与联动层：免重训误报消除 + 多工况基线 + 先留证后执行停线契约"]
    end
    C --> D["多工位与合规交付：跨工位横向差分归因 + 班次交接简报 + 合规审计证据包"]
```

### 3. 重构后的产品形态（单端口双工作区 + 独立集中运维）

| 产品形态 | 目标角色 | 核心职责边界与隔离方式 |
| --- | --- | --- |
| **产线监测工作区（Production，默认 `8501` `/api/*`）** | 产线操作员、质量复核员、视觉调试工程师 | 实时监测、端侧慢漂移时序预测与 TTD 预警、空间热力图与故障记忆辅助复核、免重训误报消除、多工况基线与安全停线联动；五项产线导航，默认隐藏离线评测面板 |
| **研发实验台工作区（Lab，同端口 `8501` `/api/lab/*`）** | 算法研发与质量方法工程师（管理员专属） | 跨批次防泄漏编排、固定回放评估、A/B 版本对比、时序预测滚动回测对照与复核盲评研究；**同端口独立引擎、独立数据库（`data/lab/lab.db` 或 `<stem>-lab/lab.db`）、独立锁与回放线程**，不打开相机或模型健康线程，实验基线／事件只读，通过顶栏 RBAC 切换与生产采集隔离（`--profile lab` 仅保留脚本级纯离线兼容入口） |
| **Fleet Ops（车间集中归因与运维台，独立应用）** | 车间主管、设备维护与运维管理员 | 跨工位横向差分归因（单机故障 vs 整线来料/环境变异）、集中异常分诊、模型/配方金丝雀分批灰度发布与回滚、班次简报与全局审计；代理单工位端口下的产线与管理员专属研发双工作区 |

---

## 二、功能优化分层蓝图（拉升定位、创新度与核心价值）

### F1. 可观测性跃迁层：从“单帧硬阈值报警”升级为「Vision AIOps 与端侧流式时序预测」

1. **端侧恒定内存流式时序预测与漂移自适应创新机制（Edge Streaming Forecasting & Risk-Aware TTD）**
   - **独立模块与测量身份解耦**：新增独立 `src/forecasting/`（不混入 `src/monitoring/*.py` 已冻结的 v2 回放测量执行哈希 `EXECUTION_FILES`，避免预测算法演进破坏历史回放可比性），统一版本化 `SeriesForecaster` 协议，强制显式输出 `status: ok | warmup | unavailable | error`、`quantiles: {p10, p50, p90}`、`slope`、`changepoint`、`time_to_threshold` 与 `recent_coverage`。
   - **机制一：固定状态、恒定内存流式递推（吸纳状态空间 / TiRex-2 端侧流式范式）**：
     - 先将非均匀采样与停机空洞聚合为固定时间分桶（如 10s / 1min，缺口显式标 `gap`），杜绝将“帧序号”误作“等间隔时间轴”；
     - 默认内置零额外权重的 **Kalman 局部线性趋势 + 阻尼双指数平滑（Damped Holt）**（纯 `numpy`/`scipy`，`< 1ms`、KB 级恒定内存），避免长流式监控下 Attention KV-Cache 内存膨胀；基线代次变更或工况切换时显式清空滤波器与残差状态。
   - **机制二：冻结主预测器 + 旁挂轻量在线残差适配与无监督漂移感知（吸纳 ELF / DA-MSDL / PADRE 范式）**：
     - 保持主预测器冻结、无需返云重训，旁挂 **CUSUM / Page-Hinkley 变点检测 + 无监督分布偏移检测（PSI / 一维 Wasserstein / MMD）** 与极轻在线残差适配器；对延迟到达的残差反馈做漂移模式加权，抑制单次瞬时抖动过拟合；
     - 引入**在线保形预测校准（Online Conformal Prediction）**，用近期真实观测残差动态校准 `p10 / p90` 预测带，不依赖脆弱的高斯误差假设。
   - **机制三：风险感知越限倒计时（Time-to-Threshold / TTD，吸纳仪器校准预测维护范式）**：
     - 结合当前参考基线与既有硬阈值（如清晰度下降、亮度偏移、异常分超限），在跌破红线前输出带分位数不确定性区间的预计触及阈值时间 `[T_low, T_mid, T_high]`，识别 LED 光源衰减、镜头积灰与机械热漂移；斜率不显著或样本不足时显式返回 `no_crossing` / `insufficient_data`；
     - **严守产品红线**：预测曲线与 TTD 仅用于前端预测带可视化、维护校准预警与 Spark 复核上下文，**严禁直接触发自动停线或产线控制命令**。
   - **可选强模型插件轨（Track 2）与 Lab 滚动回测验收**：
     - 预留 `SeriesForecaster` 异步低频子进程插件接口（复用 `VisionRuntime` 进程隔离与超时终止模式），按分钟级聚合窗口可选接入端侧轻量或零样本时序模型（如 `TiRex-2` / `TTM` / `Chronos-2` / `AutoETS`），失败显式返回 `unavailable` 且不静默回退；
     - 在单端口「研发实验台（Lab）」内提供统一**滚动时间起点回测（Rolling-Origin Backtest）**，固定输出 MAE/sMAPE、Pinball Loss、90% 经验覆盖率、变点检测延迟与端侧 CPU 延迟，严格区分软件模拟退化验证与真实工位验证（若后续实际引入外部模型源码或权重，须按项目契约登记固定仓库版本、文件范围与许可）。
2. **无真值场景下的两大黄金健康度 KPI**
   - **分布偏移监控**：跟踪上游判定分数／特征分布相对基线的统计距离（PSI / 一维 Wasserstein / MMD），捕捉模型“慢性不确定性上升”。
   - **人工推翻率（Operator Override Rate）**：打通上游 `DetectionRecord` 与人工复核 `incident_assessment`，统计单位窗口内人工推翻上游 NG/OK 判定的比率变化，直接量化上游 AOI 模型老化或容差过严程度。
3. **三元交叉归因与实时上游质检接入**
   - 扩展 `src/inspection/results.py` 仅支持离线静态文件包的限制，新增轻量实时上游质检结果流接入协议（HTTP Webhook / 本地有界队列，按帧号或图像摘要对齐）。
   - 联合解耦**成像物理域**（清晰度/亮度/对位及 TTD 趋势）、**上游判定域**（NG 率/分数分布/延迟）与**人工复核域**（推翻率/确认类别），自动区分光学硬件退化、上游算力异常与真实来料批次波动。

### F2. 上游视觉改进与空间特征语义强化层：打通热力图断崖，为 Spark 供给高密度空间证据

1. **新增确定性「空间特征语义编码器（`SpatialEvidenceExtractor`）」**
   - 打通 `src/inspection/vision_model.py` 丢弃 `anomaly_map` 的断点，在视觉子进程内对 `anomaly_map`、像素残差与对齐掩码做毫秒级（`< 5ms`）几何与统计提取，向 Spark 输出结构化 `spatial_evidence`：
     - **能量分布形态**：背景中位数 `background_p50`、峰均比 `peak_to_median_ratio`、超阈值面积占比 `exceed_area_ratio`（区分全域光照漂移与局部紧凑异常）。
     - **连通域几何拓扑**：Top-K 异常簇的九宫格方位、ROI 内外归属、面积占比、长宽比／细长度 `elongation`（区分线状划痕与团块污渍）、紧致度，以及贴近目标轮廓边缘的环状重影占比 `edge_halo_ratio`（识别微位移配准残差引起的伪异常）。
     - **ResNet18 多尺度语义解耦**：改造 `src/inspection/padim.py` 中 448 维随机混抽 100 通道的做法，按 `layer1`（浅层边缘／纹理／反光／失焦）与 `layer2/layer3`（中深层结构／缺件／形变）分层统计异常分，输出 `shallow_score`、`deep_score` 与 `shallow_to_deep_ratio`。
     - **跨帧空间持续性（Spatial IoU）**：缓存最近 `3–5` 帧超阈值异常掩码，计算跨帧空间重叠度 `spatial_iou` 与质心漂移距离——连续多帧不同工件下 `spatial_iou > 0.7` 强指向**固定镜头污渍、坏点或工装固定反光**；位置随工件变化则指向真实产品缺陷或随机异物。
2. **端侧视觉检测器本身的算法升级**
   - **分层协方差收缩与鲁棒聚合**：将 `ShrinkagePaDiM`（对角收缩／Ledoit-Wolf 小样本稳健估计）纳入正式配方体系；引入可选局部光照归一化（通道 L2 归一化／ROI 亮度对齐），并用 `Top-K 均值 / p99.5 分位` 替代脆弱的单像素 `max()`。
   - **`DensePatchMemory` 运行时扶正**：将 `src/inspection/methods.py` 中已验证的局部特征记忆库（`< 2 MiB`，容忍轻微位姿抖动）接入实时视觉运行时，与高精度对位的 `ShrinkagePaDiM` 形成互补双候选。
   - **通用几何 ROI 裁剪与热力图留证**：解除 `640×480` 强制变形缩放与 `224×224` 整图压缩对微小缺陷的抹平，支持可配置矩形／多边形 ROI 裁剪推理；冻结事件同步保存轻量热力图叠加层，在复核界面可视化高亮 Top-K 异常簇供人工核对。

### F3. Spark 模型链路重构层：从“复读规则分类”升级为「故障记忆飞轮（CBR）+ 多源消歧副驾驶」

1. **重构输入输出契约：把确定性结论还给规则，把复杂消歧交给 Spark**
   - 停止让 Spark 重复计算规则已 100% 确定的基础阈值分类；将确定性漂移指标作为**只读既定事实**，连同新增的 `spatial_evidence`（空间形态、浅深层比、跨帧 IoU）、端侧流式时序预测证据（退化斜率、变点、带区间的越限倒计时 TTD、分布偏移 PSI/MMD）与操作员现场记录一并输入 Spark。
   - Spark 聚焦规则无法硬编码穷举的任务：**多维异构／冲突证据联合消歧**（例如区分“镜头固定油污 vs 产品划痕”、“配准边缘重影 vs 真实边缘崩缺”、“突发瞬时抖动 vs 持续数小时光源慢衰减”）、竞争根因排序、针对性现场核验步骤与不确定性说明；`src/llm/evidence_guard.py` 同步升级为核查空间、跨帧与时序预测数值引用的真实性。
2. **端侧「工位故障案例记忆库（Case-Based Reasoning, CBR）」**
   - 当人工复核确认根因、记录有效处置动作并经后续连续帧验证恢复后，系统自动将 `[指标漂移指纹 + 空间语义特征向量 + 确认根因 + 有效处置步骤 + 恢复耗时]` 沉淀入本工位 `fault_cases` 记忆库。
   - 新异常触发复核时，先基于多维特征指纹检索本机 Top-K 已验证历史相似故障案例，注入 Spark 上下文做对比推理，实现**“老师傅排障经验资产化，越用越懂本机台”**。
3. **受限本地工具调用（Agentic RCA）与跨事件班次简报**
   - 为复核引擎提供只读、确定性有界的本地查询工具（查询本机近 24h 指标趋势、检索本机历史故障记忆、查询同产线邻近工位同期状态），实现按需取证的本地 Agentic RCA；同时预留紧凑多模态模型（裁剪区看图）的可插拔接口。
   - 支持按根因周期自动聚类同一班次内的多次告警，一键生成结构化**班次质量与维护交接简报**。

### F4. 复核驱动的数据自愈与多工况自适应层：打通「复核 → 进化」闭环

1. **免重训在线误报消除（Training-Free False Call Reduction）**
   - 针对人工复核明确判定为“可接受良性波动（如新批次表面反光差异导致的误报）”的事件，支持管理员／授权工程师在**完整快照留证、影响评估与一键回滚**保护下，将该正常局部特征增量写入 `DensePatchMemory` 记忆库或更新当前工况容差边界，无需返云重训即可消除同类重复误报。
2. **复核即难例入池（Hard-Case Pool）**
   - 人工复核确认的误报与真实新型缺陷一键归入结构化难例样本池，直接衔接基线重标定与研发实验台的数据集构建，不污染原始事件证据。
3. **多工况／多料号基线管理（Multi-Regime Baseline）**
   - 支持单工位按产品料号（Recipe）或照明工况维护多套已验证参考基线与视觉配方，换型或换班时显式切换（或给出特征最匹配基线建议），消除单一静态基线在换产时的全线误报。

### F5. 多工位横向差分归因与企业合规交付层：放大群智与审计护城河

1. **跨工位横向差分诊断（Cross-Station Differential Diagnostics）**
   - 在 `src/fleet*.py` 汇聚各工位时间对齐的健康度摘要，自动执行同产线／同型号横向对照：
     - **单点异常、同组正常** → 优先归因于该工位相机、光源、工装或本地模型异常；
     - **多工位成像物理指标稳定，但 NG 率／分布偏移同步抬升** → 优先归因于上游来料批次变异、公共工艺参数漂移或车间环境变化。
2. **金丝雀分批模型／配方发布编排**
   - 打通集中端视觉配方与模型策略的受控推进：单工位试运行 → 观测窗口内无异常与推翻率恶化 → 分批推进其余工位 → 遇失败或未知反馈立即暂停并保留一键回滚目标。
3. **合规质量审计证据包（Compliance Audit Package）**
   - 将不可变冻结原图／热力图、空间与测量快照、模型版本与摘要、免重训容差／记忆库每次修补记录、停线命令反馈链与人工复核签名，整合为带完整性校验清单的标准化审计导出包，直接服务高合规制造场景追溯要求。

---

## 三、工程优化分层蓝图（支撑功能演进的架构与交互底座）

### E1. 单端口双工作区隔离与前端信息架构（IA）重构（Wave 2 已落地）

1. **单端口双工作区与路由解耦**
   - 默认单端口 `8501` 同进程运行产线监测（`/api/*`）与管理员专属研发实验台（`/api/lab/*`），通过顶栏 RBAC 工作区切换与不可变 `ApiScope` 客户端彻底隔离请求、图像、下载、轮询缓存与草稿。
   - 产线导航收敛为五项高频闭环：**监测工作台**、**事件复核**、**基线与漂移**、**本地模型**、**采集与维护**；研发导航独立为六项：**样本与回放**、**数据集编排**、**回放评估**、**复核研究**、**实验基线（只读）**、**实验事件（只读）**；软件合成扰动与模拟停线反馈收敛至演示抽屉。
2. **拆解超大复合页面与消除重复块**
   - 已将实时视觉检测器（`VisionPanel.tsx`）从 `ModelPage.tsx` 剥离并归入 `#settings/vision`；`ModelPage` 专司 Spark 复核引擎日常运行、部署与维护诊断；整机诊断、快照、受管备份与独立边缘账号审计统一收口至 `#settings/maintenance`。
3. **交互一致性、细粒度权限与全站去噪**
   - 全站路由同步 URL Hash（含 Fleet 顶栏与模型子分区），支持刷新保持与深链接；修复 `.station-switch` 伪交互。
   - 细化动作级 RBAC：消费后端 `capabilities` 矩阵，非管理员禁用 `/api/lab/*` 入口与受限写操作，但保留只读查询、取景预检与日常操作。
   - 全站移除装饰副标、重复教学说明卡、页脚口号与 `RuntimeBoundary` 冗长免责声明，仅保留实际操作、真实数据、来源状态及动态异常／证据不足提示。

### E2. 后端模块化拆分与并发锁解耦（衔接单端口双实例架构）

1. **拆分单体 API 入口（`src/api/app.py`）**
   - 已将 `create_app()` 拆分为十组领域 `APIRouter` 模块（`monitoring`、`baseline`、`line_control`、`llm`、`vision`、`maintenance`、`acquisition`、`datasets_eval`、`review`、`lab_replay`），并在单端口下同时注册冻结的 82 项根 `/api/*` 与 33 项 `/api/lab/*`；Fleet 独立由 `src/fleet.py` 提供。
2. **拆解 `Workstation` 上帝对象、双实例共享资产锁与细粒度并发（Wave 3 重点）**
   - 单端口双工作区已将 `app.state.station` 与 `app.state.lab` 拆为两个独立引擎实例、独立 `RLock`、独立回放线程与独立数据库，但两者通过 `shared_assets` 共享 `DatasetStore`、`AcquisitionStore` 与 `ResultStore`（位于生产数据库同级目录）。
   - **Wave 3 必须显式消解单端口双实例遗留耦合**：
     - 跨实例共享资产读写（`S14`）须收口到**统一共享资产 I/O 锁与跨实例修订号**，且生产维护屏障（如 `workspace-backup`）须同步拦截针对共享资产目录的 `/api/lab/*` 写操作（`/api/lab/datasets/import`、`/api/lab/composition/publish`、`/api/lab/inspection-results/import`），避免备份期间共享目录被并发修改；
     - 分离 `ModelManager` 锁与工作站锁（`S15`）时，同步把 `lab` 实例中未启用的 `ModelManager` 与 `VisionCatalog` 骨架从 `Lab` 引擎剥离；
     - `S13`/`S16` 继续针对历史查询、生产视觉加载与 `lab` 内部回放准备去锁，保留 `LineControl` 与视觉目录的既有隔离边界，避免跨锁双向死锁；
     - 补齐 `src/path_access.py` 中 `host_path_endpoint()` 对 `lab/` 前缀路径的识别，确保 Fleet 转发 `/stations/<id>/api/lab/*` 主机路径请求前同样执行上游 `managed_imports` 边界前检。
   - 保持**版本化测量身份**（`LEGACY_MEASUREMENT_SOURCE_SHA256` 与 v2 `measurement_identity`），跨测量版本默认不可直接混比。
3. **管线职责单一化与死代码清理**
   - 已清理未调用的 `src/inspection/detector.py` 及其导出；Wave 3 (`S17`) 拆分 `src/pipeline.py` 中混杂的相机读取、合成扰动、参考残差代理、图像落盘编码、事件落库与复核线程池调度，完整保留“事件生命周期与帧证据同事务原子提交、写失败回滚连续计数”的一致性边界。

### E3. 存储投影加速与大体积图像先读后写外置（兼容生产库与独立 Lab 库）

1. **不可变事件事实 + 内容寻址附件 + 可重建结构化查询投影（`src/storage.py`）**
   - 保留 `events` 作为不可变审计事实源（兼容未知／历史事件类型与审计链），在其之上建立事务内同步更新或按游标可重建的**结构化查询投影表**（会话、高频遥测摘要、事件索引、最新人工判定与合格故障案例 `fault_cases`），移除分页 SQL 中的 `json_extract` 全表扫描与硬编码中文 `CASE`。
   - 将冻结事件的原图、参考图、前一帧与异常热力图外置为**各自数据库目录**下的 **SHA-256 内容寻址不可变附件文件**（生产附件归生产目录、Lab 附件归 Lab 目录，严禁跨域混存）；严格执行**“先支持双格式读取与外置备份／导出／归档／恢复，再开启新事件外置写入”**。
2. **统一 SQLite 连接策略、离线复制迁移与备份分层**
   - 统一 `EvidenceStore`、`ModelTasks` 与 `LineControl` 的 WAL 配置与版本化 Schema 迁移入口（不引入跨线程共享连接），生产库与 `lab.db` 共用同一 Schema 演化与离线复制迁移工具（不在启动时原地重写旧证据）。
   - **明确单端口双库的备份归档边界**：生产受管工作空间备份（`workspace-backup`）覆盖生产库、生产附件、共享样本／采集／结果资产与生产视觉／模型配置，**不包含独立 `lab.db` 与 Lab 独有的 `review-studies/`**；备份与归档期间跨实例阻断共享资产目录的写入，恢复始终只写新目录并默认关闭自动模型与停线动作。

### E4. 远程安全边界前置与外部硬件适配契约

1. **前置收紧远程模式下的本机文件系统暴露**
   - 在放开细粒度角色权限或新增流式接入之前，优先在 `edge` 远程认证与 `fleet` 代理模式下收紧 `/api/local/paths`（`PathInput.tsx`）与任意路径导入接口，执行后端路径白名单、符号链接与越界核验。
2. **标准化外部接入契约**
   - 固化 `LineAdapter`（控制输出）与版本化实时检测证据流（输入）的抽象协议与超时／乱序／未知状态契约；真实外部 AOI 协议与真实 PLC 仍受外部设备资源约束，默认仅启用显式标识的软件模拟源。
3. **文档与源码包清单同步**
   - 同步修正过时说明（如 `docs/ui-design.md` 中“无身份认证与多工位隔离”），新增静态配方或 JSON 资源时同步核验 `scripts/build_submission.py` 源码包白名单。

---

## 四、经代码耦合审查校准的推进顺序（7 波次 / 40 切片）

为避免“大爆炸式重构”破坏封存哈希不变量（`METHOD_FILES`、`deployment_digest`、`prompt_recipe_sha256`、`ReviewStudyStore` 历史重验及 `MEASUREMENT_SOURCE_SHA256`），按以下**严格先后依赖的 7 个波次（对应可独立提交验证的 Slice 1–40）**推进：

> **核心排序原则**：先冻结历史兼容与远程路径安全边界 → 小步拆路由与单端口双工作区 → 针对真实阻塞点拆锁与事务边界 → 先备齐读写／备份协议再启用图像外置 → 先补齐结构化人工判定、工况事实与端侧流式时序预测 → **在不改动原检测分数的条件下优先打通空间语义证据与 Spark 故障记忆（CBR）** → 最后独立推进新视觉算法候选、受控记忆库适配与跨工位编排。

| 波次 | 切片范围 | 核心交付内容 | 关键风险控制点 |
| --- | --- | --- | --- |
| **Wave 1：兼容护栏与安全边界前置（已完成）** | `Slice 1–6` | 固定重构前静态摘要夹具（不靠运行时重算）；收紧远程 `/api/local/paths` 路径授权（`E4` 前置）；建立历史复核提示词／解析／`evidence_guard`／评分报告的版本分派；冻结旧视觉执行路径并建立外层版本分派；建立版本化测量身份；统一 SQLite 迁移入口 | 确保旧回放、两类封存视觉配方、历史提示词与旧研究报告在后续代码演进中 100% 原样可读、不重签、不误放行 |
| **Wave 2：API 路由拆分与单端口双工作区重构（已完成）** | `Slice 7–12` + 单端口收口 | 机械拆分 `app.py` 为十组领域 `APIRouter`（同步清理 `detector.py`）；收口为默认 `8501` **单端口双工作区**（冻结 `/api/*` 82 端点 + 管理员专属 `/api/lab/*` 33 端点、独立 Lab 实例／数据库／锁／回放线程，共享样本与采集资产）；落地前端五项产线／六项研发导航、`ApiScope` 隔离、统一 URL 深链接、动作级 RBAC、重排 `ModelPage`/`SettingsPage` 与全站去噪 | 保持根 `/api/*` OpenAPI 与兼容夹具零破坏；生产与 Lab 独立数据库、锁与事件循环非阻塞；后续 Wave 3 须同步收口跨实例共享资产写屏障 |
| **Wave 3：精确去锁、双实例资产协同与管线解耦** | `Slice 13–17` | 历史查询采用“短锁捕获快照身份 + 锁外查询”；采集留存／数据集编排独立 I/O 所有权并**跨 `station`/`lab` 统一共享资产锁与维护屏障**（同步补齐 `host_path_endpoint` 的 `lab/` 前缀核验）；分离 `ModelManager` 锁与工作站锁并**剥离 Lab 中未用的模型／视觉目录骨架**；生产视觉加载与 Lab 内部回放统一“预约—准备—核对—提交”；拆分 `pipeline.py` 计算、原子留证与复核调度 | 用线程屏障单测证明慢查询／探测／Lab 回放不阻塞产线采样；备份期跨实例拦截共享资产目录的 Lab 写入；写证据失败仍打断报警与停线连续计数 |
| **Wave 4：查询投影与先读后写图像外置** | `Slice 18–22` | 建立 `events` 驱动的结构化查询投影（同时适配生产库与 `lab.db`）；实现内容寻址附件存储与双格式读取（按各自库目录独立存放、暂不开写）；打通含附件清单的导出、快照、归档与新目录恢复（明确生产备份不含 `lab.db`）；开启新事件图像外置（先落盘附件再提交 DB 引用）；提供离线复制式旧库迁移工具 | 严禁在备份／归档支持附件前开启外置写入；跨事件共享附件归档不误删；生产与 Lab 附件严禁跨域混存；旧 SQLite 快照保持可读 |
| **Wave 5：人工／工况事实与端侧流式时序预测** | `Slice 23–26` | 拆分结构化人工判定（产品判定、漂移判断、处置动作与恢复观察）及**难例入池（直通共享资产层供单端口 Lab 编排）**；实现生产侧显式多工况／料号配置与基线切换；建立有界实时检测证据流内核；**在独立 `src/forecasting/` 落地恒定内存端侧流式时序预测（时间分桶 + Kalman/Damped Holt + CUSUM/Page-Hinkley + 冻结基座旁挂轻量残差适配与在线保形校准 + 风险感知 TTD 越限倒计时 + `SeriesForecaster` 插件接口与 Lab 滚动回测）**、PSI/MMD 分布偏移与带覆盖率分母的人工分歧统计 | 工况／基线切换必须清空滑动窗口、空间历史、停线连续计数**与时序预测滤波器状态**；`src/forecasting/` 严禁污染 `src/monitoring/*.py` v2 测量哈希；预测／TTD 严禁触发停线；区分模拟退化回测与真实工位验收 |
| **Wave 6：保分版空间语义证据、Spark CBR 与受控消误报（已完成）** | `Slice 27–32` | 交付纯函数 `SpatialEvidenceExtractor`；在不改变原检测分数与阈值的前提下打通跨帧空间 IoU 与复核页热力图叠加；升级 Spark 空间语义＋时序预测（斜率／变点／TTD）复核契约与数值核查 guard；上线合格故障案例发布与本机 CBR 检索；接入 `DensePatchMemory` 独立运行配方及**带不可变新版本与回滚的受控记忆库适配** | **不等待底层视觉重训即可提前释放 Spark 空间＋时序推理与故障记忆核心价值**；记忆库修补必须人工发起并生成新候选版本，禁止静默就地改写 |
| **Wave 7：新视觉算法候选、跨工位差分归因与合规交付** | `Slice 33–40` | 新增通用几何 ROI 裁剪配方与分层特征／协方差收缩／分位数聚合视觉候选（不替换旧默认模型）；落地 Fleet 跨工位健康摘要与横向差分观测、有界只读取证工具、金丝雀分批发布编排、可追溯班次交接简报、完整审计证据包及隔离副本全链路打包复现 | `spatial_iou` 与跨工位相关性仅作候选观测线索、不直接断言物理根因；源码包验证在隔离副本执行，不覆盖工作区历史交付物 |

### 细粒度可独立提交切片清单（Slice 1–40）

- **Wave 1（护栏前置，已完成）**：`S1` 固定重构前静态兼容夹具与源码包资源检查 → `S2` 收紧远程/Fleet 目录浏览与路径导入授权 → `S3` 历史复核提示词／解析／`evidence_guard`／评分版本分派 → `S4` 视觉版本外层分派（冻结原 `METHOD_FILES` 与 `deployment_digest` 路径） → `S5` 版本化测量身份与回放比较边界 → `S6` 统一 SQLite 连接策略与版本化迁移入口。
- **Wave 2（拆入口与单端口双工作区，已完成）**：`S7` 抽出健康／采集／基线／停线路由并同步清理 `detector.py` 导出链 → `S8` 抽出 LLM／视觉资产／维护路由 → `S9` 抽出采集数据／回放研究／事件查询路由 → `S10` 建立服务端 profile／能力矩阵与独立 Lab 生命周期 → `S11` 前端统一 URL 深链接与动作级权限消费 → `S12` 重排 `ModelPage`/`SettingsPage` 职责与演示抽屉 → **单端口双工作区收口**：统一默认 `8501` 挂载冻结 `/api/*` 与管理员专属 `/api/lab/*`、顶栏切换、五项产线／六项研发导航、`ApiScope` 隔离及全站去噪。
- **Wave 3（精确去锁与双实例协同）**：`S13` 历史查询服务化（短锁捕获快照身份 + 锁外读取） → `S14` 采集留存与数据集编排独立 I/O 所有权（跨 `station`/`lab` 共享资产锁、维护写屏障联动与 `host_path_endpoint` `lab/` 前缀补齐） → `S15` 分离 `ModelManager` 锁与工作站锁并剥离 Lab 无用模型／视觉目录骨架 → `S16` 生产视觉加载与 Lab 回放统一“预约—准备—核对—提交” → `S17` 拆分 `pipeline.py` 计算、同事务原子留证与复核调度生命周期。
- **Wave 4（存储升级与双库边界）**：`S18` 基于 `events` 建立可重建结构化查询投影（覆盖生产库与 `lab.db`） → `S19` SHA-256 内容寻址图像存储与双格式读取（按各自库目录独立存放、暂不开写） → `S20` 打通含附件清单的导出、快照、归档与新目录恢复（明确生产备份不含 `lab.db` 并阻断共享目录写入） → `S21` 新事件启用图像外置写入 → `S22` 显式离线复制式旧库迁移工具。
- **Wave 5（事实与端侧流式时序预测）**：`S23` 结构化人工判定、处置观察记录与难例入池（直通共享资产层供单端口 Lab 编排） → `S24` 生产侧显式多工况／料号配置与安全基线切换（同步重置时序预测滤波器） → `S25` 版本化实时检测证据流有界接入内核 → `S26` 独立 `src/forecasting/` 端侧恒定内存流式时序预测内核（时间分桶、Kalman/Damped Holt、CUSUM/Page-Hinkley、冻结基座旁挂轻量残差适配与在线保形校准、风险感知 TTD 越限倒计时、`SeriesForecaster` 可选插件协议）、PSI/MMD 分布偏移、人工分歧统计、前端预测带展示与 Lab 滚动回测对比。
- **Wave 6（空间语义与 CBR 核心价值）**：`S27` 纯函数 `SpatialEvidenceExtractor`（能量形态、连通域几何、边缘重影） → `S28` 保分版新视觉证据出口、跨帧空间 IoU 与复核页热力图叠加 → `S29` 新版 Spark 空间语义＋时序预测复核契约与数值核查 guard → `S30` 合格故障案例发布与本机 CBR 检索 → `S31` `DensePatchMemory` 独立实时运行配方 → `S32` 人工发起的记忆库不可变新版本适配与一键回滚。
- **Wave 7（新检测候选与群智交付）**：`S33` 通用几何 ROI 裁剪新配方 → `S34` 分层特征、协方差收缩与鲁棒分位数聚合新视觉候选 → `S35` 跨工位健康摘要与横向差分观测 → `S36` 有界只读取证工具（Agentic RCA） → `S37` 金丝雀分批发布编排 → `S38` 可追溯班次交接简报 → `S39` 完整合规审计证据包导出 → `S40` 隔离副本全链路复现与源码包验收。

---

## 五、重构期工程门禁与验证准则

Slice 1 的静态兼容基线固定于重构前 revision `d1270e66d0ae9e661231ca712791086c862b7e78`：`tests/compatibility_fixtures.py` 保存字面量身份摘要、逐文件摘要、代表性快照与四版提示词输出摘要、最小封存复核输入及评分报告、v1/v2 视觉配方结构、旧版代理回放与 82 个 API 端点／角色授权矩阵；`tests/test_compatibility_baseline.py` 负责重验。夹具不调用当前实现生成期望值，不能通过重算摘要或重新封存来消除失败；后续切片须显式保留历史执行路径或增加版本分派。视觉夹具仅校验结构，脚本化复核与回放均不代表真实推理或现场效果验收。源码包资源由 `tests/test_submission.py` 在 `tmp_path` 核验收集范围及 ZIP 内字节，所有构建输出写入隔离目录。

Slice 2 在独立 `src/path_access.py` 建立 HTTP 路径边界，工位与 Fleet 入口调用；本机任意路径行为保留，远程仅允许数据库旁的 `imports/` 非链接路径。目录浏览仅 admin，导入同时核验祖先链／目录内容或清单媒体；已登记 ID 操作保持可用。`/api/access.paths` 与前端共享边界，Fleet 转发前拒绝缺少受管能力的旧边缘；集中导入和各边缘 imports 相互独立。角色兼容夹具仅将 `/api/local/paths` 的 viewer/operator 期望改为拒绝，其余授权与 `SOURCE_SHA256`、测量／视觉／提示词摘要保持 Slice 1 原值。具体部署目录、错误语义与账号边界见 [远程部署](remote-workstations.md#远程路径边界wave-1--slice-2)，专项回归见 `tests/test_path_access.py`。

Slice 3 由 `src/llm/recipes.py` 显式绑定四个既有提示词身份及测量格式、Schema、解析、警告与评分版本，`src/llm/review_v1.py` 冻结其执行路径。原 `prompt_recipe_sha256()` 及四版输出字节保持不变，新题库另封存 `review_recipe` 完整身份与摘要。`src/review_study.py` 按封存 Schema／评分政策分派至冻结的 `src/review_study_v1.py`，旧输入缺省身份仅按登记的历史摘要解析，不补字段、不重签；未知配方、Schema、组件或评分政策在封存／加载／评估时拒绝，空结果包也不能绕过。研究推理保留原源码清单完整相等检查，新冻结实现加入新题库的源码摘要。空间语义／趋势／CBR 后续增加新配方和实现，不改旧路径。专项测试 `tests/test_review_recipes.py` 覆盖未来格式化／解析／警告／评分变化隔离、旧报告完整字段与摘要、多版本分派及未知版本拒绝；源码包在隔离目录核验新增 Python 文件。详见[复核版本契约](review-evaluation.md#配方与评分版本wave-1--slice-3)。

Slice 4 在 `src/inspection/registry.py` 建立不可变 `VisualMethodSpec` 注册表，显式登记 `padim-resnet18-v1`（配方 Schema 1）和 `frozen-padim-v1`（配方 Schema 2）的解析、方法摘要、文件清单、完整性核验和模型加载入口。目录、修复／回收恢复、传输与部署检查脚本使用外层入口；诊断只列注册身份，不加载模型。目录的 method／mode 按注册信息验证，保留 `catalog.json` v1/v2 及旧固定清单缺省读取，未知方法或 Schema 拒绝，不将目录状态当成加载成功。专项测试 `tests/test_visual_registry.py` 比较新旧加载／预测／worker 消息，覆盖篡改、越界、依赖不匹配及未来方法经目录／修复／回收／传输的完整链路；受控特征不代表检测效果验收。`tests/test_submission.py` 核验新增源码和测试自动进入隔离 ZIP。

**Slice 4 当时的冻结边界（Slice 5 的显式演进见下）**：`tests/compatibility_fixtures.py` 的全部字面量及 `SOURCE_SHA256` 的 18 个文件保持字节不变，包括 `deployment_assets.py`、`runtime.py`、`service.py` 和 `pipeline.py`；原 `METHOD_FILES` 与 `deployment_digest()` 不纳入新注册模块。新 `registry.visual_worker` 可显式传给 `VisionRuntime(..., worker=visual_worker)`，目前仅部署检查脚本使用；生产运行时仍走原 worker／`deployment_assets.py`。Slice 5 完成测量身份解耦后才能切换默认运行路径，不能在此切片提前改写测量身份。新增空间语义、DensePatchMemory、通用 ROI 方法须使用新 method 和独立实现，不修改旧版摘要覆盖文件。具体入口、兼容层及扩展规则见[视觉版本契约](vision-validation.md#视觉版本分派wave-1--slice-4)。

**Slice 5 已实施边界**：`src/monitoring/measurement_identity.py` 显式固定历史 v1 原始摘要 `5db572483a56e393f5e8116475d1797fb68e8b163f6e1b72588b772651cfe63c`，新回放使用 `measurement_version=2`、完整 `measurement_identity` 和配置指纹。执行源码摘要覆盖 `datasets.py`、`config.py`、`quality_gate.py`、`results.py` 与全部 `src/monitoring/*.py`，包括实际从管线抽出的 `measurement.py` 基线图像／灰度／残差／逐帧分析／结果投影逻辑；必需文件缺失拒绝生成，新 monitoring 文件自动纳入。`service.py`、`pipeline.py`、`runtime.py` 仅在独立 `provenance.orchestration` 留存审计摘要，不阻塞测量可比性；后续拆服务与拆锁不得把数值算法放回未纳入身份的编排层。

旧帧投影与描述性评估分别冻结于 `measurement_v1.py`、`evaluation_v1.py`，v1 原样导出、报告与同版比较不补字段、不重签，原评估源码身份保持不变。v2 核验版本／契约／完整清单／文件摘要与聚合摘要／配置指纹；破损身份即使两侧相同也不可比，v1 与 v2 明确拒绝混比。相同完整历史身份的校验不依赖当前文件字节；身份摘要表示内容完整性，不是外部签名。详见[回放测量身份版本](evaluation.md#测量身份版本wave-1--slice-5)。

`compatibility_fixtures.py` 的全部既有字面量原样保留，新增独立静态 `V2_MEASUREMENT_IDENTITY` 及冻结评估文件摘要；仅 `service.py`、`pipeline.py`、`runtime.py` 从历史当前源码逐字节门中显式移出，其原始摘要仍留在历史清单。所有旧回放／报告、视觉配方、提示词与研究报告继续原值核验。生产 `VisionRuntime` 默认改为 `registry.visual_worker`，原 `vision_model.py`、`padim.py`、`alignment.py`、`deployment_assets.py`、`release_deployment.py`、`methods.py` 及其摘要全部冻结；旧 worker 保留为直接线协议兼容对照，新增方法仍需独立注册实现。

专项测试 `tests/test_measurement_identity.py` 覆盖每个执行文件字节变化、必需文件缺失、新文件纳入、编排变更仅改变审计、身份篡改／缺失、跨版本拒绝、代理与外部结果重复回放及重启导出；兼容门逐字段核对旧报告和同版比较，源码包门在隔离目录核验全部测量源文件与新增冻结模块的 ZIP 字节。这些是功能与协议验证，不表示检测／复核效果验收。Slice 6 由下述独立切片实施。

**Slice 6 已实施边界**：`src/sqlite_store.py` 统一工作站短生命周期、单线程归属的连接工厂；`EvidenceStore`、`ModelTasks` 与 `LineControl` 不再各自建表。可写文件库 WAL、10 秒 timeout／busy_timeout、逐连接外键检查、异常回滚和退出关闭共用一处；外部传入 `append/append_many` 的连接仍归调用方事务所有，不提交、不关闭。Fleet 登记库及账号库有独立结构和所有权，不纳入本次工作站 Schema 编号。

`PRAGMA user_version` 的版本 1 纳管事件表／四个索引、模型任务及停线状态，版本 2 纳管命令表／时间索引及历史事件回填。版本 0 的旧库／快照平滑升级，原事件字节与业务记录保留；已有命令表不重建、不用推断反馈覆盖未知结果或人工确认。每步显式 `BEGIN IMMEDIATE`，锁内重验版本，DDL／回填／版本号原子提交；失败保留先前完整版本且无半成品步骤。高版本和非法版本在持久配置前拒绝，支持版本的表字段不匹配同样拒绝。禁止迁移中使用隐式提交的 `executescript`。

在线快照使用只读源与 SQLite backup，恢复脚本仅在独占新目标执行迁移；工作空间恢复核验源后发布迁移副本，未知版本或失败清理新目标，源 SQLite／ZIP 保持原样。归档复制并核验所选会话的事件和命令记录，保留原反馈与确认；当前停线状态／任务和活动命令历史仍保留。会话／工作空间导出版本不因数据库版本登记改变。具体版本职责及离线复制边界见[维护说明](operations.md#sqlite-连接与-schema-版本wave-1--slice-6)。Wave 4 投影／附件写入及离线迁移工具尚未实现。

`tests/test_sqlite_migrations.py` 覆盖连接配置／关闭／线程归属、外部事务回滚、版本 0 纳管及回填幂等、未知高版本原文件保护、逐步失败原子回滚／重试、并发初始化、只读源、活动 WAL 快照、CLI／工作空间恢复、归档反馈保留和失败清理；`tests/test_submission.py` 核验新模块与专项测试进入隔离 ZIP 且字节一致。封存视觉、复核 v1、测量执行源码与静态身份期望保持原样；不包含检测／复核效果、真实断电或硬件验收。

**Slice 7 已实施边界**：`src/api/deps.py` 集中提供 `station`、`path_access`、`remote_config`、`station_id` 和 `control_actor`；均逐请求读取 `request.app.state`，远程配置由 `create_app()` 写入各自应用，工作站与路径访问对象仍由原 lifespan 创建及关闭。模块不保存跨应用的可变依赖，不改变单 `Workstation`、锁、存储或模型执行链路。

`src/api/routers/monitoring.py` 承接健康、受管关闭、运行状态、操作引导、采样、扰动、采集源与图像的 8 个端点；`baseline.py` 承接基线建立／清除／历史的 3 个端点；`line_control.py` 承接模拟停线的 6 个端点。`create_app()` 在前端静态兜底挂载之前注册这些互不重叠的路由，其余领域留待 Slice 8–9。所有路径、方法、请求模型约束、响应与错误语义保留，TrustedHost／本机来源／远程认证的安装顺序、异常处理器与 lifespan 不变。移出的六个 Command 模型在 `src.api.app` 保留原导入路径；只在显式迁移该公共导入契约及其调用方后才删除重导出。

锁定的 FastAPI 0.142.4 使用 `include_router()` 时会在 `app.routes` 保存无 `path`／`methods` 的分组对象。为保持既有扁平路由清单契约，工厂通过公开 `add_api_route()` 逐条注册领域 `APIRouter` 的路径、方法、端点与名称，每个应用生成独立路由对象；本切片路由均无前缀、自定义响应元数据、router dependencies 或生命周期。后续若引入这些配置，须同步扩展注册契约与测试，不能默默丢失配置。

删除未使用的 `src/inspection/detector.py`，同步移除包初始化导入和 `__all__` 中七个旧 detector 符号；相机与扰动导出保留。`tests/test_api_routers.py` 覆盖实际领域挂载、完整静态／动态路由首匹配与前端兜底、middleware 顺序、Command 重导出及验证、并存本机／远程应用的状态／基线／路径／控制操作者隔离、各自关闭生命周期、控制器关闭认证和新进程下 inspection 导入清洁度。`tests/test_submission.py` 在隔离目录核验公共依赖、路由和新增测试的收集及 ZIP 字节，并拒绝包含已删除 detector。原 `API_ROUTES`、静态兼容字面量、封存视觉／复核 v1 及测量执行文件保持不变；验证不涉及真实摄像头、PLC 或模型效果。

**Slice 8 已实施边界**：`src/api/routers/llm.py` 机械承接模型连接、配置、策略、取消、诊断、任务、日志与动态动作的 8 个端点；全部静态 `/api/model/*`（含任务和日志）先于 `/api/model/{action}` 注册，保留管理锁、202 `pending`、任务终态留存及远程 executable 的显式／已保存路径守卫。`vision.py` 承接视觉目录、传输、导入、封存协议导入、修复、卸载预览／卸载、回收恢复和实时连接／停用的 10 个端点；`maintenance.py` 承接路径浏览、存储、两类备份、保留预览、归档、压缩、归档列表／下载、工作站诊断和会话导出的 11 个端点。仍按 Slice 7 的扁平注册方式在前端兜底前挂载，每次请求读取各自应用的依赖；单工作站、锁范围、维护屏障、中间件与 lifespan 不变，余下采集数据／回放研究／事件路由留待 Slice 9。

移出的八个领域请求模型继续在 `src.api.app` 重导出；视觉修复与数据导入共用的 `DatasetImportCommand` 移至 `src/api/commands.py`，同样保留原导入路径，避免路由反向导入工厂。兼容对象和删除条件沿用 Slice 7 的公共导入契约。`tests/test_api.py` 两处 `SparkXClient` monkeypatch 已同步指向实际依赖入口 `src.api.routers.llm`，失败替身仍核验连接证据清除，不保留无效替身。

`tests/fixtures/api_openapi_slice7.json` 在迁移前 revision `0bb7e39703e07140b359fff2f44ceaee43d02b45` 捕获完整本机 OpenAPI 及远程模式仅有的 access 路径差异，期望不由当前路由重算。`tests/test_api_routers.py` 对本机／远程工厂生成的完整 Schema 逐字段全等比较，扩展至六组共 46 个端点的唯一挂载、静态／动态注册顺序、请求验证和模型重导出；并验证并存应用的模型配置／任务／日志、视觉目录／回收／实时停用、导出工位身份／事件与诊断隔离，202 接受到成功／失败／取消及重启终态留存，维护期间三组写请求屏障与成功／失败后的释放。路径、状态码、错误消息和下载响应头保留原值。新增源码与固定 OpenAPI 资源由源码包白名单及 `tests/test_submission.py` 在隔离 ZIP 核验字节，不覆盖历史交付物。既有 `API_ROUTES`、`compatibility_fixtures.py`、封存视觉／复核 v1 及 `EXECUTION_FILES` 测量源码未修改；这些验证不代表真实模型、摄像头、PLC 或效果验收。

**Slice 9 已实施边界**：`src/api/routers/acquisition.py` 承接采集预检／预览图、批次与样本留存／标注／图片／发布、数据集导入／查询／图片及外部质检结果导入／查询的 16 个端点；`datasets_eval.py` 承接跨批次预检／发布、回放准备／导出／历史、离线评估／比较和复核研究导入／查询／盲评卡／评分的 13 个端点；`review.py` 承接会话、待办、事件分页／详情、人工判定与模型复核的 6 个端点，以及原 `lifecycle_events`、`incident_lifecycle` 和 `bundle` 辅助函数。Slice 8 后剩余内联 HTTP 端点共 36 个，其中包含本机 `/api/access`；本次迁出全部 35 个业务端点后，九组 router 共 81 个业务端点，加上本机 access 仍为原 82 个端点。

`app.py` 仅保留应用工厂、lifespan、本机 access、中间件、全局异常处理器、扁平路由注册、静态前端挂载与请求模型公共导入兼容。迁出的七个请求模型及原导入的编排／评分模型继续从 `src.api.app` 重导出，删除条件沿用 Slice 7；领域模块不反向导入工厂。全部迁移模型、端点和生命周期辅助函数经 AST 对比，除 `app` 装饰器改为 `router` 外逻辑一致；保留单 `Workstation`、逐请求依赖、原锁范围、I/O 错误边界、JSON、分页、状态码、响应头及静态优先顺序。此次只建立事件复核、数据资产与离线研究的模块边界，Edge／Lab 能力矩阵与独立生命周期仍待 Slice 10，不提前减锁或限制现有端点。

`tests/test_api_routers.py` 增加工厂无内联业务函数／路由的结构断言，覆盖九组完整路由的唯一挂载、无重复与首匹配无遮蔽；本机／远程完整 OpenAPI 继续与原 `tests/fixtures/api_openapi_slice7.json` 逐字段全等比较，不更新期望。扩充请求模型重导出与非法输入校验、采集／回放／复核写请求的维护屏障，以及远程／本机并存应用的批次／预览、数据集／回放／评估、研究报告与事件判定隔离。检查现有 monkeypatch 后未发现依赖本次迁出符号的旧 `src.api.app` 替身，无需改写；既有替身仍指向实际调用模块。`tests/test_submission.py` 增加三个模块的独立资源清单，并在隔离源码 ZIP 检查收集与字节一致性。`API_ROUTES`、固定 OpenAPI、兼容静态字面量、封存视觉／复核 v1 与 `EXECUTION_FILES` 执行源码保持原样；验证不包含模型效果、真实摄像头或 PLC 验收。

**Slice 10 已实施边界**：`src/api/profiles.py` 定义服务端 `workstation`／`edge`／`lab` 档案和按领域／动作解析的能力矩阵。显式工厂参数优先于 `SPARK_PROFILE`；未配置时保持 `workstation` 的原 82 端点及固定 OpenAPI 全等。`edge` 注册 69 个端点，物理移除整组编排／回放／评估／复核研究路由；`lab` 注册 36 个端点，仅保留离线数据读取／导入、编排、回放／导出／评估、复核研究、事件读取、诊断、健康及控制器关闭等基础入口，不注册相机／视频源切换、软件扰动、实时采样、基线写入、模拟停线与模型运行管理。相同路径仍有只读方法时，禁止写方法返回 405，其余不存在路径返回 404；远程请求仍须先通过认证与授权。Fleet 继续由独立 `create_fleet()` 提供，受管入口不登记 Edge/Lab 数据目录所有权。

本机／远程 `/api/access` 和 `/api/state` 返回权威 `profile` 与 `capabilities`，`/api/health` 返回 `profile`；矩阵按 `capabilities.<router 模块名>.<endpoint 函数名>` 返回布尔值，capture 和 model 动态动作额外展开。值为“该档案物理挂载且当前角色获准”，不代表当前帧／模型已就绪。未登录者全部为 false；本机等同 admin；个人角色逐请求从当前账号解析。控制器专用 shutdown 始终不授予浏览器，仍由私有 token 核验。保留原 82 端点 `permitted()` 布尔值和 `compatibility_fixtures.py` 零改动，operator 可读诊断／引导及执行取景预检、既有日常操作，模型策略和维护写操作仍仅 admin；Lab 新增 `POST /api/replay/step` 授权给 operator／admin。Slice 11 直接消费此矩阵并按动作展示，不再硬编码整页禁用；浏览器 query/header 不参与 profile 选择。

Lab 默认端口 8502、数据库 `data/lab/lab.db`，Workstation／Edge 仍默认 8501、`data/db/drift_monitor.db`。Lab 启动保留空 Monitor 作为独立回放测量容器，但没有采集源、基线、默认帧、模拟停线控制器或实时／模型健康后台线程；读取页面与重启不产生合成监测会话。先 `POST /api/replay` 固定清单，再显式逐次 `POST /api/replay/step` 执行一帧，原回放导出／历史／比较协议保持不变。未建立回放不能执行 step，且无实时 capture 替代入口。

运行目录原子登记 `.spark-profile.json`，绑定 Lab 或产线 runtime 域；不同域禁止共用数据库及其相邻资产目录，核验真实路径并拒绝多硬链接数据库。默认生产目录禁止 Lab 使用，默认 Lab 目录禁止产线使用。旧生产目录可登记纳管；Lab 只接受新空目录或已有 Lab 标记的目录，不通过改名接管未标记的旧数据库。所有权标记保留在运行目录，不属于可移植实验数据或源码包；数据通过原显式导入流程进入 Lab。`app_runtime.py` receipt 与实时控制器核对 profile、数据库、端口及实例；同端口不同档案须先显式 stop，restart 不代替这一步。`workstation.py --profile`、`serve_remote.py --profile` 与 `run.py --profile` 共用档案；远程传输 mode 和产品 profile 分开，远程 Lab 使用 `--mode edge --profile lab`（直接入口为 `serve_remote.py edge --profile lab`）。

`tests/test_profiles.py` 覆盖三档路由／OpenAPI 物理清单、越界请求、伪造浏览器输入、三角色及账号撤销能力变化、Lab 空启动／重启、固定回放／编排／评估／研究评分留存、目录竞态与路径别名、真实受管进程及 CLI profile 冲突。新增模块与专项测试在隔离源码 ZIP 核验收集和字节。固定兼容字面量、OpenAPI、封存视觉／复核 v1 和测量执行源码未修改；此切片不包含前端页面重排、检测／复核效果或真实硬件验收。

**Slice 11 已实施边界**：前端 `AccessContext` 直接消费 `/api/access` 的 profile 与动作能力矩阵，未知能力默认禁用；移除 App 整页权限 fieldset。viewer／operator 保留导航、SectionTabs、引导跳转、查询筛选、分页、趋势与图像查看，只按具体 endpoint 禁用写按钮和表单字段。operator 日常采集、基线、事件复核、手动停线／复位／确认、取景预检、批次留存／标注／发布及回放按服务授权开放；采集源／软件扰动、自动停线策略／故障场景、模型／视觉管理、导入／编排／实验评分及存储维护仍按管理能力限制。Fleet 工位 access 将服务密钥的能力与个人角色取交集，HTTP 授权规则不变。

Fleet 五个顶栏分区和模型页四个子分区同步 hash，支持刷新及前进／后退；受限 Fleet hash 替换为 stations，工位路径前缀不受干扰。模型页显式子分区优先，单独 models 恢复当前工位会话选择或 runtime。复核 event／session 参数与工位草稿隔离保留；Fleet 下工位卡片可返回集中入口，本机移除切换箭头。

workstation 保留原六页；edge 隐藏离线评估与编排，并停止读取不存在的回放列表；lab 默认进入 evaluation，隐藏 monitor／models，设置仅保留离线数据，实时采集、引导及模型／存储维护面板不挂载。Lab 单帧回放调用独立 replay/step，不调用 capture。此切片不删除 workstation 既有面板、不重排模型／设置职责，不包含真实检测、模型复核或硬件效果验收；后续重排仍由 Slice 12 实施。

`test_delivery_ui.py` 补齐模型 hash 刷新与历史导航；`test_fleet_ui.py` 补齐五分区 hash、受限 hash 夹紧、工位模型深链接及 viewer／operator 的只读导航和预检留存操作；新增 `test_profile_ui.py` 检查真实 Edge/Lab 默认路由、能力边界、离线回放以及 1440／390px 面板布局和不存在端点请求。全部截图使用新输出目录，旧截图不代表当前实现；浏览器执行状态须以本次运行结果为准。

本次验证：后端全量 **1079 passed**，前端 build 与 format:check 通过；修正 `ReviewPage.tsx` 嵌套 `<textarea>` 在已有草稿值时的无障碍名称绑定（显式声明 `aria-label`），并在本机真实无头 Chrome 158 下完整跑通 `scripts/test_workstation_ui.py`、`scripts/test_delivery_ui.py --screenshots all`、`scripts/test_fleet_ui.py` 与 `scripts/test_profile_ui.py` 四套独立输出目录浏览器回归（全部 `page_errors: []`），逐张审阅 Workstation／Edge／Lab／Fleet 在 1440px 与 390px 下的内边距、换行、对齐与细粒度禁用状态。

**Slice 12 已实施边界**：`VisionPanel` 从 ModelPage 移入 `#settings/vision`，设置按 guide／capture／vision／data／maintenance 排列；Lab 仍仅挂载 data。视觉侧栏显示当前检测源与参考基线、切换／重载清空基线并暂停监测但保留历史事件的约束，并与基线页双向跳转。旧 `#models/vision`（含 Fleet 工位前缀）以 replaceState 与路由切换转到新入口，保留书签兼容，不增加中转历史项。

ModelPage 仅保留 runtime／deployment／maintenance 三个本地 Spark 复核引擎分区；最近操作记录、模型检查／故障、有界日志留在模型维护诊断，整机 DiagnosticsPanel 与下载诊断包归入 settings/maintenance，与 MaintenancePanel 的快照、受管 ZIP、归档统一收口。独立边缘个人管理员的 RemoteAdminPanel 也只在该设置分区显示，Fleet 集中账号审计入口不变。

基线页保留对照表、趋势／分布、配准、质量门、建立／重置表单、版本列表及原测试选择器，仅将重复完整告警卡换为当前周期状态和监测入口。采集软件扰动与模拟停线反馈使用 `.demo-drawer` 演示／演练抽屉，无扰动／正常反馈默认折叠，启用后展开。监测／基线／设置底部共用运行徽章和可展开“运行与验收边界”；局部纵轴、预热、缺图、错误、质量拒绝及来源提示仍保留原位。

更新 delivery／fleet／profile／operations／visual_live 浏览器脚本覆盖新分区、旧视觉书签、基线往返与整机诊断归属，独立边缘个人账号审计增加双宽度专项检查。此切片只改前端、回归脚本和说明，不改后端 API 清单、授权／锁语义、Wave 1 冻结文件或模型协议，不表示真实视觉／复核效果及硬件验收。

Slice 12 本次检查：`.venv/bin/python -m pytest tests -q` 为 **1079 passed**；前端 build、format:check 和 `git diff --check` 通过。在本机真实无头 Chrome 158 下使用全新独立输出目录完整跑通 `scripts/test_workstation_ui.py`、`scripts/test_delivery_ui.py --screenshots all`、`scripts/test_fleet_ui.py`、`scripts/test_profile_ui.py` 与 `scripts/test_operations_ui.py` 五套浏览器回归（全部 `page_errors: []`），逐张审阅 Workstation／Edge／Lab／Fleet／独立边缘账号在 1440px 与 390px 下的内边距（`>= 12px`）、无横向溢出、换行对齐、演示抽屉折叠态及运行边界折叠态。实时视觉脚本 `scripts/test_visual_live_ui.py` 已同步入口，本机未连接真实摄像头或公开视觉配方目录，不包含真实视觉推理效果验收。

每一个独立 Slice 合入前，必须通过对应门禁：

1. **全量基线门禁（必跑）**：
   - `.venv/bin/python -m pytest tests -q`（Slice 2 当前功能回归 **735 passed**，不代替独立界面视觉门）
   - `npm run build --prefix frontend`
   - `npm run format:check --prefix frontend`
2. **高风险专项门禁**：
   - **身份与源码包门**：涉及配方、提示词、报告或新增静态资源时，必跑 `tests/test_submission.py` 与固定旧摘要兼容夹具测试；完整打包复现在隔离副本执行，不覆盖 `artifacts/submission/` 历史文件。
   - **并发与存储门**：涉及 `Slice 13–22` 时，必须包含线程屏障时序测试、附件与数据库部分失败注入测试及新目录恢复测试。
   - **界面与响应式视觉门**：涉及前端改动时，在全新输出目录运行 `scripts/test_workstation_ui.py`、`scripts/test_delivery_ui.py --screenshots all`（及 Fleet 改动时的 `scripts/test_fleet_ui.py`），逐张审阅桌面与窄屏截图。
   - **真实模型接口门**：修改复核契约（`Slice 29`）后，使用独立模型服务与新输出目录运行 `scripts/validate_local_review.py` 验证工程接口与错误处理，不覆写历史盲测报告。


## 单端口双工作区与界面去噪（当前架构）

本节取代上文 Slice 10–12 中独立 8502 Lab、六页混合导航、data 设置分区与运行边界抽屉的现行描述；上文各切片验证数字均为当时历史记录。

默认 8501 同进程运行 Production 与 Lab。新增 33 个 `/api/lab/*` 接口，根 `/api/*` 的 82 项冻结清单及 OpenAPI 切片保持不变。Production 和 Lab 共享内容寻址的样本／结果与采集资产，独立 Monitor、EvidenceStore、ReviewStudyStore、锁、会话及回放线程；自定义数据库自动派生同级 `<stem>-lab/lab.db`。维护写屏障按路径选实例，并在线程池中等待锁，避免等待 Lab 锁阻塞 HTTP 事件循环。Lab 不启动摄像头、合成预热或模型健康恢复，只运行显式离线回放。

所有 Lab 路径均管理员专属；Fleet access 按个人角色取交集，代理同样拦截 viewer／operator。前端将五项产线导航与六项研发导航分开，使用不可变作用域客户端隔离请求、图片、下载、轮询缓存与草稿。实验基线／事件只读，编排和研究独立成页。

**后续 Wave 3–5 衔接边界（单端口双实例审计结论）**：
1. **共享资产跨实例协同（归入 `S14` / `S20`）**：Production 与 Lab 共享 `datasets/`、`acquisition/`、`inspection-results/`，当前分别持 `station.lock` 与 `lab.lock` 且维护写屏障按路径分派；后续 `S14` 须收口为跨实例共享资产 I/O 锁与修订号，并在执行生产 `workspace-backup` 时跨实例阻断针对共享目录的 Lab 写入（同时明确生产备份不含独立 `lab.db` 与 Lab 独有 `review-studies/`）。
2. **Fleet 主机路径前检覆盖（归入 `S14`）**：`src/path_access.py` 的 `host_path_endpoint()` 目前仅匹配无前缀路径，后续须同步覆盖 `lab/local/paths`、`lab/datasets/import`、`lab/inspection-results/import`、`lab/review-studies/import`，使 Fleet 转发 Lab 主机路径请求前同样核验旧边缘的 `managed_imports` 能力。
3. **Lab 引擎瘦身（归入 `S15`）**：当前 Lab 实例仍复用 `Workstation.__init__` 构造了未启动健康线程的 `ModelManager` 与 `VisionCatalog` 骨架；`S15` 分离模型锁时同步从 Lab 引擎移除这些未用组件。
4. **端侧时序预测隔离（归入 `S26`）**：新增 `src/forecasting/` 独立于 `src/monitoring/*.py` 冻结的 v2 回放测量身份，生产侧负责恒定内存流式递推、冻结基座旁挂轻量残差适配与风险感知 TTD 预警，Lab 侧直接利用共享样本与独立回放通道运行滚动时间起点回测对比。

全站删除装饰副标、说明卡、页脚口号、RuntimeBoundary、重复教学与免责声明，仅保留实际操作、数据、来源状态及异常／特殊状态提示。具体路由与使用流程见 quickstart、workflow 和 ui-design。测试脚本保留显式无头 Chromium 单进程模式供受限 runner 使用，默认使用真实多进程 Chrome。本轮在 macOS arm64／Python 3.12／真实无头 Chrome 158 下完成：后端 1080 项测试、前端 build、format:check 与 git diff --check 通过；六套隔离工作站浏览器流程（监测、采集、样本、编排、评估、上游结果）、delivery／profile／fleet 及 operations 专项全部通过（`page_errors: []`）。1440px／390px 全工作区与分区检查无文档横向溢出、面板文字内边距至少 12px，逐页审阅截图并修正侧栏工位卡片图标左对齐。仅更新 artifacts/delivery-ui 的两张监测图及来源清单，其他检查图留在独立临时目录；无真实模型、摄像头或 PLC 验收，PPT 与提交包未更新。

---

## 六、Wave 3 实施记录（精确去锁、双实例资产协同与管线解耦）

**Slice 13 已实施边界**：新增 `src/api/history.py`（`HistoryContext`、`capture_history()`、`HistoryQueries`、`IncidentNotFoundError`），将事件分页／详情／生命周期、待办汇总、会话列表、基线列表、回放历史／导出／离线评估／双会话比较及流式会话导出统一收口为“短持工作站锁捕获查询身份 + 锁外执行 SQLite／数据集／结果包读取与评估序列化”。`capture_history()` 仅在微秒级临界区内固定 `store`、`session`、`baseline_generation`、`frame_count`、深拷贝 `baseline`／`alert` 快照以及 `datasets`／`results` 引用，释放工作站锁后不再回调 `station.monitor`；修复原 `/api/export` 流式生成器与维护路由直接解引用可变 `station.monitor.store` 的换源竞态。事件生命周期计算优先采用已持久化的 `incident_recovered`／`incident_closed` 终态，未落终态时仅按捕获时刻的会话与告警 episode 判定 `active`／`unresolved`，消除分页循环逐条重取工作站锁的竞争。专项回归 `tests/test_history_queries.py` 通过线程屏障与换源注入证明慢分页／慢回放评估不阻塞实时采样、Monitor 替换不串入旧查询与流式导出、流式提前中断可正常释放连接，以及 404 错误语义与隔离源码包字节保持不变。

**Slice 14 已实施边界**：新增 `src/asset_io.py`（`SharedAssets`、`AssetWriteToken`、`AssetFreezeToken`），在不修改 `src/datasets.py` 与 `src/inspection/results.py` 冻结源码的前提下，为同进程 Production 与 Lab 统一托管共享 `datasets/`、`acquisition/`、`inspection-results/` 的 I/O 互斥锁、修订号与跨实例维护写冻结。采集草稿读写／发布、跨批次编排预检／发布、数据集导入与上游结果导入全部脱离工作站锁；不可变内容寻址数据集／结果读取保持无锁，避免回放采样形成反向锁嵌套。预览留存在工作站锁内短时核验 token、期限、会话与基线代次并登记 `preview_saving` 保护计数，防止落盘期间被换源／重标定／采样使预览静默失效，随后释放工作站锁并在共享资产锁下完成像素写入与单次修订递增。生产 `POST /api/maintenance/workspace-backup` 先冻结共享资产写入再进入维护态，活动共享写入未完成时立即返回 409，备份期间同步阻断 `/api/lab/datasets/import`、`/api/lab/inspection-results/import` 与 `/api/lab/composition/publish`（Lab 私有 `review-studies/` 仍可写）；`src/workspace.py` 明确保留生产 `review-studies/` 并排除独立 `lab.db` 及其私有研究目录。同步扩展 `src/path_access.py::host_path_endpoint()` 单层 `lab/` 前缀识别，确保 Fleet 转发 Lab 四类主机路径请求前核验边缘 `managed_imports` 能力。专项回归见 `tests/test_shared_asset_io.py` 与 `tests/test_path_access.py`。

**Slice 15 已实施边界**：分离生产 `ModelManager.lock`（`M`）与 `Workstation.lock`（`W`），固定单向嵌套顺序 `M → W`，消除复核路由与状态查询原有的 `W → M` 反向加锁死锁风险。新增 `Workstation.request_review()` 与 `ModelManager.review_gate()`，在同一 `M → W` 临界区内原子核验维护状态、会话身份、管理动作与连接新鲜度并提交复核任务；`begin_maintenance()` 同样遵循 `M → W` 核验模型空闲；`GET /api/state`、`operating_workflow()` 与 `workstation_diagnostics()` 在释放 `W` 后读取模型快照、视觉目录与存储统计，`ModelManager.snapshot()` 将运行时发现移出 `M` 临界区。同步精简 Lab 实例骨架（`lab.models = None`、`lab.vision_catalog = None`），不再创建未使用的 `lab.db-model.json` 或 `lab.db-vision-models` 目录，同时保持 `/api/lab/state` 与独立 `--profile lab` 下 `/api/diagnostics` 的稳定禁用态输出。专项回归见 `tests/test_model_locking.py`。

**Slice 16 已实施边界**：新增 `src/api/transitions.py`（`TransitionToken`、`PreparedReplay`、`reserve_transition()`、`prepare_replay()`、`commit_replay()`、`run_vision_transition()`），将生产视觉运行时连接与产线／Lab 数据集回放准备统一为“短锁预约 token → 锁外加载校验与标定 → 短锁核对身份与单事务提交 → 锁外清理旧资源”。`TransitionToken` 绑定唯一预约 ID、`Monitor` 实例身份、会话、基线代次、帧数与状态 `_state_epoch`，失败者释放时绝不清除胜者预约或关闭已生效资源。回放准备在受管目录外的临时 SQLite 中完成全部基线与评估像素校验及标定，仅在核对通过后于真实数据库同一连接事务内同时写入旧会话 `incident_closed` 与新会话 `baseline`，彻底消除失败或中断遗留的幽灵回放／拒绝会话。视觉连接将 `VisionCatalog.record_selection()` 移至运行态提交之后，若配置记录保存或旧子进程清理失败，保留已生效的新运行态并显式返回 409 部分成功告警。专项回归见 `tests/test_workstation_transitions.py`。

**Slice 17 已实施边界**：将 `src/pipeline.py` 解耦为四层职责清晰模块——`src/frame_processing.py`（`prepare_baseline()`、`measure_observation()`、`build_model_snapshot()`，编排既有冻结 `src/monitoring/measurement.py` 数值计算与白名单快照）、`src/frame_evidence.py`（`incident_payload()`、`commit_baseline()`、`commit_observation()`，负责 PNG 编码、单连接同事务事件生命周期＋帧留证及异常回滚）、`src/review_runtime.py`（`execute_review_snapshot()`、`submit_review()`、`poll_review()`、人工评估持久化，运行期动态读取 `REVIEW_POOL.submit` 与 `SparkXClient` 以保留全部测试替身接缝）以及 `src/pipeline.py`（保留 `Monitor`、`ReviewFailure`、`review_snapshot`、`MODEL_LOCK`、`REVIEW_POOL` 与采集源生命周期）。任一编码、生命周期插入或 `frame` 提交失败均完整恢复 `frame_count`、`previous_frame`、`last_frame`、`latest` 与原告警 episode，打断恢复连续计数并清空一致性窗口，不推进回放游标且不触发模拟停线；`V2_MEASUREMENT_IDENTITY` 与全部 Wave 1 冻结源码摘要保持零改动。专项回归见 `tests/test_pipeline_boundaries.py`。

---

## 七、Wave 4 实施记录（查询投影与先读后写图像外置）

**Slice 18 已实施边界**：新增 `src/query_projections.py`，并将 `src/sqlite_store.py` 升级至 `SCHEMA_VERSION = 3`（同步覆盖生产数据库与单端口独立 `lab.db`），在不改写任何既有 `events` 或 `line_commands` 记录字节的前提下，建立并按游标分批回填四张只读派生结构化投影表（`session_projection`、`event_projection`、`incident_projection`、`attachment_references`）及 11 个专用查询索引。`EvidenceStore.append_many()` 在同一连接与事务（外部事务使用嵌套 `SAVEPOINT`，不提前提交或关闭调用方连接）内同步维护增量投影，投影失败连同事件插入原子回滚；`EvidenceStore.rebuild_projections()` 支持幂等全量重建，容忍未知未来事件（`opaque`）、部分字段事件（`partial`）与非对象／损坏 JSON（`invalid`），不补默认正常值且不放宽 S6 历史命令回填校验。`sessions()`、`revision()`、`incident_page()`、`pending_incidents()`、`all_events(..., incident_id=...)`、`retention_preview()` 与视觉资产 `removal_preview` 全面切换至结构化投影查询，移除高频路径中的 `json_extract` 全表扫描、SQL 硬编码中文 `CASE` 与 `HistoryQueries.incidents()` 逐行生命周期回查，视觉版本引用按 `event_id` 去重计数；`archive_sessions()` 在归档库提交前重建投影并在活动库同一 `BEGIN IMMEDIATE` 事务内级联清理已归档会话投影。专项回归见 `tests/test_evidence_projections.py`。

**Slice 19 已实施边界**：新增 `src/evidence_attachments.py`（`AttachmentStore`、`AttachmentReference`、`AttachmentLifecycleLock`、`EvidenceAttachmentError`、`verify_png_bytes()`），按完整数据库文件名隔离派生专属附件目录 `<db.name>-attachments/sha256/<前两位>/<64位摘要>.png`，确保单端口生产库（`drift_monitor.db-attachments`）与独立实验库（`lab.db-attachments`）及同目录多数据库各自持有独立物理文件、不跨库硬链接或回退补读。`EvidenceStore` 的 `event()`、`events()`、`all_events()` 与 `export_session()` 统一支持双格式读取与透明 hydration（同一事件兼容混合内联 base64、`null` 与 v1 `sha256` 附件引用，向前端返回纯字符串或 `null`，无需改动复核页或监测页）；每次读取通过逐级 `O_NOFOLLOW` 目录描述符核验普通文件并严格校验引用字段白名单、版本号、长度、SHA-256 与 PNG 块结构／CRC32。附件缺失、篡改或符号链接统一抛出继承自 `sqlite3.DatabaseError` 的 `EvidenceAttachmentError`（HTTP 503），避免被 `incident_bundle()` 误报为 404，同时 `/api/export` 先写入受管临时文件完成全量校验后再响应；投影重建与事件分页不读取图像字节，采集管线在 `Slice 20` 备份恢复全链路打通前继续保持内联写入。专项回归见 `tests/test_evidence_attachments.py`。

**Slice 20 已实施边界**：全面打通含外置附件闭包的快照、恢复、受管工作空间 ZIP、会话归档、共享摘要引用计数清理与自包含 HTTP 下载，先于 `Slice 21` 外置写入完成验收。`EvidenceStore.backup()` 在按库隔离的附件共享保护下严格从已完成的目标快照枚举引用，校验并复制到 `<snapshot.name>-attachments/` 后原子发布 `manifest.json`（绑定 `database_sha256` 与 `blobs` 清单）；`restore_evidence()` 核验源库、伴随清单与全部 PNG 摘要后复制到 `<destination.name>-attachments/`（有引用缺目录明确拒绝，旧单文件内联备份照常恢复，冲突目标／WAL／附件目录前置拒绝且不误删既有文件）。`backup_workspace()` 采用快照附件副本避免重复打包活动附件，纳入归档及其伴随附件／清单，并继续排除 `lab.db`、Lab 附件与 Lab 私有研究；`restore_workspace()` 在私有 staging 目录同步验证并重绑定主库与附件，同时逐个核验 `archives/` 内所有归档库的附件闭包。`archive_sessions()` 先复制并 `fsync` 校验归档事件、命令、附件及清单后再删除活动会话，仅在活动库事务提交后通过 `prune_unreferenced_blobs()` 获取独占生命周期保护（严格遵循“生命周期锁 → SQLite 事务”单向顺序，等待在途流式导出／快照读取完成），按全部剩余活动事件重新计算引用计数后再回收无引用文件，确保跨会话共用同一 SHA-256 时不误删活动图像。`POST /api/maintenance/backup` 与 `GET /api/maintenance/archives/{archive_id}` 先校验原快照／归档及附件闭包，再生成将引用还原为 inline 并重建投影的临时自包含单文件 SQLite，完整保留 `SQLite format 3` 响应契约与单文件恢复能力。专项回归见 `tests/test_attachment_lifecycle.py`。

**Slice 21 已实施边界**：在 `src/frame_evidence.py`（`encode_png_bytes()`、`incident_payload(..., externalize=True)`、`persist_incident()`）与 `src/pipeline.py::Monitor.capture_incident()` 中正式为新建 `incident` 事件（同时覆盖 `commit_observation()` 自动规则／不可用跃迁与 `operator_bookmark` 手工书签，完整保留 `monitor.capture_incident(..., connection=db)` 测试替身接缝）开启“先落盘内容寻址图像、再同连接提交 SQLite 引用与投影”的持久化顺序，不改动 `src/monitoring/*` 或任何冻结视觉源码，且不原地转换任何既有历史事件。写入链路先获取对应数据库的附件共享保护（严守“生命周期保护 → SQLite 事务”顺序），逐槽位计算原始 PNG 字节 SHA-256，以同分桶独占 `.tmp-*.part` 写入、`flush`、`fsync` 并按不覆盖已有目标的方式发布 `<sha256>.png`（同摘要已存在时强制重验完整字节与 PNG CRC，拒绝使用损坏目标），全部槽位校验就绪后才在 `commit_observation()` 同一连接事务内写入带 `sha256` 引用的 `incident`、`attachment_references` 投影与 `frame`。任一阶段（编码、第二／第三张图落盘、`incident` 插入或后续 `frame` 提交）失败均完整回滚 SQLite 事务与 `Monitor` 帧序号／告警周期，清空一致性窗口、不推进回放游标且不误触发自动停线；DB 回滚后已落盘的内容寻址图像安全保留并在下次重试同一摘要时经校验正常复用；Production 与 Lab 各自写入独立 `<db.name>-attachments/` 目录且绝不跨域补读。专项回归见 `tests/test_externalized_incident_writes.py`。

**Slice 22 已实施边界**：新增显式离线复制式历史图像外置迁移模块 `src/evidence_migration.py` 与 CLI 入口 `scripts/migrate_evidence.py`（`--source` / `--destination`，同时适配历史生产库与 `lab.db`）。工具仅面向已停止写入的源数据库，先把源 DB 与存在的 `-wal` 纯字节复制到私有 staging 中完成读取与恢复，全程不对源路径打开 SQLite 连接、不执行源库 checkpoint、不实例化 `Monitor`、`ModelTasks` 或 `LineControl`，复制前后多次核对源 DB／WAL／SHM 的存在状态、字节数与 SHA-256，确保源文件逐字节不变；前置拒绝已存在目标及伴随路径、路径重叠与符号链接。转换阶段按 ID 分批流式解析 `incident.images`，强制执行内联 base64 的 `decode → encode` 精确规范往返核验（拒绝非规范编码、损坏 base64 或非 PNG 数据，禁止静默规范化或跳过），先写入并校验 `<destination.name>-attachments/` 再更新目标副本 payload，既有外置引用经源附件校验后完整复制，未知／非转换事件原始 payload 字节原样保留。发布前在同文件系统 staging 内完成投影重建与全量等价门禁（逐条比对全部 hydrated 事件、`sessions()` 全量分页、`incident_page()` 各状态／帧号／基线代次／中英文搜索、`pending_incidents()`、`model_tasks`／`line_control`／`line_commands` 原始行及附件闭包），校验通过后原子发布新库与伴随附件目录，失败完整清理未发布目标。专项回归见 `tests/test_evidence_migration.py`。

---

## 八、Wave 5 实施记录（人工／工况事实与端侧流式时序预测）

**Slice 23 已实施边界**：在不修改 `tests/compatibility_fixtures.py` 与 `tests/fixtures/api_openapi_slice7.json` 原始字节的前提下，建立显式增量兼容契约 `tests/wave5_contracts.py` 与无状态路由目录 `src/api/route_catalog.py`，统一 `app.py`、`profiles.py` 与 `fleet.py` 的领域路由注册和能力交集，对历史投影与 Wave 5 增量差集分别执行精确全等比较。新增 `src/human_facts.py`，将 `POST /api/sessions/{session}/incidents/{event_id}/assessment` 扩展为兼容旧请求与 `assessment_version=2` 的四维独立人工事实（`product_verdict`、`drift_verdict`、`disposition_action`、`recovery_observation` 及服务端解析的 `actor`）：纯旧字段请求保留原 v1 存储字节与导出内容，领域读取统一投影未评维度而不把 `false_alarm`/`confirmed_change` 推断为产品 OK/NG；嵌套处置与恢复观察强制要求时区时间并逐项校验帧／事件存在性与基线代次，人工恢复观察不写 `incident_recovered`、不清除告警周期、不复位停线。新增 `src/hard_cases.py`、`src/api/routers/hard_cases.py`（`POST /api/sessions/{session}/incidents/{event_id}/hard-case`，授予 `operator`/`admin`，Lab 保持只读）及 `AcquisitionStore` 的 `IncidentCapturedRecord` 版本分派：按 `(source_session, incident_id, "current")` 确定性定位 500 项上限批次与样本 ID，在 `SharedAssets` 写冻结保护与锁外快照下无损校验并独立复制外置 PNG 或历史内联 base64 原始字节（附件缺失／损坏返回 503，缺少真实／合成来源声明返回 409 `insufficient_origin`），幂等重入仅递增一次共享修订号，资产已发布但完成事件写入失败时保留样本并返回 503 `verification_required` 支持同请求重试补齐，生产归档与附件 GC 不影响已入池样本，并通过 `AcquisitionStore.publish()` 与 `Composition.resolve()` 全链路保留根样本 `lineage` 及软件扰动身份。前端 `ReviewPage.tsx` 升级四维结构化复核表单、历史快照展示与绑定已保存评估／PNG 摘要的难例入池状态栏。专项回归见 `tests/test_human_facts_and_hard_cases.py`。

**Slice 24 已实施边界**：将 `src/sqlite_store.py` 升级至 `SCHEMA_VERSION = 4`（新增 `regimes`、`regime_versions`、`workstation_preferences` 三张表并纳入离线迁移校验），新增生产私有不可变工况参考包模块 `src/regimes.py`（存放于 `<db.name>-regimes/<version_id>/`，不与附件 GC 或共享资产混用）与路由 `src/api/routers/regimes.py`（6 个生产接口，创建仅 `admin`、激活开放 `operator`/`admin`，Lab 无工况入口）。在非冻结编排层保留标定参考全量 PNG 与检测记录（拒绝仅含统计摘要的历史基线直接晋升为工况），保存与激活双端逐项校验全部 10–100 张 PNG 摘要／长度／CRC、质量门、外部／视觉检测记录、v2 测量身份、冻结算法重算统计及受管 `VisionCatalog` 配方绑定。建立统一 `context_epoch` 观测上下文与四阶段 `TransitionToken` 激活协议（短锁预约门禁 → 锁外参考包与视觉模型准备验证 → 短锁核对与单事务原子写入 `regime_changed` 告警终止、新 `baseline`、`regime_activated`、最近选择及 `line_control` 上下文重置 → 锁外旧资源清理）；成功切换同步清空一致性窗口、告警周期、帧历史、预览缓存并重置停线 `streak` 与自动停线开关，同时完整保留既有 `stopped`/`unknown` 停线锁定且重启不把最近选择冒充已激活工况。新增只读确定性标准化特征距离建议 `GET /api/regime-suggestions`（不读相机、不自动切换）；扩展 `src/workspace.py` 受管 ZIP 纳入 `<db.name>-regimes/` 并在新目录恢复时校验登记与参考包引用闭包（单文件 SQLite 恢复明确标识 `assets_missing` 并禁止激活）。前端升级 `BaselinePage.tsx` 与 `MonitorPage.tsx` 显式工况管理及切换栏。专项回归见 `tests/test_regimes.py`。

**Slice 25 已实施边界**：在不修改 `src/inspection/results.py` 与全部 `src/monitoring/*.py` 冻结源码的前提下，新增版本化有界实时上游检测流内核 `src/inspection/live_stream.py`（`kind="external_live_stream"`、`contract="inspection-live-stream-v1"`、归一化像素摘要协议 `spark-frame-bgr640x480-u8-v1`）与路由 `src/api/routers/inspection_stream.py`（5 个生产接口，`GET` 对三角色开放，配置／连接／断开／推送仅 `admin` 及机器服务认证，单次推送上限 64 KiB，Lab 不挂载）。队列采用独立内存锁与本机 `monotonic` 时钟驱动的容量上限（默认 256，满返 429 不丢旧项）、结果 TTL（默认 5 秒，上游时间与重复推送均不延长有效期）、单帧在途等待（默认 1 秒）及 2048 项已完成帧墓碑：支持 TTL 内乱序对齐、同身份同内容幂等、同身份冲突报错（`result_conflict`）、双字段摘要核对（`digest_mismatch`）、重复像素多候选歧义拒绝（`alignment_ambiguous`）、已留证帧迟到拒绝（409 `frame_finalized`）与上下文切换 `stream_epoch` 隔离。生产采样登记在途帧后立即释放工作站锁 `W`，由工作站循环轮询完成原子留证（暂停允许在途帧完成留证），`Monitor.detection()` 与 `measure_observation()` 严禁回退至 `reference_detection()`；不可用结果（`missing`/`timeout`/`error`）保留空判定并打断 `LineControl` 自动停线计数，已保存实时流配置的实例重启保持 `configured_pending_connect` 且不自动生成代理基线。前端升级 `MonitorPage.tsx` 来源条与 `SettingsPage.tsx` 实时质检流面板。专项回归见 `tests/test_live_inspection_stream.py`。

**Slice 26 已实施边界**：在不修改 `src/monitoring/*.py` 与 `src/evaluation.py` 冻结身份字节的前提下，将 `src/sqlite_store.py` 升级至 `SCHEMA_VERSION = 5`（新增 `forecast_backtest_jobs` 任务表及索引），并构建独立 `src/forecasting/` 子包（`contracts.py`、`identity.py`、`bucketing.py`、`kalman.py`、`holt.py`、`changepoints.py`、`adaptation.py`、`conformal.py`、`thresholds.py`、`distribution.py`、`overrides.py`、`plugins.py`、`runtime.py`、`backtesting.py`、`reports.py`）与生产／Lab 路由（`GET /api/forecasting`、`POST /api/forecasting/configure` 及管理员专属 `/api/lab/forecasting/backtests*`、`/api/lab/forecasting/reports/{report_id}`）。生产侧采用捕获时刻固定时间分桶（10／30／60 秒，GET 零推进，迟到回写拒绝，长停机区间 O(1) 压缩，连续 ≥3 空桶自动重置状态）、恒定内存局部线性趋势 Joseph-Kalman 与 Damped Holt 固定组合（`0.5 × Kalman + 0.5 × Holt`）、冻结一步预测残差驱动的双侧 CUSUM + Page-Hinkley 变点线索与有界 MAD 裁剪残差偏差适配、分步长有限样本阶次保形校准（显式区分名义 80% `p10–p90` 与名义 90% `interval90=[p05,p95]`，未满 30 有效桶或 40 成熟残差返回 `warmup` 与 `null` 分位）、双模型斜率显著性约束的线性风险时间范围 TTD（严禁导入或触发 `LineControl`）、绑定基线固定分位边界与中位非零成对核带宽的 PSI／Wasserstein／有偏非负 RBF-MMD² 健康统计、工作站锁外 SQLite 只读快照计算的人工推翻率（真实上游与演示代理／合成扰动分 cohort，重复书签按帧身份去重，冲突判定单列 `conflict_count`），以及服务端白名单单 worker 1 MiB／超时强杀隔离预测插件（超时返回 `unavailable` 绝不静默切换默认预测器）。预测更新仅在 `frame`／`incident` 事务提交后执行，异常写 `forecast_error` 而不把已留证帧标为采集失败；所有基线／工况／换源／视觉／回放上下文切换自动重置预测与偏移窗口。Lab 侧提供独立异步防泄漏滚动时间起点回测（HTTP 202，每实例最多 1 运行 + 1 等待任务，重启未终态标为 `interrupted_after_restart` 不自动重跑，真实时间模式强制带时区 `captured_at`，测试段可选固定种子软件退化而不改动共享源数据，输出 MAE、sMAPE、Pinball q=0.1/0.5/0.9、80%／90% 经验覆盖率、变点延迟／漏检与 CPU 单步耗时并封存于 Lab 私有 `forecast-reports/`）。前端新增专用 `ForecastChart.tsx`、`ForecastBacktestPanel.tsx` 并同步升级 `MonitorPage.tsx`（含历史帧不叠实时预测保护）、`BaselinePage.tsx` 与 `EvaluationPage.tsx`（`#lab/evaluation/forecasting` 子视图）。专项回归见 `tests/test_forecasting.py` 与 `tests/test_forecast_backtests.py`。

---

## 九、Wave 6 实施记录（保分版空间语义证据、Spark CBR 与受控消误报）

**Slice 27–28 已实施边界**：在不修改任何 `src/monitoring/*.py` 与冻结视觉源码（`padim.py`、`methods.py`、`vision_model.py`、`alignment.py`、`release_deployment.py`）字节的前提下，新增 `src/inspection/spatial_evidence.py`（`extract_spatial_evidence()`、`render_heatmap_overlay_png()`、`SpatialIoUTracker`、`SpatialModelTap`、`extract_residual_proxy_spatial()`）。`extract_spatial_evidence()` 纯函数提取背景中位数 `background_p50`、峰均比 `peak_to_median_ratio`、超阈值面积占比 `exceed_area_ratio`、贴近结构轮廓边缘重影占比 `edge_halo_ratio`、Top-3 连通异常簇拓扑（九宫格方位 `grid_cell`、ROI 归属、面积占比、二阶中心矩旋转不变细长度 `elongation`、紧致度 `compactness` 及经相似逆变换还原的 `640×480` 归一化外接框 `bbox_norm`）以及 ResNet18 浅层（`layer1` `ch < 64`）与深层（`layer3` `ch >= 192`）边际马氏距离分层解耦 `layer_decomposition`。`SpatialModelTap` 旁路挂接现有视觉模型，确保 `anomaly_score` 与 `is_ng` 100% 逐位保分不变；`SpatialIoUTracker` 采用 5 帧 `(56, 56)` 恒定内存环形掩码队列计算 `spatial_iou` 与 `centroid_drift_norm`（`persistence_clue` 仅作候选观测线索，换源／基线／工况切换全清，检测失败／超时／落库异常自动打断连续计数）。冻结事件新增第 4 个内容寻址外置 PNG 槽位 `images["heatmap"]`（`640×480` 四通道 BGRA 透明热力图），前端 `ReviewPage.tsx` 与 `ImageCompare.tsx` 支持与缩放／平移 100% 像素同步的热力图叠加与 Top-K 簇框标注开关。专项回归见 `tests/test_spatial_evidence.py`。

**Slice 29–30 已实施边界**：保持原四版 v1 提示词（`CURRENT_PROMPT_SHA256 = '79fe5afe...'`）、`src/llm/review_v1.py` 与 `src/review_study_v1.py` 100% 原样不动，新增 `src/llm/review_v2.py` 并在 `src/llm/recipes.py` 注册生产复核配方 `spark-spatial-cbr-v2`（`PRODUCTION_PROMPT_SHA256`）：将确定性规则指标与阈值核对作为只读既定事实，联合输入 `spatial_evidence`、流式时序预测摘要（序列斜率、变点、越限倒计时 TTD、分布偏移）与本机 CBR 相似历史案例，输出新增可选 `disambiguation_summary` 与 `referenced_case_ids`，并升级 `evidence_warnings` v2 拦截无空间证据支撑的跨帧重叠断言、未覆盖固定污染／边缘重影竞争解释、空 TTD 越限告警断言、预热期分布偏移引用以及幻觉 `case_id` 引用（保留原始回答不改写，冻结事件 `snapshot` 字节零改动）。同步将 `src/sqlite_store.py` 升级至 `SCHEMA_VERSION = 6`（新增 `fault_cases` 表及索引并纳入离线迁移逐行等价门禁），新增 `src/fault_cases.py` 与 `src/api/routers/fault_cases.py`（`POST /api/sessions/{session}/incidents/{event_id}/fault-case` 授予 `operator`/`admin`，`GET /api/fault-cases` 对三角色开放，Lab 只读）：强制要求最新 v2 结构化结论确认为 `confirmed_change`、明确漂移或产品 NG、记录非 `none` 有效处置动作且经 `incident_recovered` 或人工观察确认已恢复后方可原子入库并写 `fault_case_published` 审计事件；14 维掩码特征指纹检索严格隔离 `real` 与 `synthetic` 来源域并排除自身事件。前端 `ReviewPage.tsx` 展示多源消歧结论、本机相似故障案例卡片及一键沉淀故障案例栏。专项回归见 `tests/test_review_v2_and_cbr.py`。

**Slice 31–32 已实施边界**：新增 `src/inspection/patch_memory_visual.py`（`PatchMemoryRecipe` `schema_version=3`、`DensePatchVisionModel`、`export_patch_memory_asset()`）并在 `src/inspection/registry.py` 正式注册 `dense-patch-memory-v1` 独立实时视觉方法，完整复用并强校验 `DensePatchMemory`（`<= 4096` 块、`<= 2 MiB` 未压缩 NPZ、官方 ResNet18 权重摘要、可选姿态对齐与 ROI 掩码），支持 `VisionCatalog` 登记／修复／回收／恢复、Fleet 配方包传输及实时子进程热力图与分层空间证据输出。在此基础上落地管理员专属受控免重训消误报接口 `src/api/routers/vision_adaptation.py`（`POST /api/vision/models/{model_id}/adapt-preview`、`adapt-apply`、`rollback`）：严格限定最新人工结论为 `outcome="false_alarm"` 且 `product_verdict="ok"` 并核验冻结原图 SHA-256（拒绝真实缺陷或未评样本污染正常记忆库，过期评估或失效预览令牌返回 409），贪心多样性筛选高残差正常块并控制合并后总块数 `<= 4096`；`adapt-apply` 始终导出全新不可变资产目录登记至 `VisionCatalog`（记录 `parent_model_id`、`adaptation` 摘要与 `vision_memory_adapted` 事件，原父版本目录逐字节不变且不静默热切换运行态），`VisionPanel.tsx` 提供影响预览、生成新候选版本与一键回滚至适配前父版本操作。专项回归见 `tests/test_patch_memory_and_adaptation.py`。

---

## 十、Wave 7 实施记录（分层收缩视觉新配方、跨工位差分、金丝雀编排与合规交付）

**Slice 33–34 已实施边界**：保持原 v1（`padim-resnet18-v1`）、v2（`frozen-padim-v1`）与 v3（`dense-patch-memory-v1`）配方及冻结视觉源码零改动，新增 `src/inspection/advanced_visual.py`（`GeometricRoiSpec`、`StratifiedResNetFeatures`、`ShrinkagePaDiM`、`StratifiedVisualRecipe` `schema_version=4`、`StratifiedShrinkageVisionModel`、`fit_and_export_stratified_visual_asset()`）并在 `src/inspection/registry.py` 注册第 4 项视觉方法 `stratified-shrinkage-padim-v1`（支持 `raw`、`aligned`、`roi_crop`、`aligned_roi_crop` 四种模式）。支持在 `640×480` 原生传感器分辨率上按可配置矩形或任意多边形几何 ROI 裁剪后再缩放至 `224×224`，消除整图压缩对微小焊点／划痕细节的抹平，并在输出 `spatial_evidence` 与外置 `heatmap` PNG 时精确逆映射回 `640×480` 全画幅坐标；采用固定种子按 ResNet18 `layer1`（24）、`layer2`（36）、`layer3`（40）分层确定性抽取 100 维特征通道，结合 OAS 自动轨迹收缩或固定对角协方差收缩、可选局部亮度对齐（`roi_luma`／`clahe_luma`）与通道 L2 归一化，以及 `p995`／`topk_mean` 鲁棒聚合替代脆弱单像素 `max()`；生产加载强制校验 `software` 依赖版本与 100 通道统计维度，拟合与独立校准集严格隔离。专项回归见 `tests/test_advanced_visual_and_roi.py`。

**Slice 35 & 37 已实施边界**：在集中运维台新增只读跨工位横向差分诊断模块 `src/fleet_diagnostics.py`（`GET /api/fleet/diagnostics`，对 `viewer`/`operator`/`admin` 开放）：并发探测各已启用边缘 `/api/state` 与 `/api/forecasting` 并逐次核对 `X-Spark-Station-Id` 与协议版本，严格将离线／未建基线工位排除在正常分母之外且严格隔离真实采集／回放组与合成演示组，确定性输出单工位局部成像／运行异常、单工位检出／推翻率孤立偏移与多工位物理成像稳定下 NG 率／PSI 同步抬升等候选排查线索（明确声明不替代物理根因真值）。新增管理员专属金丝雀分批灰度发布编排模块 `src/fleet_canary.py`（`/api/fleet/canary` 创建／列表／`evaluate`／`advance`／`abort`／`rollback`）：将官方 Spark 模型切换与视觉配方分发拆分为“单机金丝雀试跑 → 任务终态＋在线健康＋推翻率门禁核验 → 显式推进后续批次”；遇任务失败、`unknown` 反馈、离线、采集／视觉／产线异常或推翻率超限立即熔断阻塞后续批次（`halted_attention`），网关重启将未终态编排转为 `paused_interrupted` 且绝不自动重发变更，一键回滚严格跳过仍有在途或 `unknown` 待核对任务的工位。前端升级 `FleetPage.tsx` 横向差分诊断面板与 `FleetModelPanel.tsx` 金丝雀编排工作流。专项回归见 `tests/test_fleet_differential_and_canary.py`。

**Slice 36、38 & 39 已实施边界**：建立显式增量契约 `tests/wave7_contracts.py` 并新增三组只读生产／边缘路由（Lab 保持零新增）：（1）有界本地只读取证 `src/llm/rca_tools.py` 与 `src/api/routers/rca_tools.py`（`GET /api/sessions/{session}/incidents/{event_id}/rca-tools`），白名单限定近期指标趋势聚合、同源 CBR 案例检索、近期基线／工况／记忆库变更与控制命令上下文核查、邻近工位只读摘要接口以及预留可插拔紧凑多模态裁剪看图协议 `MultimodalCropInspector`（未挂载外部多模态运行时显式返回 `unavailable`），拒绝任何越权工具名并在 `submit_review` 旁路记录 `rca_tools` 取证轨迹而不改动 `spark-spatial-cbr-v2` 冻结提示词字节；（2）可追溯班次交接简报 `src/shift_briefing.py` 与 `src/api/routers/shift_briefing.py`（`GET /api/shift-briefing`），在工作站锁外按基线代次、漂移类别、主空间格与真实／合成来源域自动聚类根因周期（绝不跨基线重建或工况切换合并），汇总复核结论、处置动作、难例／CBR 沉淀、模拟控制事件与待交接清单并输出规范 `briefing_sha256`；（3）标准化合规质量审计证据包 `src/compliance_audit.py` 与 `src/api/routers/compliance_audit.py`（`GET /api/sessions/{session}/audit-package`，支持整会话或单事件过滤），无损打包并逐字节校验冻结原图／基线／前一帧／热力图 PNG、事件账本、人工复核与确认签名、视觉目录派生谱系与模型摘要、模拟停线反馈链及 `audit-manifest.json` 完整性清单（生成端与独立 `verify_compliance_audit_package()` 双重防篡改核验）。前端升级 `ReviewPage.tsx`、`MaintenancePanel.tsx` 与 `SettingsPage.tsx`；按本轮范围约定暂不重新生成 `artifacts/submission/` 源码压缩包，同步更新 `tests/test_submission.py` 资源门禁清单。专项回归见 `tests/test_rca_briefing_and_compliance.py`。

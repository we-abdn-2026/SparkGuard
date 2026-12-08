<div align="center">

# Spark Guard

**Edge-First Industrial Vision Observability, Spatial-Semantic Root-Cause Copilot & Fleet Operations Workbench**

面向工业视觉质检产线的端侧可观测性（Vision AIOps）、空间语义复核与多工位归因平台

[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg)](requirements.txt)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLite-009688.svg)](src/api/app.py)
[![React](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TypeScript-61DAFB.svg)](frontend/package.json)
[![Edge](https://img.shields.io/badge/Deployment-Local--First%20%2F%20Air--Gapped-FF8A3D.svg)](docs/quickstart.md)

[快速开始](#快速开始) · [核心能力](#核心能力) · [系统架构](#系统架构) · [工作区与多工位](#单端口双工作区与多工位) · [安全与验证边界](#工程原则与边界) · [文档导航](#文档导航)

</div>

---

![Spark Guard 重构版监测工作台：端侧 Spark-X2.5-4B 实时就绪、多工况切换、分栏标签页与基线对照](docs/assets/workbench-monitor.png)

> 上图在本地真实启动 `Spark-X2.5-4B-Q4_K_M`（`Ollama 0.40.2`，实占 `2.6 GiB` 显存）并运行满载合成 PCB 演示（`scripts/showcase_demo.py`）下采集；默认仍支持无模型／无摄像头一键冷启动。另提供[事件复核与空间语义界面](docs/assets/workbench-review.png)、无模型隔离回归的[监测工作台桌面](artifacts/delivery-ui/monitor.png)／[窄屏界面](artifacts/delivery-ui/monitor-mobile.png)与[浏览器采集清单](artifacts/delivery-ui/report.json)。

---

## 为什么做 Spark Guard？

工业视觉产线长期存在一块高价值空白带：**商业 AOI 设备是黑盒，镜头积灰、光源衰减、工装微漂移和换料波动往往在酿成批量误报／漏检后才被发现；而云端 MLOps 又无法直接部署在弱网或离线工控机上。**

Spark Guard 不替代主检 AOI，而是作为旁路端侧底座卡在「上游质检流」与「质量工程团队」之间：

- **上游质检的独立健康黑匣子（Vision AIOps）** — 在无实时真值标签的产线现场，通过恒定内存流式时序预测、分布偏移（PSI / Wasserstein / RBF-MMD²）与人工推翻率，在跌破硬阈值之前提前预警慢性退化。
- **打通视觉到语言模型的“信息断崖”** — 不把整张图硬塞进高算力多模态大模型，而是通过确定性毫秒级**空间语义编码器**提取热力图拓扑、浅深层解耦与跨帧 `spatial_iou`，配合本机**故障案例记忆库（CBR）**与白名单只读取证工具，让纯文本端侧小模型（Spark-X2.5 1.7B / 4B）输出可核验的竞争根因假设。
- **人工复核驱动的自愈与审计闭环** — 从四维结构化人工判定出发，一键沉淀难例池、写入故障记忆库、对已确认误报发起免重训不可变记忆库修补（带影响预览与一键回滚），并生成班次交接简报与 SHA-256 合规审计证据包。

---

## 核心能力

### 1. 端侧可观测性与流式时序预测（Vision AIOps）
- **多维成像与检测监测**：实时跟踪清晰度、亮度、对比度、曝光、噪声、相位相关位移与上游检测分数；支持基线质量门、异常周期去重与连续恢复。
- **恒定内存端侧流式时序预测（`src/forecasting/`）**：固定时间分桶（自动处理停机 `gap`）+ Joseph-Kalman 与阻尼 Holt 组合递推 + CUSUM / Page-Hinkley 变点检测 + 有界 MAD 裁剪残差适配 + 分步长有限样本保形校准（80% `p10–p90` 与 90% 置信带）+ **风险感知越限倒计时（TTD）**，并预留独立子进程时序插件接口。
- **无真值健康 KPI 与多工况切换**：实时计算固定基线分位边界下的 PSI / Wasserstein / RBF-MMD² 分布偏移与按来源分 cohort 的人工推翻率；支持多料号／多工况不可变参考包与四阶段安全切换（自动重置滑窗、预测器与停线计数）。
- **有界实时上游检测流**：支持 `inspection-live-stream-v1` 协议按帧号／像素摘要对齐上游质检结果，具备容量上限、TTL、乱序匹配、冲突／歧义拒绝与不可用保留。

### 2. 端侧视觉检测、空间语义证据与免重训消误报
- **多代视觉检测配方注册表与几何 ROI 绘制**：支持原始 PaDiM（v1）、封存部署适配（v2）、稠密局部记忆库 `dense-patch-memory-v1`（v3）与分层协方差收缩／多边形 ROI 原生裁剪 `stratified-shrinkage-padim-v1`（v4），全部独立子进程隔离、单帧在途与超时保护；视觉设置页内置交互式 `640×480` 矩形／多边形 ROI 绘制器，可实时校验并导出 `roi-spec.json`。
- **保分版空间特征语义提取**：在不改变原检测分数与阈值的前提下，提取背景中位数、峰均比、Top-K 连通域方位与细长度、轮廓边缘重影比（`edge_halo_ratio`）、浅深层语义解耦及跨帧 `spatial_iou`，同步外置保存轻量热力图 PNG 供复核页叠加。
- **免重训在线误报消除**：管理员可针对人工确认 `false_alarm + ok` 的冻结原图发起受控记忆库修补，经影响预览后生成带 `parent_model_id` 的全新不可变视觉资产版本，支持一键回滚，严禁原地改写父版本。

### 3. 本地 Spark 深度复核、工位故障记忆（CBR）与有界取证
- **本地模型全生命周期管理**：统一管理官方 **Spark-X2.5-1.7B / 4B Q4_K_M**（Ollama 本机推理，4096 上下文）的断点续传校验、受管启停、真实推理验证切换门、有界策略与日志轮转。
- **空间 × 时序 × 历史经验联合消歧（`spark-spatial-cbr-v2`）**：将确定性规则指标、空间语义、时序趋势／TTD、本机 `fault_cases` 相似历史故障案例与操作员现场记录送入 Spark，并由 `evidence_guard` 逐项核查引用数值真实性。
- **白名单只读取证（Agentic RCA）**：支持有界本地只读取证（近期指标趋势、同源 CBR 案例、基线／工况／模型／控制变更上下文、邻近工位只读摘要及可插拔多模态裁剪接口），绝不越权执行写操作。

### 4. 多工位运维、模拟停线与企业级合规交付
- **模拟产线控制（先留证后执行）**：默认关闭，基于连续有效帧触发，停线锁定且须人工复位；支持延迟／拒绝／超时／断连故障演练，命令历史游标分页与人工状态确认。
- **Fleet 集中网关与横向归因**：个人账号 RBAC 与不可篡改操作审计、跨工位异常待办、视觉配方校验分发、**跨工位横向差分诊断**（区分单机硬件漂移 vs 整线来料／环境变异），以及带健康／推翻率门禁与异常熔断的**金丝雀分批发布编排**。
- **存储工程与合规审计包**：SQLite WAL + 版本化 Schema 迁移 + 可重建查询投影 + SHA-256 内容寻址外置图像附件 + 离线复制迁移工具；一键导出**班次质量与维护交接简报（`briefing_sha256`）**与带双重 SHA-256 核验的**合规质量审计证据 ZIP**。

---

## 系统架构

```mermaid
flowchart TB
    IN["工业相机 / 视频流 / 外部 AOI 实时流 / 离线数据集"] --> EDGE

    subgraph EDGE["单端口边缘工位（默认 8501 · FastAPI + React 同源托管）"]
        direction TB
        subgraph PROD["产线监测工作区（/api/* · 独立锁与生产库）"]
            P1["视觉探针与空间语义编码<br/>(OpenCV / PaDiM v1-v4 / DensePatchMemory)"]
            P2["流式时序预测与健康可观测<br/>(Kalman+Holt / 保形带 / TTD / PSI-MMD / 多工况)"]
            P3["本地 Spark v2 复核副驾驶<br/>(空间+时序+CBR 记忆库+只读 RCA+EvidenceGuard)"]
            P4["四维人工复核 / 免重训消误报 / 模拟停线"]
            P1 --> P2
            P1 --> P3
            P2 --> P3
            P3 --> P4
        end

        subgraph LAB["研发实验台工作区（/api/lab/* · 管理员专属 · 独立库与线程）"]
            L1["跨批次防泄漏编排 & 固定清单回放"]
            L2["离线评估 A/B 对比 & 时序滚动回测"]
            L3["复核盲评研究 & 人工配对评分"]
        end

        ASSETS[("共享内容寻址资产层<br/>Datasets / Acquisition / Hard-Cases")]
        PROD -. "难例入池 / 采集发布" .-> ASSETS
        ASSETS -. "编排 / 回放 / 回测" .-> LAB
    end

    PROD --> AUDIT["班次交接简报 & SHA-256 合规审计证据包"]
    PROD --> FLEET["Fleet 集中运维网关<br/>(多工位总览 / 横向差分归因 / 金丝雀发布 / RBAC 审计)"]
```

---

## 单端口双工作区与多工位

| 形态 | 访问入口 | 存储与隔离 | 面向角色与职责 |
| --- | --- | --- | --- |
| **产线监测（Production）** | `http://127.0.0.1:8501`（`/api/*`） | `data/db/drift_monitor.db`、独立锁、实时采集与模型健康线程 | 产线操作员、质量复核员、视觉调试工程师：监测、复核、工况、模型、维护（5 项产线导航） |
| **研发实验台（Lab）** | 同端口 `8501` 顶栏切换（`/api/lab/*`） | `data/lab/lab.db`、独立锁与回放线程、不打开相机或模型恢复 | 管理员／算法与质量工程师：样本回放、防泄漏编排、离线评估、时序滚动回测、盲评研究（6 项研发导航） |
| **多工位集中网关（Fleet）** | 独立认证服务（如 `http://127.0.0.1:8505`） | 独立 `fleet.sqlite` 登记与账号审计库，逐请求校验工位身份 | 车间主管、运维管理员：工位总览、集中待办、横向差分诊断、模型维护与金丝雀发布 |

---

## 快速开始

### 环境要求

- **Python 3.12**
- **Node.js 22.12+**（仅首次构建前端需要，构建后由 FastAPI 同源托管）
- *(可选)* PyTorch（仅本地视觉模型推理需要，见 `requirements-vision.txt`）与 Ollama（仅本地 Spark 复核需要）

### 1. 一键准备依赖与构建前端

```sh
python scripts/prepare_workstation.py --check
python scripts/prepare_workstation.py
```

### 2. 启动受管后台工作台

```sh
# macOS / Linux
.venv/bin/python scripts/workstation.py start

# Windows PowerShell
.venv\Scripts\python.exe scripts/workstation.py start
```

打开 **http://127.0.0.1:8501**：
- 默认进入合成 PCB 演示，可立即体验实时监测、基线质量门、时序预测、四维人工复核、难例入池与模拟停线；
- 本机管理员可在顶栏一键切换至 **「研发实验台」** 进行样本编排、固定回放评估与时序滚动回测；
- 同一入口支持 `status`、`restart` 与 `stop`（端口占用时明确失败，不接管未知进程）。

> 离线环境准备、前台开发调试（`python run.py`）与自定义隔离数据库参数见[安装与日常启动](docs/quickstart.md)。

### 3. 一键满载合成演示环境（无需真实工位数据）

如果想在没有现场相机与真实缺陷样本的情况下，一次性完整体验多工况切换、满窗时序预测扇形带（`p10–p90`）、`PSI / Wasserstein / RBF-MMD²` 偏移表、热力图与空间语义复核、CBR 相似故障匹配、只读 Agentic RCA、班次交接简报、合规审计 ZIP 以及 Lab 滚动回测报告，可启动独立隔离演示入口（默认端口 `8506`，不触碰日常 `data/db` 与 `data/lab`）：

```sh
.venv/bin/python scripts/showcase_demo.py --reset
```

启动后访问 **http://127.0.0.1:8506**（数据均显式标注为 `synthetic` 演示）。

### 4. 本机快速体验多工位 Fleet

无需第二台机器或容器，在本机一键拉起双工位 + 集中运维入口：

```sh
.venv/bin/python scripts/fleet_demo.py prepare
.venv/bin/python scripts/fleet_demo.py start
```

使用个人管理员账号访问 **http://127.0.0.1:8505**，详情见[多工位与远程部署](docs/remote-workstations.md#本机双工位演示)。

---

## 工程原则与边界

Spark Guard 坚持**“显式事实、不造假、不越权”**的工业级工程底线：

1. **旁路观测与模拟控制边界**：当前仅注册软件模拟产线适配器，未接入实际 PLC，不自动放行或剔除产品。
2. **模型与预测严禁触发控制**：Spark 语言模型只提供原因假设与核验建议；时序预测与 TTD 越限倒计时仅用于预警与复核上下文，物理隔离于控制链路，绝不触发停线命令。
3. **保留失败、冲突与证据不足**：推理失败、超时、上游缺失、样本预热不足或证据冲突均显式留存，绝不回退为默认正常结果或补造指标。
4. **严格区分来源域与验证边界**：合成扰动、公开图像数据集（VisA / MVTec AD 2 / AeBAD）与真实工位采集严格标识并隔离分母，不以公开数据或软件退化实验替代现场效果验收。

---

## 开发与验证

```sh
# 后端单元测试与兼容基线回归
.venv/bin/python -m pytest tests -q

# 前端生产构建与格式检查
npm run build --prefix frontend
npm run format:check --prefix frontend

# 独立隔离浏览器回归（需本机 Chrome，不触碰日常数据库与模型服务）
.venv/bin/python scripts/test_delivery_ui.py --output artifacts/ui-check

# 四路复核消融与端侧硬件遥测基准（需已准备本地 Spark 模型）
.venv/bin/python scripts/run_finals_benchmark.py --help
```

---

## 文档导航

| 主题 | 文档 |
| --- | --- |
| **上手与运维** | [安装、后台启停与离线准备](docs/quickstart.md) · [操作手册](docs/workflow.md) · [证据、备份与迁移维护](docs/operations.md) |
| **采集与数据** | [取景预检与留存](docs/acquisition.md) · [固定样本回放](docs/datasets.md) · [跨批次防泄漏编排](docs/composition.md) |
| **视觉与监测** | [基线与告警机制](docs/reliability.md) · [上游质检结果接入](docs/inspection-results.md) · [PaDiM 视觉检测](docs/visual-detector.md) · [视觉版本契约](docs/vision-validation.md) |
| **模型与多工位** | [本地 Spark 模型部署](docs/deployment.md) · [模拟产线控制](docs/line-control.md) · [多工位与远程部署](docs/remote-workstations.md) |
| **研发与架构** | [V2 架构演进与重构蓝图](docs/optimization.md) · [开发计划](ROADMAP.md) · [公开数据实验](docs/public-data.md) · [视觉研发验收](docs/vision-acceptance.md) · [回放评估](docs/evaluation.md) · [复核研究](docs/review-evaluation.md) |
| **工程治理** | [验证记录](docs/verification.md) · [长测范围](docs/soak.md) · [界面设计说明](docs/ui-design.md) · [仓库约定](docs/repository.md) · [第三方组件与许可](docs/third_party.md) |

---

## 许可证

Spark Guard 项目源码采用 [Apache License 2.0](LICENSE)。上游模型权重、公开数据集与第三方依赖分别遵循各自原始许可，详情见[第三方说明](docs/third_party.md)。

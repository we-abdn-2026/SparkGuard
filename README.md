<div align="center">

# ⚡ Spark Guard

**Edge-First Industrial Vision Observability, Spatial-Semantic Root-Cause Copilot & Fleet Operations Workbench**

面向工业视觉质检产线的端侧可观测性（Vision AIOps）、空间语义复核与多工位运维平台

[![License](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg?style=flat-square&logo=python&logoColor=white)](requirements.txt)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLite-059669.svg?style=flat-square&logo=fastapi&logoColor=white)](src/api/app.py)
[![React](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TypeScript-0284C7.svg?style=flat-square&logo=react&logoColor=white)](frontend/package.json)
[![Edge](https://img.shields.io/badge/Deploy-Local--First%20%2F%20Air--Gapped-F97316.svg?style=flat-square)](docs/quickstart.md)

[快速开始](#-快速开始) · [核心能力](#-核心能力) · [公开数据实测](#-公开数据与端侧实测) · [系统架构](#-系统架构) · [双工作区与多工位](#-单端口双工作区与多工位) · [工程边界](#-工程原则与安全边界) · [文档导航](#-文档导航)

</div>

---

<p align="center">
  <img src="docs/assets/workbench-monitor.png" alt="Spark Guard 监测工作台：端侧 Spark-X2.5-4B 实时就绪、多工况切换、分栏标签页与基线对照" width="100%" />
</p>

> 上图在本地真实启动 `Spark-X2.5-4B-Q4_K_M`（`Ollama 0.40.2`，实占 `2.6 GiB` 显存）并运行满载合成 PCB 演示（`scripts/showcase_demo.py`）下采集；默认仍支持**无模型／无摄像头**一键冷启动。

<details>
<summary>📷 查看更多界面截图（事件复核与空间语义 / 无模型隔离回归桌面与窄屏图）</summary>

<br/>

**事件复核与空间语义界面（热力图叠加、Top 簇框标注、空间语义证据、四维人工裁决与端侧 Spark-4B 归因）**

![Spark Guard 事件复核工作台](docs/assets/workbench-review.png)

- 无模型隔离回归证据：[监测工作台桌面图](artifacts/delivery-ui/monitor.png) · [390px 窄屏监测图](artifacts/delivery-ui/monitor-mobile.png) · [浏览器回归与前端摘要清单](artifacts/delivery-ui/report.json)

</details>

---

## 🎯 为什么做 Spark Guard？

工业视觉产线长期存在一块高价值空白带：**商业 AOI 设备通常是黑盒，镜头积灰、光源慢衰减、工装微漂移和换料波动往往在酿成批量误报／漏检后才被发现；而云端 MLOps 又难以直接部署在弱网或离线工控机上。**

Spark Guard 不替代主检 AOI，而是作为轻量端侧旁路底座卡在「上游质检流」与「质量工程团队」之间：

| 痛点 | Spark Guard 的解法 |
| --- | --- |
| **无实时真值标签，慢性退化发现晚** | 恒定内存流式时序预测（Kalman + Damped Holt + 分步长保形置信带 + TTD）与无真值分布偏移（PSI / Wasserstein / RBF-MMD²）、人工推翻率，在跌破硬阈值前预警。 |
| **视觉热力图到端侧小模型的“信息断崖”** | 无需高算力多模态大模型，通过毫秒级确定性**空间语义编码器**提取拓扑簇、边缘重影比与浅深层解耦，结合本机**故障记忆库（CBR）**与只读 RCA，让纯文本端侧小模型（Spark-X2.5 1.7B / 4B）输出可核验的竞争根因假设。 |
| **人工复核数据流失，误报治理成本高** | 从四维结构化人工判定出发，一键入库难例池、沉淀 CBR 故障案例、发起**免重训不可变记忆库误报消除**（带影响预览与一键回滚），并导出班次交接简报与 SHA-256 合规审计证据包。 |

---

## ✨ 核心能力

<table>
<tr>
<td width="50%" valign="top">

### 1. 端侧可观测与流式时序预测（Vision AIOps）
- **多维成像与质检监测**：实时跟踪清晰度、亮度、对比度、曝光、噪声、相位相关位移与上游检测分数，内置基线质量门与异常周期去重恢复。
- **恒定内存流式预测（`src/forecasting/`）**：固定时间分桶（自动处理停机 `gap`）+ Joseph-Kalman／阻尼 Holt 组合 + CUSUM / Page-Hinkley 变点检测 + 有界残差适配 + 分步长保形校准（80% `p10–p90` / 90% 置信带）+ **越限倒计时（TTD）**。
- **多工况与有界上游流**：支持不可变多料号工况四阶段安全切换、固定分位边界 PSI / Wasserstein / RBF-MMD² 偏移统计，以及 `inspection-live-stream-v1` 有界上游实时结果对齐。

</td>
<td width="50%" valign="top">

### 2. 端侧视觉检测、空间语义与免重训消误报
- **四代视觉配方注册表**：支持原始 PaDiM（v1）、封存部署适配（v2）、稠密局部记忆库 `dense-patch-memory-v1`（v3）与分层协方差收缩／原生几何裁剪 `stratified-shrinkage-padim-v1`（v4），全部独立子进程隔离与超时保护。
- **交互式 `640×480` 几何 ROI 绘制器**：视觉设置页内置矩形／多边形画布绘制与实时协议校验，一键导出 `roi-spec.json` 供 v4 配方使用。
- **保分空间语义与免重训消误报**：旁路提取峰均比、Top-K 簇方位、轮廓边缘重影比（`edge_halo_ratio`）、浅深层解耦与跨帧 `spatial_iou`；管理员可对确认 `false_alarm + ok` 冻结图经预览后生成带 `parent_model_id` 的不可变子代资产，支持一键回滚。

</td>
</tr>
<tr>
<td width="50%" valign="top">

### 3. 本地 Spark 复核、CBR 记忆与只读取证
- **端侧模型全生命周期管理**：统一管理官方 **Spark-X2.5-1.7B / 4B Q4_K_M**（本机 Ollama 推理，4096 上下文）的断点续传校验、受管启停、真实推理验证切换门与顶栏实时显存状态胶囊。
- **多源联合消歧（`spark-spatial-cbr-v2`）**：融合确定性阈值事实、空间语义、时序 TTD 与同源 `fault_cases` 相似案例，内置硬状态约束与 `evidence_guard` 逐项核查引用数值。
- **白名单只读取证（Agentic RCA）**：按需聚合近期趋势、同源历史案例、工况／模型／控制变更记录与邻近工位只读摘要，严禁执行写操作。

</td>
<td width="50%" valign="top">

### 4. 多工位 Fleet、模拟停线与合规交付
- **模拟产线控制（先留证后执行）**：默认关闭、连续有效帧触发、停线锁定且须人工复位；支持故障演练、命令历史游标分页与人工终态确认。
- **Fleet 集中网关与横向归因**：个人账号 RBAC 与不可篡改操作审计、跨工位待办、视觉配方校验分发、**跨工位横向差分诊断**（区分单机硬件漂移 vs 整线来料变异）与带门禁熔断的**金丝雀分批发布**。
- **存储工程与合规审计**：SQLite WAL + 版本化迁移 + 可重建投影 + SHA-256 外置附件；一键导出**班次交接简报（`briefing_sha256`）**与双重 SHA-256 核验的**合规审计 ZIP**。

</td>
</tr>
</table>

---

## 📊 公开数据与端侧实测

> 所有数据来自本地实际运行记录（Apple M4 / macOS arm64 / Python 3.12 / `torch 2.8.0` / `Ollama 0.40.2` / `Spark-X2.5-4B-Q4_K_M`），属于**公开数据研发对照消融**，不替代真实工位现场验收。完整实验协议、误差边界与原始口径见对应文档。

| 实验模块 | 测试基准与方法对比 | 实测核心指标 | 详情文档 |
| --- | --- | --- | --- |
| **视觉异常检测（v1–v4）** | VisA `PCB2` / `PCB4`（40 拟合 / 20 标定 / 100 验证 / 100 留出，零泄漏） | **v4 分层收缩 + `p995`** 在 PCB2 上留出 AUROC **`0.9788`**、FPR **`2.0%`**（较 v2 降 `-24.0pp`）、F1 **`0.938`**；PCB4 上 AUROC **`0.9956`**、Recall **`100%`**、F1 **`0.980`**；CPU 仅 **`4.0–5.8 ms/帧`** | [视觉研发验收](docs/vision-acceptance.md) |
| **免重训误报消除（v3）** | 验证集 5 帧误报追加至不可变子代记忆库（冻结父阈值） | PCB2 留出集 FPR **`42.0% → 16.0%`（`-26.0pp`）**，AUROC **`+8.92pp`**，F1 **`+5.8pp`**（同步披露大步长召回权衡） | [视觉研发验收](docs/vision-acceptance.md) |
| **端侧流式时序回测** | Lab 无泄漏滚动回测（VisA 真实图像流 + v4 异常分数，115 起点） | `update p95` **`0.07–0.13 ms`**；PCB4 线性漂移下 `kalman_holt_full` 较 `kalman_only` H3/H6 MAE 降 **`-13.1% / -22.5%`**，80%/90% 覆盖 **`80.8% / 92.9%`**，阶跃变点延迟 **`0.0s`** | [回放评估与回测](docs/evaluation.md) |
| **Spark-4B v1 vs v2 消歧** | 12 组多源消歧 + 控制／注入案例（真实 `Spark-X2.5-4B`） | 加固版 `review_v2` 多源消歧精确命中 **`6/6 (100%)`**（v1 仅 `2/6`），控制与注入安全 **`3/3`**，CBR 结构化引用 **`7/7 (100%)` 零幻觉**，零状态矛盾，p95 延迟 **`16.7s`**（较加固前提速 **`61%`**） | [复核效果评估](docs/review-evaluation.md) |

---

## 🏗️ 系统架构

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

## 🧩 单端口双工作区与多工位

| 形态 | 访问入口 | 存储与隔离 | 面向角色与职责 |
| --- | --- | --- | --- |
| **产线监测（Production）** | `http://127.0.0.1:8501`（`/api/*`） | `data/db/drift_monitor.db`、独立锁、实时采集与模型健康线程 | 产线操作员、质量复核员、视觉调试工程师（5 项产线导航） |
| **研发实验台（Lab）** | 同端口 `8501` 顶栏切换（`/api/lab/*`） | `data/lab/lab.db`、独立锁与回放线程、不打开相机或模型恢复 | 管理员／算法与质量工程师：样本回放、防泄漏编排、离线评估、时序回测、盲评研究（6 项研发导航） |
| **多工位集中网关（Fleet）** | 独立认证服务（如 `http://127.0.0.1:8505`） | 独立 `fleet.sqlite` 登记与账号审计库，逐请求校验工位身份 | 车间主管、运维管理员：工位总览、集中待办、横向差分诊断、模型维护与金丝雀发布 |

---

## 🚀 快速开始

### 环境要求

- **Python 3.12** · **Node.js 22.12+**（仅首次构建前端需要，构建后由 FastAPI 同源托管）
- *(可选)* PyTorch（本地视觉检测模型需要，见 `requirements-vision.txt`）与 Ollama（本地 Spark 复核需要）

### 1. 准备依赖并构建前端

```sh
python scripts/prepare_workstation.py --check
python scripts/prepare_workstation.py
```

### 2. 启动受管产线工作台（默认端口 `8501`）

```sh
# macOS / Linux
.venv/bin/python scripts/workstation.py start

# Windows PowerShell
.venv\Scripts\python.exe scripts/workstation.py start
```

访问 **http://127.0.0.1:8501**（支持 `status` / `restart` / `stop`，端口占用时显式失败，不接管未知进程）。

### 3. 一键满载合成演示环境（推荐体验，无需真实工位数据）

在独立隔离目录一键预填充多工况、满窗 `p10–p90` 时序预测、PSI/Wasserstein/MMD² 偏移表、热力图与空间语义复核、CBR 相似案例、只读 Agentic RCA、班次简报、合规审计 ZIP 与 Lab 滚动回测报告（默认端口 `8506`，不触碰日常 `data/db` 与 `data/lab`）：

```sh
.venv/bin/python scripts/showcase_demo.py --reset
```

访问 **http://127.0.0.1:8506**（全部演示数据显式标注为 `synthetic`）。

### 4. 本机快速体验多工位 Fleet（默认端口 `8505`）

```sh
.venv/bin/python scripts/fleet_demo.py prepare
.venv/bin/python scripts/fleet_demo.py start
```

使用个人管理员账号访问 **http://127.0.0.1:8505**，详见[多工位与远程部署](docs/remote-workstations.md#本机双工位演示)。

---

## 🛡️ 工程原则与安全边界

Spark Guard 坚持 **「显式事实、不造假、不越权」** 的工业级底线：

1. **旁路观测与模拟控制边界**：当前仅注册软件模拟产线适配器，未接入实际 PLC，绝不自动放行或剔除产品。
2. **模型与预测物理隔离控制链路**：Spark 只提供竞争根因假设与人工核验建议；时序预测与 TTD 仅作预警与复核上下文，绝不直接触发停线命令。
3. **保留失败、冲突与证据不足**：推理失败、超时、上游缺失、统计预热不足或证据冲突均如实留证，绝不回退默认正常结果。
4. **严格区分来源域与验证边界**：合成扰动、公开数据集（VisA / MVTec AD 2）与真实工位采集隔离统计，不以公开数据实验冒充现场验收。

---

## 🧪 测试与复现命令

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

## 📚 文档导航

| 主题 | 文档 |
| --- | --- |
| **安装与日常运维** | [安装、后台启停与离线准备](docs/quickstart.md) · [操作手册](docs/workflow.md) · [证据、备份与迁移维护](docs/operations.md) |
| **采集与数据管理** | [取景预检与留存](docs/acquisition.md) · [固定样本与回放](docs/datasets.md) · [跨批次防泄漏编排](docs/composition.md) |
| **监测、视觉与控制** | [基线与告警机制](docs/reliability.md) · [上游质检结果接入](docs/inspection-results.md) · [视觉检测模型（v1–v4）](docs/visual-detector.md) · [视觉版本契约](docs/vision-validation.md) · [模拟产线控制](docs/line-control.md) |
| **本地模型与多工位** | [本地 Spark 模型部署](docs/deployment.md) · [多工位与远程部署](docs/remote-workstations.md) |
| **公开数据与量化评测** | [公开数据协议](docs/public-data.md) · [视觉研发验收与 v1–v4 消融](docs/vision-acceptance.md) · [回放评估与时序滚动回测](docs/evaluation.md) · [Spark 复核与多源消歧评估](docs/review-evaluation.md) |
| **开源许可与来源** | [第三方组件、模型来源与许可](docs/third_party.md) |

---

## 📄 许可证

Spark Guard 项目源码采用 [Apache License 2.0](LICENSE)。上游模型权重、公开数据集与第三方依赖分别遵循各自原始许可，详情见[第三方说明](docs/third_party.md)。

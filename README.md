# Spark Guard

**工业视觉质检的端侧监测与人工复核工作台。**

面向视觉调试、设备维护与质量工程人员，持续观测成像质量、画面位置和检测结果的变化，通过本地 Spark-X2.5 组织原因假设与核验步骤，形成从异常观测到人工记录、证据留存的完整流程。

当前为工程原型，支持独立边缘工位与集中远程入口，默认合成演示无需摄像头或模型。系统提供旁路观测、人工复核与软件模拟停线，尚未接入实际 PLC，不自动放行或剔除；公开数据与软件扰动不代表现场效果验收。

![监测工作台：合成图像上的软件失焦与模拟停线](artifacts/delivery-ui/monitor.png)

[安装与启动](docs/quickstart.md) · [操作手册](docs/workflow.md) · [监测界面](#监测界面) · [开发计划](ROADMAP.md)

## 功能

| 模块 | 能力 |
| --- | --- |
| 采集与样本 | 摄像头、视频及固定图像回放；取景预检、批次留存、独立标注与不可变数据集发布 |
| 基线与监测 | 清晰度、亮度、对比度、曝光、噪声代理与位置变化；基线质量门、异常周期去重与连续恢复 |
| 检测接入 | 参考残差演示、上游结果文件接入、可选 PaDiM 独立进程推理；缺失、失败及超时明确留存 |
| 本地模型 | 官方 Spark 1.7B／4B 准备、校验、启停、自检、切换与回滚；视觉配方版本维护及诊断 |
| 事件复核 | 冻结图像与测量事实、异步模型假设、操作员记录及人工核验；保留错误、冲突和证据不足 |
| 模拟停线 | 连续有效帧规则、命令历史及延迟／拒绝／超时／断连模拟；停线锁定、人工确认与复位 |
| 多工位与远程 | 持久工位登记、异常总览、个人角色与审计、受管远程服务、逐工位模型维护及视觉配方分发 |
| 证据维护 | 跨会话查询、分页筛选、完整 JSON 导出、归档、备份与新目录恢复 |

## 架构

```mermaid
flowchart LR
    A[采集与固定回放] --> B[视觉指标与检测结果]
    B --> C[基线对比与事件留存]
    C --> H[显式规则与模拟停线]
    H --> F
    C --> D[本地 Spark 文本复核]
    C --> E[人工核验]
    D --> E
    E --> F[(SQLite 与图像证据)]
    F --> G[历史查询与导出]
```

前端采用 React、TypeScript、Vite 与 Recharts，由 FastAPI 同源托管。采集和模型任务运行于后端设备，关闭浏览器不会停止采集。每个边缘工作台采用单 worker，独立持有采集、模型与证据；集中入口通过认证代理访问多个工位。默认本机入口仅监听 loopback，远程部署须显式配置密钥和服务来源。

视觉链路使用 OpenCV，可选 ResNet18／PaDiM。Spark 通过 Ollama 在本机推理，仅接收结构化文本指标与操作员记录，不直接读取图像。默认 **Spark-X2.5-1.7B Q4_K_M**，可选 **4B Q4_K_M**；官方文件固定版本并核验 SHA-256，推理上下文为 **4096 tokens**。

## 快速开始

需要 **Python 3.12** 与 **Node.js 22.12+**。在项目根目录执行：

```sh
python scripts/prepare_workstation.py --check
python scripts/prepare_workstation.py
```

准备完成后，使用项目虚拟环境启动后台服务：

```sh
# macOS / Linux
.venv/bin/python scripts/workstation.py start

# Windows PowerShell
.venv\Scripts\python.exe scripts/workstation.py start
```

浏览器打开 **http://127.0.0.1:8501**，从“采集与维护 → 操作引导”开始。默认进入合成演示，可直接完成基线、监测、人工记录与导出；模型复核为可选步骤。

同一入口支持 `status`、`restart` 和 `stop`，端口占用时明确失败，不接管未知服务。离线准备、独立演示目录与前台调试见[安装说明](docs/quickstart.md)。

## 监测界面

README 首图展示独立工位上的软件失焦与模拟停线；[窄屏监测界面](artifacts/delivery-ui/monitor-mobile.png)及[采集来源清单](artifacts/delivery-ui/report.json)供查看。截图使用合成样本，仅用于界面说明，不作为检测或真实停线效果证据。

## 本地运行边界

部署状态、系统架构和资源来自运行 Python 后端的电脑；模型配置、实时连接状态与最近自检分别显示。用户可在“本地模型”页下载准备、启动并验证官方模型，管理运行策略与视觉版本。工作台仅启停自己创建的服务，外部服务只读连接。

平台适配覆盖 macOS、Windows 与 Linux；真实模型工程检查目前主要来自 Apple M4／24 GiB，跨平台功能 CI 不代表其他设备的模型部署已实测。检测与复核效果、长期稳定性、断网推理和功耗等证据范围见[验证记录](docs/verification.md)。

## 文档索引

| 主题 | 文档 |
| --- | --- |
| 安装与使用 | [安装、后台启停与离线准备](docs/quickstart.md) · [操作手册](docs/workflow.md) · [监测界面](#监测界面) |
| 采集与数据 | [预检与留存](docs/acquisition.md) · [固定回放](docs/datasets.md) · [跨批次编排](docs/composition.md) |
| 监测与检测 | [基线与告警](docs/reliability.md) · [上游质检结果](docs/inspection-results.md) · [PaDiM 检测](docs/visual-detector.md) · [视觉接入](docs/vision-validation.md) |
| 部署与维护 | [多工位与远程部署](docs/remote-workstations.md) · [模拟产线控制](docs/line-control.md) · [本地模型部署](docs/deployment.md) · [证据、空间及资产维护](docs/operations.md) |
| 研发与证据 | [公开数据](docs/public-data.md) · [视觉研发协议](docs/vision-acceptance.md) · [回放评估](docs/evaluation.md) · [复核研究](docs/review-evaluation.md) · [长测范围](docs/soak.md) · [验证记录](docs/verification.md) |
| 项目说明 | [开发计划](ROADMAP.md) · [界面设计与参考来源](docs/ui-design.md) · [仓库约定](docs/repository.md) · [第三方组件](docs/third_party.md) |
| 展示素材 | [PPT 截图与简洁图注](docs/presentation.md) |

## 开发检查

```sh
python -m pytest tests -q
npm run build --prefix frontend
npm run format:check --prefix frontend
```

上述 Python 命令在项目虚拟环境中执行。独立合成浏览器检查使用 `python scripts/test_delivery_ui.py --output artifacts/ui-workstation`，需要已构建前端与本机 Chrome；脚本创建独立数据库和随机端口，不调用模型或摄像头。

## 本机多工位演示

无需第二台设备或容器，可通过 `python scripts/fleet_demo.py prepare` 准备独立双工位工作空间，再执行 `python scripts/fleet_demo.py start`。使用个人管理员账号访问 `http://127.0.0.1:8505`，按页面“部署与操作引导”完成连接、监测与留证。日常工作台和模型服务保持独立，详细参数与停止方式见[多工位部署](docs/remote-workstations.md#本机双工位演示)。

## 许可证

Spark Guard 项目代码采用 [Apache License 2.0](LICENSE)。第三方组件、模型权重和数据遵循各自许可，不受本项目代码许可证替代；来源与许可范围见[第三方说明](docs/third_party.md)。

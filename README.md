# Spark Guard

**工业视觉质检的端侧监测与人工复核工具。**

面向视觉调试、设备维护与质量工程人员，持续观测成像质量、画面位置和检测结果的变化。结合本地 Spark-X2.5 与操作员记录，生成原因假设和核验步骤，帮助区分成像条件变化与产品异常。

> **开发状态：工程原型。** 独立 React 深色工作台与 FastAPI 本地服务已实现；默认合成演示无需摄像头或模型。历史截图与模型基准不代表当前版本验证，详见[仓库状态](docs/repository.md)。

## 核心能力

- **采集留存**：无基线预检取景，按批次留存归一化像素与来源记录，独立标注后发布固定回放数据集。见[采集说明](docs/acquisition.md)。
- **跨批次编排**：从采集草稿与固定版本组合参考／评估样本，保留根来源身份；检查重复像素、批次交叉与标签变更后再发布。见[编排说明](docs/composition.md)。
- **基线监测**：采集正常样本，对比清晰度、亮度、对比度、曝光、噪声代理与图像平移；跟踪窗口内检测一致性。
- **告警可靠性**：逐帧验证候选基线，失败保留旧版本；同一异常周期去重，完整检测窗口下连续确认恢复，新增与恢复证据独立留存。见[机制说明](docs/reliability.md)。
- **模型管理**：页面内下载与校验、后台启停／重启、真实推理自检、候选切换与回滚；可配置驻留、超时和受限自动恢复，提供故障建议与诊断包。仅管理工作台创建的服务。
- **本地复核**：通过 Ollama 调用 Spark-X2.5，基于文本指标、可审计数值核对与操作员记录提出竞争性解释和人工核验步骤。
- **异步处理**：视觉监测与模型复核分离；复核绑定测量快照，基线变更后丢弃过期结果。
- **证据追溯**：SQLite 保存测量、原始模型响应与人工结论，支持 JSON 导出和证据冲突提示。
- **场景验证**：支持合成样本、USB 摄像头与本地视频，提供七类软件扰动及测试、基准脚本。
- **固定回放**：导入带批次与独立标签的图像、视频帧清单，分离基线和评估样本，按固定顺序回放并导出测量结果。使用方法见[样本管理](docs/datasets.md)。
- **质检结果接入**：导入上游检测结果文件，按样本和图像摘要对齐回放，保留检测器版本、判定与缺失／失败／超时状态。见[接入说明](docs/inspection-results.md)。
- **视觉异常检测**：可选 ResNet18／PaDiM 正常样本拟合与独立阈值标定，支持离线结果回放及本地视频／摄像头的独立进程推理；保留对齐质量、异常分数、超时与失败。见[检测说明](docs/visual-detector.md)和[接入说明](docs/vision-validation.md)。
- **回放评估**：核对独立标签、覆盖率与混淆矩阵，按批次和数据来源分组，检查重复图像并比较同条件版本差异。见[评估说明](docs/evaluation.md)。
- **复核对照**：封存测量后比较规则、模型规模与上下文，研究模式加入固定 Qwen3 4B 对照；保留失败分母，提供匿名人工评分、不可变报告和分类／人工质量的同题增益分析。见[复核评估](docs/review-evaluation.md)。

## 技术架构

```mermaid
flowchart LR
    A[本地采集] --> B[OpenCV 指标与配准]
    B --> C[规则观测]
    B --> D[测量快照]
    E[操作员记录] --> F[本地 Spark-X2.5]
    D --> F
    F --> G[原因假设与核验步骤]
    C --> H[人工复核]
    G --> H
    C --> I[(SQLite 证据记录)]
    F --> I
    H --> I
    I --> J[历史查询与 JSON 导出]
```

视觉分析与规则观测运行于本机，模型仅接收结构化文本指标。界面采用 React + TypeScript + Vite，趋势与分布采用 Recharts。FastAPI 提供 REST API 并托管构建产物，后台线程负责采集；SQLite 留存事件证据。应用与模型服务仅监听 loopback 地址。

默认模型为 **Spark-X2.5-1.7B Q4_K_M**，可选 **4B Q4_K_M**，部署上下文为 **4096 tokens**。权重通过固定仓库版本下载，并校验文件大小与 SHA-256。

## 部署

需要 **Python 3.12** 与 **Node.js 22.12+**。先安装依赖并构建前端：

```sh
python -m venv .venv
# macOS / Linux
source .venv/bin/activate
# Windows PowerShell 改用：.venv\Scripts\Activate.ps1
python -m pip install -r requirements-lock.txt
npm ci --prefix frontend
npm run build --prefix frontend
python run.py
```

浏览器打开启动日志中的地址，默认 `http://127.0.0.1:8501`，端口占用时顺延。默认进入合成演示工作台，指标由合成图像经实际视觉链路计算。六个页面分别承担监测、事件复核、基线分析、回放评估、本地模型管理和设置。

模型复核为可选能力。在“本地模型”页选择官方 1.7B 或 4B，点击“下载并准备模型”，完成后启动服务并执行推理自检。页面支持 macOS Apple Silicon、Windows x64／arm64 和 Linux x64／arm64 的项目内官方运行包；Intel Mac 使用系统 Ollama。候选模型须通过真实推理检查才切换，失败保留原配置，可恢复上一版本。运行策略默认手动启动，自动恢复需显式开启。

视觉检测模型在同一管理页单独连接与重载，职责和状态与文本复核模型分开。首次下载需要网络；已准备文件的本地推理不调用云端 API。终端部署入口、平台实测范围和故障处理见[部署文档](docs/deployment.md)。

## 验证与适用范围

默认检测器使用参考图像残差作为演示代理；外部结果文件接入已实现，真实产线输出尚待验证。模型结论可能误判，仅供人工复核，不执行停线、放行或剔除。

现有合成场景基准分别记录视觉处理与模型复核耗时，并保留错误样例。真实产线效果、断网运行与功耗尚待验证；完整记录和限制见[验证说明](docs/verification.md)。

公开 VisA PCB4 的固定研发配方在独立最终集取得召回 96%、正常误报 10%、覆盖 100%，通过本轮点估计门槛；PCB2 仍未通过。该结果来自分别拟合的公开类别，尚不证明工位效果、跨类别迁移或新算法收益。见[视觉研发验收](docs/vision-acceptance.md)。

本机 Apple M4／24GiB 已完成 4B Q4 与 CPU PaDiM 并行复核、失败重试、人工记录和历史导出的工程验收；三次复核约 7.7–8.7 秒。模型仍有证据冲突与分类错误，不代表现场原因识别通过。实测范围见[部署文档](docs/deployment.md)。

公开图像验证已使用 VisA PCB1 开发对照、PCB2 独立最终集，以及 MVTec AD 2 vial 的真实照明条件。固定门槛要求召回 ≥90%、误报 ≤10%、覆盖 ≥98%；当前 PCB2 最终结果为 88%／12%／100%，未通过。vial 检测召回为 0%，每域样本量也不足；没有生产默认配置推荐。数据选择、证据边界与命令见[公开实验](docs/public-data.md)和[研发验收](docs/vision-acceptance.md)。

验证源码与前端构建：

```sh
python -m pytest tests -q
npm run build --prefix frontend
python scripts/test_ui.py --url http://127.0.0.1:8501 --channel chrome
```

浏览器验收会操作当前合成会话，应对专用演示实例执行；新截图和报告位于 `artifacts/ui-react/`。

## 文档

- [采集预检与样本留存](docs/acquisition.md)
- [跨批次数据集编排](docs/composition.md)
- [公开数据实验与验证边界](docs/public-data.md)
- [PaDiM 离线检测与姿态对齐](docs/visual-detector.md)
- [姿态验证、成像条件与实时接入](docs/vision-validation.md)
- [视觉研发门槛、方法对照与独立验收](docs/vision-acceptance.md)
- [界面与交互设计](docs/ui-design.md)
- [部署与故障排查](docs/deployment.md)
- [验证记录与已知限制](docs/verification.md)
- [模型复核对照与人工评分](docs/review-evaluation.md)
- [仓库状态与协作约定](docs/repository.md)
- [开发计划](ROADMAP.md)
- [第三方组件与原创边界](docs/third_party.md)

Spark-X2.5 官方模型采用 Apache-2.0 许可。第三方组件遵循各自许可证；项目代码授权范围见第三方说明，不以模型许可代替项目许可。

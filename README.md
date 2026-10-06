# Spark Guard

**工业视觉质检的端侧监测与人工复核工具。**

面向视觉调试、设备维护与质量工程人员，持续观测成像质量、画面位置和检测结果的变化。结合本地 Spark-X2.5 与操作员记录，生成原因假设和核验步骤，帮助区分成像条件变化与产品异常。

> **开发状态：工程原型，待恢复完整源码。** 当前快照缺少 UI 入口，三个监测模块仅保留缓存名源码，暂不能直接启动。已有截图与基准来自历史运行环境，详见[仓库状态](docs/repository.md)。

## 核心能力

- **基线监测**：采集正常样本，对比清晰度、亮度、对比度、曝光、噪声代理与图像平移；跟踪窗口内检测一致性。
- **本地复核**：通过 Ollama 调用 Spark-X2.5，基于文本指标与操作员记录提出竞争性解释和人工核验步骤。
- **异步处理**：视觉监测与模型复核分离；复核绑定测量快照，基线变更后丢弃过期结果。
- **证据追溯**：SQLite 保存测量、原始模型响应与人工结论，支持 JSON 导出和证据冲突提示。
- **场景验证**：支持合成样本、USB 摄像头与本地视频，提供七类软件扰动及测试、基准脚本。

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

视觉分析与规则观测运行于本机，模型仅接收结构化文本指标。界面采用 Streamlit，趋势展示采用 Plotly；模型服务限制为 loopback 地址。

默认模型为 **Spark-X2.5-1.7B Q4_K_M**，可选 **4B Q4_K_M**，部署上下文为 **4096 tokens**。权重通过固定仓库版本下载，并校验文件大小与 SHA-256。

## 部署

以下流程适用于源码恢复后的 Windows 环境。需要 Python 3.12、PowerShell 与 Ollama 0.34.1 或更高版本；历史验证使用 Ollama 0.35.1。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.venv\Scripts\python.exe scripts/download_model.py
powershell -ExecutionPolicy Bypass -File scripts/start_model.ps1
powershell -ExecutionPolicy Bypass -File scripts/start_app.ps1
```

应用默认地址为 `http://127.0.0.1:8501`，模型服务为 `http://127.0.0.1:11435`。应用端口占用时自动顺延。4B 配置、硬件要求和故障处理见[部署文档](docs/deployment.md)。

## 验证与适用范围

默认检测器使用参考图像残差作为演示代理，尚未接入真实产线质检结果。模型结论可能误判，仅供人工复核，不执行停线、放行或剔除。

现有合成场景基准分别记录视觉处理与模型复核耗时，并保留错误样例。真实产线效果、断网运行与功耗尚待验证；完整记录和限制见[验证说明](docs/verification.md)。

源码与依赖就绪后运行单元测试：

```powershell
.venv\Scripts\python.exe -m pytest tests -q
```

## 文档

- [部署与故障排查](docs/deployment.md)
- [验证记录与已知限制](docs/verification.md)
- [仓库状态与协作约定](docs/repository.md)
- [开发计划](ROADMAP.md)
- [第三方组件与原创边界](docs/third_party.md)

Spark-X2.5 官方模型采用 Apache-2.0 许可。第三方组件遵循各自许可证；项目代码授权范围见第三方说明，不以模型许可代替项目许可。

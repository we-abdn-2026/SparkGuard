# Spark Guard

**面向工业视觉质检的本地监测与证据复核工作台。**

Spark Guard 对比参考基线与当前采样，观测成像质量、画面位置和检测一致性的变化，为视觉调试、设备维护及质量工程人员提供可追溯的排查依据。可选的本地 Spark-X2.5 模型基于测量指标与现场记录生成原因假设，由操作员完成核验。

项目当前处于工程原型阶段，提供可运行的合成场景演示。真实产线效果尚待验证，不执行自动停线、放行或剔除。

## 功能

| 模块 | 能力 |
| --- | --- |
| 监测工作台 | 当前画面与基线对照、图像放大、指标趋势、单帧与连续采集、事件标记 |
| 事件复核 | 冻结图像与测量快照、历史会话检索、模型辅助分析、人工结论与 JSON 导出 |
| 基线与漂移 | 参考样本采集、版本记录、指标与分布对照、图像平移及配准可靠性分析 |
| 采集与演示 | 合成 PCB、本地摄像头、本地视频，以及失焦、光照变化等七类软件扰动 |

测量事实、模型假设与人工结论分别保存。模型推理失败、证据冲突和统计预热状态均明确呈现；重建基线不会改写历史事件。

## 架构

```mermaid
flowchart LR
    UI[React 工作台] <-->|本地 REST API| API[FastAPI]
    CAM[相机 / 视频 / 合成样本] --> V[OpenCV 测量与规则观测]
    API --> V
    V --> DB[(SQLite 事件与证据)]
    V --> S[结构化文本快照]
    S --> L[Spark-X2.5 / Ollama]
    L --> DB
    API <--> DB
    UI --> H[人工核验]
    H --> API
```

- **前端**：React、TypeScript、Vite、Recharts；构建产物由 FastAPI 同源托管。
- **后端**：Python、FastAPI、OpenCV、SQLite；采集与模型复核独立调度。
- **模型**：可选 Spark-X2.5-1.7B 或 4B，Q4_K_M 量化、4096-token 上下文；仅接收文本指标与操作员记录。
- **部署**：单机、单工位、单服务进程。图像处理与推理在本机执行，运行时无需云端推理服务。

## 快速开始

需要 Python 3.12 和 Node.js 22.12+。在项目根目录执行：

```sh
python -m venv .venv
```

激活虚拟环境：

```sh
# macOS / Linux
source .venv/bin/activate
```

```powershell
# Windows PowerShell
.venv\Scripts\Activate.ps1
```

安装依赖、构建并启动：

```sh
python -m pip install -r requirements-lock.txt
npm ci --prefix frontend
npm run build --prefix frontend
python run.py
```

打开启动日志中的地址，默认是 `http://127.0.0.1:8501`；端口占用时自动顺延。默认使用标注为 **MOCK** 的合成样本，无需摄像头或模型即可完成监测、事件留存和人工复核。

模型安装、开发模式与采集源配置见[部署指南](docs/deployment.md)。

## 适用范围

当前检测结果来自参考图像残差代理，不代表真实缺陷识别能力；分布对照属于描述性分析。模型输出是待核验假设，其准确性与用户收益需通过独立数据评估。

所有浏览器标签共享同一工作站。切换页面或关闭浏览器不会停止采集，应通过“暂停监测”或关闭服务结束采集。应用仅绑定本机地址，尚未提供身份认证和多工位隔离。

## 开发与验证

```sh
python -m pytest tests -q
npm run build --prefix frontend
npm run format:check --prefix frontend
```

浏览器验收须另行启动专用合成演示实例：

```sh
python scripts/test_ui.py --url http://127.0.0.1:8501 --channel chrome
```

该流程会修改演示会话并生成截图。测试范围、历史模型结果与未验证事项见[验证说明](docs/verification.md)。

## 文档

| 文档 | 内容 |
| --- | --- |
| [部署指南](docs/deployment.md) | 安装、模型配置、前后端开发与故障处理 |
| [界面设计](docs/ui-design.md) | 页面职责、状态语义、主题与设计参考 |
| [验证说明](docs/verification.md) | 验证方法、证据位置及适用边界 |
| [仓库维护](docs/repository.md) | 目录职责、依赖、文件跟踪与打包规则 |
| [开发路线](ROADMAP.md) | 当前能力、后续优先级与验收目标 |
| [提交材料](docs/submission.md) | 演示、PPT、源码包与复现流程 |
| [第三方说明](docs/third_party.md) | 组件来源、许可与原创边界 |

本仓库尚未声明项目源码许可证。模型及第三方组件遵循各自许可，具体范围见[第三方说明](docs/third_party.md)。

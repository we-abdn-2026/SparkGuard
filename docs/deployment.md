# 部署指南

## 环境要求

| 组件 | 要求 | 用途 |
| --- | --- | --- |
| Python | 3.12 | 本地 API、视觉处理与验证脚本 |
| Node.js | 22.12+ | 前端依赖安装、开发与构建 |
| Ollama | 0.34.1+，可选 | Spark-X2.5 本地推理 |
| Chrome / Edge / Chromium | 可选 | 自动化浏览器验收 |

合成演示不依赖 GPU、摄像头或模型服务。前端构建完成后由 Python 服务托管，运行时无需单独启动 Node.js 服务。模型所需资源取决于权重规模与运行环境；历史 Windows 实验配置为约 32 GB 内存、RTX 5060 Laptop 8 GB 和 Ollama 0.35.1，不作为其他设备的性能保证。

## 安装与启动

按 [README](../README.md#快速开始) 创建虚拟环境、安装锁定依赖并构建前端后，执行：

```sh
python run.py
```

默认地址为 `http://127.0.0.1:8501`，端口占用时自动顺延。前端构建缺失会阻止启动，并提示构建命令。

| 命令 | 行为 |
| --- | --- |
| `python run.py --port 8502` | 从指定端口开始选择可用端口 |
| `python run.py --api-only` | 允许在未构建前端时启动后端，供 Vite 联调 |
| `python run.py --test` | 执行后端测试 |
| `python run.py --benchmark` | 执行真实模型基准，需要模型服务 |

Windows 可使用 `powershell -ExecutionPolicy Bypass -File scripts/start_app.ps1` 后台启动应用；日志保存在 `runtime/`。

## 工作站与采集

首次启动自动建立合成 PCB 基线并完成初始采样。通过“设置与演示”切换到本地摄像头或视频后，须重新建立基线。视频路径应指向后端可访问的本地文件；当前未提供上传接口。

基线采集期间暂停监测，不施加软件扰动。过暗、过曝或缺少纹理的图像会被拒绝作为基线。摄像头断开或视频结束时停止监测，保留错误与最后一次成功采样。

服务采用单进程、单工作站模式，只使用 **一个 Uvicorn worker**。浏览器标签共享采集源、基线和监测开关；切页或关闭浏览器不会停止采集。默认 SQLite 路径为 `data/db/drift_monitor.db`，由 `config/system_config.yaml` 配置。

应用仅监听本机地址，不提供登录和多工位隔离。当前部署形态适用于本机操作，不适用于直接对外开放的服务。

## 可选模型部署

权重来自 XHToken 官方 ModelScope 分发仓库；官方渠道说明见 [Spark-X2.5](https://github.com/XHToken/Spark-X2.5)。`models/manifest*.json` 固定仓库版本、文件大小与 SHA-256，下载及启动时均校验权重。

Windows 默认部署 1.7B：

```powershell
python scripts/download_model.py
powershell -ExecutionPolicy Bypass -File scripts/start_model.ps1
```

部署 4B：

```powershell
python scripts/download_model.py --size 4b
powershell -ExecutionPolicy Bypass -File scripts/start_model.ps1 -Size 4b
```

| 配置 | 1.7B | 4B |
| --- | --- | --- |
| 模型名称 | `spark-drift:1.7b-q4` | `spark-drift:4b-q4` |
| 权重清单 | `models/manifest.json` | `models/manifest-4b.json` |
| 导入配置 | `models/Modelfile` | `models/Modelfile-4b` |
| 量化 / 上下文 | Q4_K_M / 4096 tokens | Q4_K_M / 4096 tokens |

服务默认位于 `http://127.0.0.1:11435`。在“设置与演示”核验连接后，可对当前会话事件请求模型复核。客户端检查本机地址、Spark 架构及官方权重摘要；人工核验不依赖模型连接。

下载文件与 Ollama 导入后的权重副本分别占用磁盘空间。下载脚本会更新清单中的 `verified` 标记，应审阅生成差异；该标记不能替代部署设备上的重新校验。

模型启动脚本目前针对 Windows。macOS 的合成工作台已完成验证，当前未提供经验证的 macOS 模型自动部署流程。首次依赖与权重下载需要网络或预先准备的缓存；离线模型运行须单独验证。

## 前后端开发

在两个终端分别执行：

```sh
# 终端一：后端
python run.py --api-only --port 8501
```

```sh
# 终端二：前端
npm run dev --prefix frontend
```

开发页面默认位于 `http://127.0.0.1:5173`。Vite 将 `/api` 代理到 8501，并保留 Host 以满足同源写入检查。若后端端口顺延，应同步调整 `frontend/vite.config.ts` 的代理目标。`npm run preview --prefix frontend` 仅用于静态预览，未配置业务 API 代理。

## 故障处理

| 现象 | 检查与处理 |
| --- | --- |
| 前端构建缺失 | 执行 `npm ci --prefix frontend` 与 `npm run build --prefix frontend` |
| 页面提示服务离线 | 检查应用进程、实际端口及 `/api/health`；页面保留的数据可能已过期 |
| 模型连接失败 | 检查模型名称、11435 服务及官方权重导入情况 |
| 模型 JSON 无效或输出截断 | 检查保留的错误与原始响应，不将失败解释为正常结论 |
| 基线采集失败 | 检查镜头、取景、曝光及纹理，恢复有效画面后重新采集 |
| 模型结果与测量冲突 | 对照冻结图像和指标开展人工核验，原始模型结果保持不变 |
| 修改基线后出现过期结果提示 | 在当前基线上重新发起复核；旧任务结果不用于当前判断 |

测试、基准与硬件验证命令见[验证说明](verification.md)。

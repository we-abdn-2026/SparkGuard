# 部署与复现

## 历史模型验证设备

Windows 笔记本；约 32GB 内存；RTX 5060 Laptop 8GB。Python 3.12.14、Ollama 0.35.1、4096 token 部署上下文。模型 /api/ps 证据在基准文件中，不假定所有设备都能达到相同速度。

## 权重来源与安全

官方原模型集合：<https://huggingface.co/collections/XHToken/spark-x25>。

官方 GitHub README：<https://github.com/XHToken/Spark-X2.5>。其模型下载表列出 ModelScope 中国区分发渠道。这里因 Hugging Face 域名解析失败，使用 **XHToken 官方 ModelScope 仓库**；不是从未知第三方重打包权重取样。

1.7B：`models/manifest.json`；4B：`models/manifest-4b.json`。下载脚本固定 revision，校验大小和 SHA-256，失败时不导入。启动脚本再次校验 GGUF，并导入既有 Ollama。原权重与 Ollama blob 副本各占一份磁盘空间。

运行时不是云端 API。客户端拒绝非 loopback 地址，并且只接受项目清单中已核验的 1.7B / 4B 权重 blob；关闭环境代理，FastAPI 仅监听 `127.0.0.1`；Ollama 设置 `OLLAMA_NO_CLOUD=1`。这些配置不等于真实断网测试，提交前应拔网线 / 关闭 Wi-Fi 并复测，记录证据。

## 启动独立 React 工作台

Python 3.12、Node.js 22.12+。依照 README 创建虚拟环境、安装 `requirements-lock.txt`，然后执行：

```sh
npm ci --prefix frontend
npm run build --prefix frontend
python run.py
```

FastAPI 同源提供前端与 `/api`。`run.py` 自动选择可用端口，构建缺失时直接给出构建命令；`--test` 执行测试，`--benchmark` 执行真实模型基准。Windows 可使用 `scripts/start_app.ps1` 后台启动已构建应用。

默认合成 PCB，无需模型与摄像头即可监测、建立事件、人工核验并导出。真实摄像头需在设置中单独连接，先[预检取景](acquisition.md)，再建立正常基线。预检无需基线；显式留存会保存本机像素，可独立标注后发布固定回放数据集。本地视频使用后端可访问的文件路径，不提供上传接口；结束时停止采集并显示错误。

每个服务进程只有一个工作站，**只允许一个 Uvicorn worker**。所有标签页共享采集源、当前基线与监测开关。切换页面或关闭浏览器不会停止采集，请点击“暂停监测”或关闭服务。应用无登录与跨工位隔离，只用于本机，不直接暴露到局域网或公网。

## 前后端开发

在两个终端分别执行：

```sh
python run.py --api-only --port 8501
npm run dev --prefix frontend
```

打开 `http://127.0.0.1:5173`；Vite 将 `/api` 代理至 8501。若后端因端口占用顺延，需同步调整 `frontend/vite.config.ts` 中的代理目标。`npm run preview` 仅预览构建；业务联调使用 Vite dev 或 `run.py`。

前端没有 CDN 与远程字体依赖，构建后运行无需 Node.js 服务。构建与首次依赖安装需要网络或预先准备的缓存，这不等于已经完成断网模型验证。

## 本地 Spark 部署

Apple Silicon 使用固定官方 Ollama 0.40.2。运行包安装到本项目 `runtime/`，GGUF 与 blob 在 `models/`，均不纳入源码提交；不需要全局安装 Ollama。首次启动 Ollama 可能创建用户目录下的身份密钥。安装清单固定下载 URL、大小、SHA-256 与版本；解包与再次启动均核验实际文件，静态模型清单不声明本机已验证。

在已激活虚拟环境的终端执行：

```sh
python scripts/install_model_runtime.py
python scripts/download_model.py --size 4b
python scripts/start_model.py --size 4b --check
python scripts/start_model.py --size 4b
```

最后一条持续占用当前终端。保持它运行，在另一个终端启动 `python run.py`；“设置与演示”填写 `spark-drift:4b-q4` 与 `http://127.0.0.1:11435` 并核验连接。在“事件复核”对当前会话的冻结事件请求分析、记录人工结论并导出。连接仅证明上次服务元数据、架构和权重摘要核验；模型加载、推理成功与答案正确分别判断。历史会话保留人工复核，不能重新请求模型分析。

服务只监听 loopback，关闭云能力，单模型、并发 1、4096 token 上下文。启动入口拒绝接管占用端口；Ctrl+C 关闭自己创建的服务。日志与就绪／停止记录在 `runtime/ollama-11435.{log,json}`，不作为永久在线状态。GGUF 与 Ollama blob 各保留一份，4B 至少预留约 6GB 下载／模型空间，再为视觉依赖和实验数据留余量。

默认配置仍使用 1.7B，选择时把上述 `--size 4b` 改成 `--size 1.7b`，界面填写 `spark-drift:1.7b-q4`。当前 M4 已完成两种规模的开发题库对照；首轮 4B 两路类别一致率均为 25%，1.7B 为 20%，均未达到预设门槛。后续生产提示词已引入顺序判读与可审计数值核对；不同配方结果分别保留，没有现场收益证据，不据此改默认模型。方法、后续复测与人工待评项见[复核评估](review-evaluation.md)。

Windows／Linux 安装官方支持 Spark 的 Ollama（至少 0.34.1），使用同一个 Python 启动入口：

```sh
python scripts/download_model.py --size 4b
python scripts/start_model.py --size 4b --ollama-exe /path/to/ollama
```

Windows 的 `start_model.ps1` 仅处理 PowerShell 参数与 Python 入口，不保留另一套服务管理实现。本轮未在 Windows／Linux 重测该入口。

## M4 容量与工程验收

2026-10-09 本机为 Apple M4、24GiB 统一内存。4B Q4_K_M 官方文件约 2.60GB；Ollama `/api/ps` 报告驻留 2,787,995,810 bytes（约 2.60GiB），上下文 4096。首次结构化调用 10.30 秒，其中加载 2.80 秒、输出 31.93 token/s。公开 PCB 重编码视频上同时执行 CPU PaDiM 与 Spark，三次复核 8.65／7.73／7.74 秒，采集分别增加 12／11／10 帧，状态接口 p95 11.68ms。

**该设备可以部署 4B，并已跑通真实推理闭环。** 当时整机 swap 已占约 22.6GiB，验证期间最高约 23.1GiB，可用内存最低约 4.0GiB；这些是整机读数，不能算成模型独占资源或由本轮造成的增量。驻留字节不是进程峰值或独立显存容量。上述短时实测不证明长期负载、断网、功耗或产线准确率。

验收门槛在调用前固定：三次真实结构化回答，每次 ≤30 秒且视觉采集至少增加一帧；状态接口 p95 ≤1 秒；权重／上下文核验；失败不得增加成功复核，恢复后可重试；人工记录、事件导出与服务重启后的历史一致。当前通过工程门槛；没有原因真值，未通过或宣称语义准确率验收。步骤见[验证记录](verification.md)。

## 可选离线视觉检测

ResNet18／PaDiM 不加入默认工作台运行依赖。安装 `requirements-vision.txt`，用 `scripts/fetch_vision_weights.py` 下载并校验固定权重，按[视觉检测说明](visual-detector.md)准备正常拟合／标定与测试划分，再执行 `scripts/run_padim.py`。实验后可导入 v2 结果包回放，或导出固定配方，在设置中连接独立视觉推理进程处理本地视频／摄像头，见[实时接入](vision-validation.md)。模型连接／重载及切回代理均需重新建立工位基线；推理超时须显式重载，不能回退正常结果。安装和权重下载需要网络，推理本身不隐式下载；没有完成真实摄像头吞吐、全设备断网或功耗验证。

## 故障恢复

- 模型连不上：确认 `11435` 服务与模型名，执行 `python scripts/start_model.py --size 4b`（1.7B 则换参数）；界面保留规则观测，不生成假模型结果。
- 模型 JSON 错误或 token 截断：显示失败，记录原始问题，不接受结论。不要修改解析器把错误默认成正常。
- 摄像头断开或视频结束：停止监测并显示采集失败。
- 修改数据源 / 基线：旧模型结果无效，不复用。
- 画面接近均匀暗场、纯色或过曝：拒绝基线，先恢复可用取景；不能从不可靠配准猜测机械故障。
- 模型与测量冲突：显示人工核查提示，不修改原始模型答案。无提示也不等于答案正确。
- 资源紧张：优先 1.7B Q4；同一服务仅加载一个模型并发1。不要在8GB显存上强行启用1M上下文。
- 端口占用：应用启动脚本自动换端口；测试脚本默认使用8501，验证时传入实际地址或调整脚本。

## 重测

`pytest` 检查算法边界、来源标记、解析、会话隔离和过期结论。`benchmark.py` 记录真实模型输出；每个场景只调用一次，不能估计准确率。`test_ui.py` 在桌面与手机尺寸上跑浏览器流程。

`test_ui.py --url <实际本地地址> --model-review --model spark-drift:4b-q4` 可验证4B界面。`verify_device.py` 只保留摄像头指标与模型响应、不保存像素；低信号校准失败为预期的保护性拒绝。当前报告不能作为工厂验证。

`compare_thinking.py --input artifacts/benchmark-4b.json --model spark-drift:4b-q4` 复用固定提示词做思考模式对照。当前测试耗尽预算未生成有效结构化答案，不推荐作为默认交互；延迟包含失败调用。

React 浏览器验收使用已安装的 Chrome（或 `--channel msedge` / `chromium`），新证据写入 `artifacts/ui-react/`。本轮已检查桌面与手机截图；团队仍应结合目标工位屏幕与操作习惯验收，历史 PPT 截图不是当前 React 界面。

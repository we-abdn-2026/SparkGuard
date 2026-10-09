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

## 可选 Spark 语言模型

Windows 下执行：

```powershell
python scripts/download_model.py
powershell -ExecutionPolicy Bypass -File scripts/start_model.ps1
```

Ollama 至少 0.34.1，服务默认 `127.0.0.1:11435`。在“设置与演示”核验服务、Spark 架构与官方权重 blob，然后在“事件复核”请求分析。首次 GPU 加载较慢；历史会话保留人工核验，模型请求仅支持当前会话。

PowerShell 模型部署脚本尚未迁移到 macOS；当前设备尚未完成 Spark 推理或摄像头实测。后续 PaDiM 视觉模型的本机离线实验单独记录，不能替代语言模型或真机采集验收。

## 可选离线视觉检测

ResNet18／PaDiM 不加入默认工作台运行依赖。安装 `requirements-vision.txt`，用 `scripts/fetch_vision_weights.py` 下载并校验固定权重，按[视觉检测说明](visual-detector.md)准备正常拟合／标定与测试划分，再执行 `scripts/run_padim.py`。实验后可导入 v2 结果包回放，或导出固定配方，在设置中连接独立视觉推理进程处理本地视频／摄像头，见[实时接入](vision-validation.md)。模型连接／重载及切回代理均需重新建立工位基线；推理超时须显式重载，不能回退正常结果。安装和权重下载需要网络，推理本身不隐式下载；没有完成真实摄像头吞吐、全设备断网或功耗验证。

## 故障恢复

- 模型连不上：确认 `11435` 服务与模型名，执行 `start_model.ps1`；界面保留规则观测，不生成假模型结果。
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

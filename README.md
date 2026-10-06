# Spark Guard · 工业质检复核台

> **当前文件夹状态（2026-10-06）**：本次 Git 导入快照缺少 `src/ui/app.py`，三个监测模块仅存 `.py.larkcache`，尚不能按下文直接启动。下文的运行与测试成绩属于历史记录；源码恢复、版本管理和证据边界见 [Git 仓库与导入基线](docs/repository.md)。

为已有视觉质检系统提供旁路观测：先发现图像质量、位置和检测稳定性的变化，再由本机 Spark-X2.5 提出竞争性原因与人工核验步骤。不会自动停线、放行或剔除产品。

**当前状态**：可运行的本地原型，不是经工厂验证的工业安全系统。默认样本为合成 PCB 图像，软件扰动有明确标记。参考图像残差只是检测代理，不能当成真实缺陷分类器。原始构想保存在 `docs/original-proposal/`，其中历史宣传指标不代表实现结果。

## 已实现

- 合成样本、USB 摄像头、本地视频接入；基线校准与重置。
- 清晰度、亮度、对比度、曝光、噪声代理和图像配准；30 帧检测一致性窗口。
- 七类软件扰动实验；注入标签不进入模型提示词。
- **真实本地模型推理**，无 Mock 降级；结构化输出校验和错误提示。
- 单线程异步复核，监测不等待模型；基线改变后丢弃旧复核结果。
- SQLite 本机记录、原始响应、模型计时和 JSON 证据导出。
- 与模型快照绑定的人工复核结论；跨会话历史；低信号基线拦截与证据冲突提示。
- 桌面 / 手机界面，以及自动化测试、基准与提交材料生成脚本。

## 本机启动

在本目录 PowerShell 执行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start_model.ps1
powershell -ExecutionPolicy Bypass -File scripts/start_app.ps1
```

应用默认地址 `http://127.0.0.1:8501`，端口被占用时启动脚本自动改用下一个端口。模型服务仅监听 `127.0.0.1:11435`，与机器原有 `11434` 服务分离。

## 新机器复现

需要 Python 3.12 和 Ollama **0.34.1 或更高版本**。官方部署说明已归档在 `docs/sources/spark-official-readme.md`；安装时应复核运行时与显卡兼容性。本机实际使用 Ollama 0.35.1。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.venv\Scripts\python.exe scripts/download_model.py
powershell -ExecutionPolicy Bypass -File scripts/start_model.ps1
.venv\Scripts\python.exe run.py
```

`requirements-lock.txt` 由 `scripts/build_submission.py` 生成到项目目录，并包含在提交 ZIP 内。首次只拿到未构建的源码时，可先安装 `requirements.txt`，生成材料后再使用锁定文件复现。

4B 可选：

```powershell
.venv\Scripts\python.exe scripts/download_model.py --size 4b
powershell -ExecutionPolicy Bypass -File scripts/start_model.ps1 -Size 4b
```

在侧栏将模型名改为 `spark-drift:4b-q4` 并重新核验连接。两款模型都使用官方 GGUF Q4_K_M；下载脚本固定仓库版本，并核验官方清单的大小和 SHA-256。端侧运行上下文限制为 **4096 tokens**，不以官方最大 1M 上下文作为本机部署指标。

## 测试与证据

```powershell
.venv\Scripts\python.exe -X utf8 -m pytest tests -q
.venv\Scripts\python.exe -X utf8 scripts/benchmark.py
.venv\Scripts\python.exe -X utf8 scripts/benchmark.py --model spark-drift:4b-q4 --output artifacts/benchmark-4b.json
.venv\Scripts\python.exe -X utf8 scripts/test_ui.py
.venv\Scripts\python.exe -X utf8 scripts/test_ui.py --model spark-drift:4b-q4
.venv\Scripts\python.exe -X utf8 scripts/verify_device.py
```

浏览器测试使用已安装的 Microsoft Edge。需要先启动应用和模型服务。模型输出语义可能错误，严格 JSON 不等于正确诊断，规则和模型结论始终分别展示。

当前测量记录见 `artifacts/benchmark*.json`，界面流程见 `artifacts/ui-test.json`。早期误判保留在 `benchmark-initial-failure.json` 与 `benchmark-v1-failures.json`。小规模合成场景不能证明准确率、量产价值、模型不可替代性或节省成本。

当前两款模型的快速复核仍存在类别误判。固定提示词的 4B 思考模式对照在 2048 / 3072 token 预算内未生成有效答案，见 `artifacts/thinking-comparison*.json`；不把失败调用当成有效诊断。

摄像头在获得权限后能读帧，但最近取景接近均匀暗场，已被校准质量门拦截，见 `artifacts/device-camera.json`。这不代表完成了真实质检验证，需要检查遮挡、曝光和工位取景。没有保存摄像头图片或视频。

## 架构

```text
本地采集 -> OpenCV 指标 / 配准 -> 规则观测 -> SQLite
                       |
                       +-> 精简文本证据 + 操作员记录 -> 本地 Spark
                                                          |
                                               原因假设 + 人工验证步骤
                                                          |
                                               界面 / 原始输出 / JSON 导出
```

Spark-X2.5 是文本语言模型，本项目不宣称它直接理解图像。图像在本机转换为指标后参与模型复核。环境传感器、真实外部质检结果与 PLC 尚未接入。

## 提交材料

- `docs/submission.md`：材料清单、演示脚本、未验证事项。
- `docs/team_profile.yaml`：真实团队信息待填写。
- `docs/originality.md`：原创性与第三方使用声明草稿，待团队核验签署。
- `scripts/build_submission.py`：生成可编辑 PPT 与不含大模型权重的 ZIP。
- `docs/deployment.md`：部署、安全与故障排查。
- `docs/verification.md`：逐项验证证据、模型误判、思考模式失败与尚未证明的事项。

按所提供比赛文本中较早的 **2026 年 10 月 11 日** 安排准备。文本另列出 **2026 年 11 月 10 日 17:00**，必须向组委会确认，不推定延期。

## 开源与边界

使用现有项目代码，以及 OpenCV、Streamlit、Ollama、SQLite、Plotly 等组件。官方模型按 Apache-2.0 许可发布，各软件组件保留各自许可证。见 `docs/third_party.md`。未伪造团队履历、合作伙伴、客户数据、功耗、离线断网实测或 ROI。

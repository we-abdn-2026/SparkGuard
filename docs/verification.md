# 验证说明

验证分为软件行为、模型实验、设备采集和产线效果四个层级。通过软件测试不代表模型分类正确，合成场景与真实产线评估也不能相互替代。

## 软件验证

在已安装项目依赖的环境中执行：

```sh
python -m pytest tests -q
npm run build --prefix frontend
npm run format:check --prefix frontend
```

| 范围 | 覆盖内容 |
| --- | --- |
| 测量与规则 | 零基线、预热、配准可靠性、低信号拒绝、软件扰动 |
| 模型与证据 | 输出契约、推理失败留存、文本快照、证据冲突、过期结果 |
| API 与状态 | 连续采集、事件冻结、人工复核、基线重建、来源与会话边界 |
| 打包 | 白名单、依赖锁保留、敏感文件排除、PPT 结构与证据一致性 |

2026-10-08 的 React 迁移及本次冗余清理均运行了 72 项测试并通过。现有 Starlette TestClient 会产生一条关于 `httpx` 的上游弃用提示。测试结果仅适用于对应代码状态；后续修改应按影响范围重新验证。

## 浏览器验收

先启动专用合成演示实例，再执行：

```sh
python scripts/test_ui.py --url http://127.0.0.1:8501 --channel chrome
```

可用浏览器通道为已安装的 `chrome`、`msedge`，或通过 `python -m playwright install chromium` 安装的 `chromium`。脚本会操作当前合成会话，包括基线重建、扰动、人工记录和导出，应避免对正在使用的工作站执行。

2026-10-08 的 macOS arm64 验收使用 Python 3.12.13、Chrome 154，覆盖 1440 px 桌面与 390 px 手机布局。八组流程涉及采集与暂停、跨页面后台采集、图像放大、指标切换、事件与人工复核、筛选导出、基线门控、服务离线恢复和模型结果展示。

默认验收不调用真实模型。模型冲突、失败和原始响应的展示使用仅在测试网络层注入的夹具，不写入证据库。真实模型验收须显式启用：

```sh
python scripts/test_ui.py --url http://127.0.0.1:8501 --channel chrome --model-review --model spark-drift:4b-q4
```

新报告与截图默认写入 `artifacts/ui-react/`，该目录未纳入 Git。桌面事件页和手机基线页截图曾进行开发审阅，不代表目标工位操作人员验收。

## 源码包复现

`scripts/verify_package.py` 在隔离目录安装 Python 与 npm 锁定依赖、构建前端并执行后端测试。2026-10-08 的同机缓存复现完成了 39 个 Python 包、110 个 npm 包安装、React 构建及 72 项测试。

该记录验证源码包在新目录中的可复现性，不包含第二台设备、浏览器、摄像头或断网模型验证。报告为本地生成产物；操作方法见[提交材料](submission.md#源码包复现)。

## 已保留的历史证据

以下材料来自 React 迁移前的 Windows 实验。它们用于追溯模型与设备表现，不作为当前界面截图或当前版本测试结果。

| 文件 | 内容与限制 |
| --- | --- |
| `artifacts/benchmark.json`、`benchmark-4b.json` | 官方 1.7B / 4B 模型的合成场景输出、推理计时与运行信息 |
| `artifacts/benchmark-initial-failure.json`、`benchmark-v1-failures.json` | 早期失败与调试记录 |
| `artifacts/thinking-comparison*.json` | 固定提示词下思考模式的预算耗尽记录 |
| `artifacts/device-camera.json` | 相机读帧与低信号基线拒绝记录 |
| `artifacts/ui-test.json`、`artifacts/screenshots/` | 旧界面浏览器流程和截图 |
| `models/manifest*.json`、`docs/sources/` | 权重来源、固定版本与摘要信息 |

导入文档曾引用 `artifacts/test-results.xml`、`artifacts/package-verification.json` 和 `artifacts/submission/build-report.json`；这些历史报告未纳入当前仓库，不能仅凭旧文档表述引用其结果。

### 模型结果

历史 4B 快速模式每个合成场景调用一次：

| 场景 | 规则类别 | 模型类别 | 模型调用耗时 |
| --- | --- | --- | --- |
| 正常 | none | none | 5.20 s |
| 失焦 | optical | none | 2.50 s |
| 光照衰减 | illumination | optical | 3.32 s |
| 位置偏移 | mechanical | mechanical | 3.11 s |

同组场景的视觉分析 p50 约为 13.2–13.6 ms，需与模型调用耗时分别解释。模型耗时可能包含加载和排队；单次调用不能估计延迟分布或准确率。

失焦场景存在漏报，光照场景存在类别错误。这些样例参与过提示词调试，不属于独立盲测集。应用保留模型原始回答并提示可识别的证据冲突，但未提示冲突不代表结论正确。

4B 思考模式在 2048 和 3072 token 预算下均未返回有效最终答案，失败调用约耗时 24–42 s，因此未作为默认交互模式。

### 摄像头记录

历史 Windows 相机编号 0 可读取 640 × 480 图像，但场景亮度约为 7、对比度低于 0.1，基线质量检查拒绝了该取景。该记录证明读帧与质量门控，不证明完成了真实质检演示。摄像头像素与视频未被持久化。

## 模型与设备重测

```sh
python scripts/benchmark.py
python scripts/compare_thinking.py --input artifacts/benchmark-4b.json --model spark-drift:4b-q4
python scripts/verify_device.py --help
```

执行前检查脚本参数、模型连接和输出目标；部分脚本会覆盖同名实验材料。记录采集来源、软件扰动、权重版本、提示词及设备环境，保留失败样例。

## 待验证事项

- 有效工业场景、受控物理变化、独立缺陷标签与真实上游质检结果。
- 告警误报与漏报、模型相对规则的增益，以及操作员排查效率。
- 断网模型运行、实际功耗、长期采集稳定性与第二台设备复现。
- 目标工位屏幕和操作流程验收，以及最终提交材料的人工审阅。

项目定位仍为工程原型。下一步顺序见[开发路线](../ROADMAP.md)。

# Graphite 工作台

Spark Guard 使用 React、TypeScript 与 Recharts 实现本地工业视觉旁路工作台。图像与测量证据优先，模型假设和人工结论分别呈现，不提供生产设备控制。

## 页面与状态

- **监测工作台**：当前与基线图像、测量指标、规则变化、可切换趋势、单帧采样、定时监测、事件标记。后台持续采集，切换页面不暂停；暂停按钮明确终止采集。
- **事件复核**：规则变化自动留存事件，也可人工标记。冻结当前、前一帧及基线图像，保留来源与扰动标签；支持历史会话、人工核验与事件 JSON 导出。人工核验不依赖模型。
- **基线与漂移**：基线版本、逐样本指标分布、当前窗口对照、配准可靠性、重建与重置。分布对照是描述性分析，不声称统计显著性。
- **设置与演示**：合成样本、摄像头或本地视频路径，七类软件扰动，无基线取景预检、批次留存与独立标注、固定数据集发布，本地模型连接与会话证据导出。
- **回放评估**：历史回放、标签覆盖率与混淆矩阵、批次／来源分组、逐样本图像核对及同条件版本对比。报告按请求取证据快照，通过“刷新报告”纳入新采样；查询不触发采样或推理。

默认合成 PCB 无需摄像头或模型。图像由 DummyCamera 生成，指标由真实视觉链路计算；没有伪造的模型输出。故障保留错误，窗口预热保留“证据不足”，重建基线不会改写历史事件。

监测与基线页面展示告警周期、连续异常与恢复计数；基线页面另列逐帧质量门和拒绝原因，失败保留旧基线。事件详情区分初始冻结证据、周期内新增证据、规则恢复和切换导致的终止，人工结论单独保留。见[基线与告警可靠性](reliability.md)。

## 前后端职责

- React 管理页面、表单、筛选、图像放大与图表交互；约 900ms 轮询状态，事件详情约 1.5s 刷新。离线时保留最后数据并明确提示可能过期。
- FastAPI 每个进程管理一个本地工作站。采集、基线及模型任务在锁保护下修改；GET 查询不触发采样。只使用一个 worker。
- 所有浏览器标签共享同一采集会话与设备。关闭浏览器不停止后端采集；必须点“暂停监测”或关闭服务。
- 生产模式由 FastAPI 同源提供 `frontend/dist` 和 `/api`；开发模式由 Vite 将 `/api` 代理到本地后端。没有外部字体、CDN 或云端推理请求。
- 当前为本机单用户工具，无身份认证与多工位隔离。历史事件保留冻结图像，实时页呈现最新画面；趋势选点只选择历史指标，不冒充历史图像。

## 配色

| 语义 | 色值 |
| --- | --- |
| 页面／面板／悬停 | `#121416` / `#1B1E22` / `#252A30` |
| 边框 | `#343B44` |
| 主文字／次文字 | `#E8EDF2` / `#A7B0BC` |
| 交互强调 | `#FF8A3D` |
| 当前测量／正常 | `#4CC9A4` |
| 待核验／错误 | `#F2C45D` / `#F2747D` |
| 基线参照 | `#78A9FF` |

橙色用于选择与主要操作，告警使用状态文字配黄／红色。图像不套用主题滤镜。曲线用颜色、虚线和异常点标记共同区分。主题位于 `frontend/src/styles.css`，共享图像、指标和图表组件位于 `frontend/src/components.tsx`。

## 设计参考

以下是 2026-10-08 核对的参考位置。仅借鉴公开界面的信息组织与交互思路；未复制其源码、CSS、图片、标志或组件，也未增加这些平台作为依赖。配色、布局与 React 页面由本项目编写。固定仓库版本用于定位研究对象，不表示已运行该版本。

| 项目与固定版本 | 参考位置 | 借鉴范围 | 上游许可 |
| --- | --- | --- | --- |
| [FiftyOne](https://github.com/voxel51/fiftyone/tree/a5567d9827d5ac8c1bd77f353cbce88e5a1f78d2) | README、[官方 App 文档](https://docs.voxel51.com/user_guide/app.html)中的图像浏览与详情界面 | 深灰与橙色方向、图像中心布局、样本证据详情 | Apache-2.0 |
| [Plotly SPC 示例](https://github.com/plotly/dash-sample-apps/tree/ebabf377d3be3d08752d53dfd04d1a59d7d164f1/apps/dash-manufacture-spc-dashboard) | `README.md`、`app.py`、`img/screencapture1.png` | 指标选择、趋势与参考线 | MIT |
| [Evidently](https://github.com/evidentlyai/evidently/tree/34771fe41c08ca074d96a52aaf4a45cd640cbaf5) | README、[报告示意](https://github.com/evidentlyai/docs/blob/eb1630cdd80d31d55921ff4d34fc7b5e6e9c9f90/images/concepts/report_test_preview.gif) | 当前／参考对照、结果层级与证据不足提示 | Apache-2.0 |

原 Industrial-Defect-Detection-Quality-Control-System 的现有界面是 OpenCV 桌面窗口，dashboard 图片为展示示意，不作为 Web UI 实现依据。

## 验收

`tests/test_api.py` 验证 API、采集生命周期、事件与错误边界；`scripts/test_ui.py` 验证真实浏览器交互、下载和 390px 布局。默认浏览器验收不调用模型，真实模型须显式传入 `--model-review`。新证据写入 `artifacts/ui-react/`，不覆盖历史 Windows 模型截图。

基线与告警专项使用 `scripts/test_reliability_ui.py`，覆盖候选拒绝、旧基线保留、周期去重、连续恢复、新增证据导出、视频结束和检测缺失；证据写入 `artifacts/ui-reliability/`。

采集专项使用 `scripts/test_acquisition_ui.py`，覆盖无基线预览、保存当前像素、独立标注、不可变发布与回放、失败反馈和 390px 布局。操作流程按采集源、预检留存、样本回放组织，详见[采集说明](acquisition.md)。

跨批次编排位于采集和样本回放之间，按来源选择、图像核对、参考／评估列表、发布前检查组织。检查后的表单或源记录变化会失效；发布生成固定版本，不切换会话。`scripts/test_composition_ui.py` 验证过期检查拒绝与根身份保留；公开图像另用 `scripts/test_public_data_ui.py --manifest <清单>` 验证，不自动下载数据或调用模型。

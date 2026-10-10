# 工作台截图

当前界面来自独立合成工作空间的实际浏览器操作，包含六个页面及窄屏布局。截图用于说明操作与界面，不作为缺陷检测或模型效果证据。

采集环境为 macOS arm64、Python 3.12 与 Chrome，桌面宽 1440px、窄屏宽 390px。来源、采集版本、浏览器检查项、前端输入和截图摘要保存在[截图清单](../artifacts/delivery-ui/report.json)。截图中 macOS／arm64 是当时后端设备的探测结果，不是固定的平台配置；文件存在、服务连接、自检和视觉加载按实际状态分别展示。

## 页面索引

| 页面 | 查看内容 | 截图 |
| --- | --- | --- |
| 监测工作台 | 当前采样对照及历史帧测量、留存图像与事件联动 | [当前采样](../artifacts/delivery-ui/monitor.png) · [窄屏](../artifacts/delivery-ui/monitor-mobile.png) · [历史帧](../artifacts/delivery-ui/monitor-selected-desktop.png) · [历史帧窄屏](../artifacts/delivery-ui/monitor-selected-mobile.png) |
| 事件复核 | 冻结图像、测量事实、事件队列与人工核验入口 | [桌面](../artifacts/delivery-ui/review.png) |
| 基线与漂移 | 基线信息、指标分布与变化分析 | [桌面](../artifacts/delivery-ui/baseline-desktop.png) |
| 回放评估 | 尚未建立回放时的空状态与操作入口 | [桌面](../artifacts/delivery-ui/evaluation-desktop.png) |
| 本地模型 | 四个任务分区、候选资产与独立本机设备概览 | [日常运行](../artifacts/delivery-ui/models-desktop.png) · [模型部署](../artifacts/delivery-ui/models-模型部署-desktop.png) · [维护诊断](../artifacts/delivery-ui/models-维护诊断-desktop.png) · [维护窄屏](../artifacts/delivery-ui/models-维护诊断-mobile.png) |
| 采集与维护 | 采集预览、样本回放、证据维护及六步引导 | [引导](../artifacts/delivery-ui/settings-操作引导-desktop.png) · [引导窄屏](../artifacts/delivery-ui/settings-操作引导-mobile.png) · [采集预览](../artifacts/delivery-ui/settings-采集预览-desktop.png) · [采集窄屏](../artifacts/delivery-ui/settings-采集预览-mobile.png) · [样本与回放](../artifacts/delivery-ui/settings-样本与回放-desktop.png) · [证据维护](../artifacts/delivery-ui/settings-证据与维护-desktop.png) |

## 监测与复核

![合成失焦观测与当前／参考图像](../artifacts/delivery-ui/monitor.png)

![事件图像与测量事实](../artifacts/delivery-ui/review.png)

本轮没有调用语言模型或物理摄像头。事件复核截图展示实际测量事实，未生成模型回答；不同页面拍摄于操作流程的不同阶段，帧数与事件状态可能不同。

## 更新截图

先构建前端，再用项目虚拟环境执行：

```sh
npm run build --prefix frontend
python scripts/test_delivery_ui.py --output artifacts/ui-workstation
```

脚本需要本机 Chrome，创建独立数据库、随机端口和受管服务，检查流程、下载、草稿、失败重试、键盘操作及六页布局。完成后正常关闭服务，不操作日常工作空间。文字边界、模型全部分区及展开后的采集／编排也会检查；横向表格另测键盘滚动。输出目录必须不存在，原截图不会被覆盖。

更新时选择与文档有关的 PNG，核对前端输入及截图摘要并实际查看代表图像，再更新清单与索引。运行凭据、数据库和会话导出不纳入截图目录；旧 Windows 界面和模型基准继续作为历史记录保留。

完整操作回归可使用 `python scripts/test_workstation_ui.py --output artifacts/ui-regression`；每个流程独立创建合成数据库和随机端口。可用 `--suite workflow|acquisition|datasets|composition|evaluation` 单独复测失败模块，不重复消耗已有证据。

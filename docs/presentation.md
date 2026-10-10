# PPT 截图索引

精选 8 张当前 React 界面截图，位于 [`artifacts/presentation-ui/`](../artifacts/presentation-ui/)。截图来自同一台 macOS / arm64 电脑上的两个独立演示工位；PCB 图像和扰动为合成演示，指标由实际处理链路计算。未使用摄像头或真实 PLC，不作为现场缺陷检测、跨设备部署或效果验收证据。

| 图片 | 建议用途 | 可直接使用的图注 |
| --- | --- | --- |
| [01 监测工作台](../artifacts/presentation-ui/01-monitor.png) | 产品总览；替换旧 PPT 第 7 页历史界面 | 对照当前与参考图像，在工位侧计算成像指标并留存变化事件。 |
| [02 基线与漂移](../artifacts/presentation-ui/02-baseline.png) | 技术流程：参考与变化 | 固定参考基线，结合测量对照、趋势和样本分布追踪变化。 |
| [03 事件证据](../artifacts/presentation-ui/03-review-evidence.png) | 技术流程：冻结与追溯 | 冻结事件、基线与前一采样图像，使复核对应发生时的测量事实。 |
| [04 复核入口与人工结论](../artifacts/presentation-ui/04-review-decision.png) | 人工留证；配合第 6 页讲解职责划分 | 模型原因假设与人工结论分别呈现；暂无模型回答时，仍可保存证据不足的人工判断。 |
| [05 模型部署与设备](../artifacts/presentation-ui/05-model-deployment.png) | 模型工程与用户维护 | 用户可准备官方模型文件、选择候选并查看后端设备资源；切换须通过推理验证。 |
| [06 模拟停线](../artifacts/presentation-ui/06-line-control.png) | 工程边界与控制闭环 | 连续有效规则触发软件模拟停线，保存命令反馈并等待人工复位；未接 PLC。 |
| [07 多工位总览](../artifacts/presentation-ui/07-fleet-overview.png) | 多工位使用流程 | 统一入口查看两个独立工位的采集、模型和模拟产线状态。 |
| [08 集中待办](../artifacts/presentation-ui/08-fleet-inbox.png) | 多工位协作与追溯 | 按工位汇总待人工复核事件，直接进入原始会话与事件证据。 |

建议正文优先选 **01 → 03 → 04 → 07 → 06**，其余用于技术展开或附录。一页一张主图，按原比例缩放；保留来源、状态与模拟标识。第 05 图是独立演示工位的文件准备界面，文件尚未下载，不代表本机没有已部署的模型。第 04 图没有模型回答；本轮对现有 Spark 1.7B 服务的额外真实调用返回 HTTP 500，未作为成功回答素材。精选图使用未连接模型的独立工位演示人工留证，不宣称推理成功。

采集版本、浏览器、源文件与构建摘要、逐图尺寸和模型来源见 [`report.json`](../artifacts/presentation-ui/report.json)。旧 PPT 本轮未改写；引用本批素材时，需同步替换其中的历史界面说明。

## 重新采集

在项目虚拟环境中安装锁定依赖并构建前端后执行；两个输出目录必须不存在，避免覆盖既有素材。需要本机 Chrome。默认不调用模型；已有本地服务时，显式指定 `--model-endpoint http://127.0.0.1:11435`，只连接和复核，不启停该服务。

```sh
python scripts/capture_presentation_ui.py \
  --output artifacts/presentation-ui-new \
  --review-output /tmp/spark-presentation-review-new \
  --model-endpoint http://127.0.0.1:11435
```

脚本使用临时账号、数据库与随机端口，完成后关闭自己的工位进程。桌面及 390px 检查图只供逐张审阅，不纳入素材集；重新采集后应核对文字、间距、裁切及模型错误提示，再替换精选图和清单。

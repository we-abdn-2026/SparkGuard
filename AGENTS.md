# Spark Guard 项目契约

## 产品边界

- 工业视觉监测与旁路复核台，新增软件模拟自动停线；实际 PLC 未接入，不自动放行或剔除。语言模型只提供原因假设，不能直接触发控制命令。
- Spark 接收文本指标；参考残差检测是演示代理。合成扰动、真实采集和真实缺陷标签必须区分。
- 模型错误、证据冲突和证据不足须保留；不得用默认正常结果替代推理失败。

## 当前开发重心

- 优先可视化与交互、后端及模型工程，执行顺序以 `ROADMAP.md` 为准。检测效果、复核质量、性能基准与指标报告留到工作流完善后集中评估，不在每个模块串行追加实验。
- 功能测试、构建、错误处理、模型身份与数据完整性检查仍随实现完成；必要真实调用只用于确认工程接口可用。保留历史实验及已观察身份，不放宽既有协议或宣称尚未完成的效果验收。

## 任务入口

- 产品与运行说明：`README.md`、`SUMMARY.md`。
- Git 跟踪范围、基线缺失项与验证边界：`docs/repository.md`。
- 模拟产线控制：`src/line_control.py`、`frontend/src/LineControlPanel.tsx`、`docs/line-control.md`；默认关闭，连续有效帧触发，停线锁定、人工复位；命令先留证再执行，未知反馈不称成功，重启不重发或重新启用。只注册模拟适配器，实际设备须另有协议与反馈契约。模拟故障独立线程等待、不持采集锁，关闭保存未知；命令历史按索引游标分页，人工确认不改写原反馈或发送新命令。
- 远程账号与审计：`src/remote_identity.py`、`src/remote_access.py`、`frontend/src/RemoteAdminPanel.tsx`；个人角色由后端逐请求授权，账号变更撤销会话，服务密钥与浏览器账号隔离；先写审计再执行，不保存请求正文，HTTP 接受不冒充异步终态，未知结果不自动重发。
- 多工位与远程：`src/fleet.py`、`src/remote_access.py`、`frontend/src/WorkspaceEntry.tsx`、`scripts/serve_remote.py`、`docs/remote-workstations.md`；每工位独立证据／模型，身份核对先于执行，写操作不自动重试，浏览器草稿按工位隔离。
- 单端口双工作区：`src/api/app.py`、`src/api/profiles.py`、`frontend/src/ApiScope.tsx`、`docs/quickstart.md`；默认 8501，生产 `/api/*` 保留冻结契约，管理员专用 `/api/lab/*` 选择独立 Lab 引擎与数据库／锁，资产库共享，回放／基线／事件／评估／研究隔离；实验基线与事件只读。UI 使用五项产线导航和六项研发导航，删除重复说明；动态错误与证据不足保留。
- 前端与 API：`frontend/src/`、`src/api/`；启动入口 `run.py`。
- 安装与后台生命周期：`scripts/prepare_workstation.py`、`scripts/workstation.py`、`src/app_runtime.py`、`docs/quickstart.md`；实时认证控制器授予进程权限，历史 PID 不可接管，受管入口遇端口占用失败。
- 操作引导与当前界面证据：`src/workflow.py`、`frontend/src/WorkflowGuide.tsx`、`docs/workflow.md`、`scripts/test_delivery_ui.py`；引导只读派生，不触发采样或推理；仅保留监测工作台桌面／窄屏图，清单保留前端输入、采集版本和来源，历史截图不代表当前界面。
- 工作台维护：`src/llm/tasks.py`、`src/storage.py`、`frontend/src/MaintenancePanel.tsx`、`docs/operations.md`；任务终态与重启中断保留，不自动重发；SQLite 在线快照，恢复只写新数据库，不覆盖原证据。
- 采集与处理：`src/inspection/`、`src/pipeline.py`、`src/monitoring/`。
- 采集预检与留存：`src/acquisition.py`、`frontend/src/AcquisitionPanel.tsx`、`docs/acquisition.md`；预览不计入监测，显式留存保存像素，发布不修改既有版本。
- 样本与回放：`src/datasets.py`、`src/api/service.py`、`docs/datasets.md`；独立标签与采集描述不得进入模型快照。
- 跨批次编排：`src/composition.py`、`src/dataset_checks.py`、`docs/composition.md`；保留根来源身份，发布重验检查摘要，名称和公开分区不证明现场批次隔离。
- 公开图像实验：`scripts/prepare_visa.py`、`scripts/benchmark_public_data.py`、`docs/public-data.md`；数据与报告不入源码包，独立异常分数不冒充检测置信度或真实工位验收。
- 视觉异常检测：`src/inspection/padim.py`、`src/inspection/alignment.py`、`scripts/run_padim.py`、`docs/visual-detector.md`；PyTorch 为可选依赖，拟合与阈值标定隔离，训练末批不能读入评估图像；原图监测与检测器对齐独立，分数按 v2 协议接入。
- 视觉验证与模型配方：`src/inspection/vision_model.py`、`scripts/run_pose_study.py`、`scripts/run_condition_study.py`、`docs/vision-validation.md`；排除已观察图像，软件变换保留根身份且不增加真实样本分母，拒绝摘要／方法版本不匹配的模型。
- 视觉研发验收：`src/acceptance.py`、`scripts/compare_visual_methods.py`、`scripts/validate_visual_release.py`、`docs/vision-acceptance.md`；固定门槛先于评估，验证选择与最终集单次消费隔离，未通过／样本不足不得宣称验收；真实域由 `scripts/run_domain_study.py` 评估，软件视图与公开域均不替代工位证据。
- 实时视觉：`src/inspection/runtime.py`、`frontend/src/VisionPanel.tsx`；独立进程、单帧在途、超时终止与显式重载，不回退代理；模型切换清除基线，暂停允许已提交帧完成留证；`scripts/serve_acceptance.py` 为独立临时数据库验收入口。
- 视觉资产：`src/inspection/catalog.py`；固定配方完整校验并复制、版本幂等、显式加载与保存配置恢复；登记不改变基线，重启不自动启用，最近配置不冒充运行状态。
- 外部质检：`src/inspection/results.py`、`docs/inspection-results.md`；按样本和图像摘要对齐，缺失／失败／超时不得回退代理或补成正常。
- 回放评估：`src/evaluation.py`、`docs/evaluation.md`；标签只用于离线核对，缺失与证据不足保留分母，代理／合成／真实采集须明确标识。
- 用户模型管理：`src/llm/management.py`、`src/llm/runtime.py`、`frontend/src/ModelPage.tsx`；`src/llm/deployment.py` 统一平台能力与运行时发现，`preparation.py` 管理官方文件续传和原子发布，`validation.py` 负责真实推理切换门；`policy.py` 定义有界策略，自动恢复禁止接管外部服务或重发复核；前端消费后端计划；CLI 与页面共用进程所有权，禁止从历史 PID 接管／停止外部服务；配置随数据库隔离，健康探测与部署任务不持锁阻塞采集。
- 本地 Spark 部署：`scripts/install_model_runtime.py`、`scripts/start_model.py`；真实并行复核验收 `scripts/validate_local_review.py`，需独立模型服务与公开图像／视觉配方，不打开摄像头。
- 集中模型维护与横向诊断：`src/fleet_jobs.py`、`src/fleet_maintenance.py`、`src/fleet_diagnostics.py`、`src/fleet_canary.py`、`frontend/src/FleetPage.tsx`、`frontend/src/FleetModelPanel.tsx`；逐工位意图先留存，任务身份核验，不自动重发；登记变更不转移旧任务，未知结果须人工核对。跨工位差分诊断仅提供候选排查线索，离线／未建基线工位排除在对比分母外且严格隔离真实采集与合成演示组；金丝雀分批发布须经阶段健康与推翻率门禁后显式推进，异常立即熔断，重启暂停不重发，回滚跳过在途或未知状态工位。`src/inspection/transfer.py` 有界传输完整视觉配方，核验包摘要和原资产身份，登记不自动启用。
- 模型与证据：`src/llm/`、`src/storage.py`、`models/manifest*.json`。
- 历史与空间维护：`src/workspace.py`、`frontend/src/MaintenancePanel.tsx`、`docs/operations.md`；分页／关联查询不截断，归档先逐项核验再释放，当前会话受保护；受管 ZIP 与 SQLite 快照范围不同，恢复只写新目录，关闭模型自动动作，不含外部运行时和语言模型缓存。
- 视觉资产维护与研发部署：`src/inspection/catalog.py`、`deployment_assets.py`、`release_deployment.py`、`patch_memory_visual.py`、`advanced_visual.py`；原部署 v1、封存适配 v2、稠密记忆库 v3（`dense-patch-memory-v1`）与分层收缩／几何裁剪候选 v4（`stratified-shrinkage-padim-v1`，支持矩形／多边形 `640×480` 原生裁剪后缩放及坐标逆映射）独立注册，保留阈值、ROI、统计与封存身份，不消费最终图像；免重训误报消除（`src/api/routers/vision_adaptation.py`）仅限管理员对人工确认 `false_alarm + ok` 的冻结原图发起，必须经影响预览后生成带 `parent_model_id` 的全新不可变资产版本并支持一键回滚，严禁原地改写父版本。加载检查源码与依赖版本，运行版本禁止修复／卸载，受损及回收副本保留。共用诊断入口：`src/diagnostics.py`、`scripts/diagnose_workstation.py`。
- 空间语义、有界取证与工位故障记忆（CBR）：`src/inspection/spatial_evidence.py`、`src/fault_cases.py`、`src/llm/review_v2.py`、`src/llm/rca_tools.py`、`src/api/routers/fault_cases.py`、`src/api/routers/rca_tools.py`；空间证据与外置 `heatmap` PNG 旁路保分提取（不改动原检测分数／阈值与 `src/monitoring/*.py` 测量身份，跨帧 `spatial_iou` 仅作候选观测线索并在换上下文或失败帧重置）；生产复核使用 `spark-spatial-cbr-v2` 联合空间／时序预测／CBR 消歧且不改动 v1 冻结提示词；本地 Agentic RCA 仅执行白名单只读取证且未接入外部多模态时显式返回 `unavailable`；仅经确认变化、有效处置与已恢复核验的事件可入 `fault_cases`，检索严格隔离真实采集与合成样本。
- 班次交接简报与合规审计包：`src/shift_briefing.py`、`src/compliance_audit.py`、`src/api/routers/shift_briefing.py`、`src/api/routers/compliance_audit.py`；按基线代次、漂移类型与来源域聚类班次异常周期（不跨基线重建或工况切换合并），保留事件 ID 与 `briefing_sha256`；合规审计 ZIP 无损校验冻结图像、事件账本、人工签名、模型与记忆库派生谱系及模拟停线链，生成端与 `verify_compliance_audit_package()` 双重核验 SHA-256 清单。
- 复核效果：`src/review_study.py`、`scripts/compare_review_methods.py`、`scripts/run_review_experiment.py`、`frontend/src/ReviewStudyPanel.tsx`、`docs/review-evaluation.md`；生产提示词白名单复用、数值核对不代替模型回答，历史配方按封存版本验证；独立 Qwen 研究模型固定身份并使用独立服务，不进入日常模型候选；留出实验声明已观察根且单次消费，人工未评不得补成安全，软件类别对照不称现场验收。
- 提交打包：`scripts/build_submission.py`、`scripts/verify_package.py`、`tests/test_submission.py`。

## 验证

- 后端：`python -m pytest tests -q`；前端：`npm run build --prefix frontend`、`npm run format:check --prefix frontend`。
- 模型、浏览器与摄像头验证按 `docs/verification.md` 和 `docs/deployment.md` 执行，并说明实际硬件与范围。
- React 构建产物由 FastAPI 同源托管，每个边缘单 worker；默认本机入口仅 loopback，远程入口必须显式认证并核对工位身份。标签页共享工作站，切页和关闭浏览器不会暂停采集。默认合成演示不依赖模型；历史测试记录不能算作当前验证。
- 前端改动须逐页／逐分区查看实际桌面与窄屏截图，检查文字与操作区内边距、换行、对齐及状态；功能通过和无横向溢出不能替代视觉检查。隔离回归入口 `scripts/test_workstation_ui.py`，截图与布局检查 `scripts/test_delivery_ui.py`。
- PPT 专用截图：`scripts/capture_presentation_ui.py`、`docs/presentation.md`、`artifacts/presentation-ui/`；仅跟踪 8 张精选图和来源清单，逐张审阅桌面与窄屏临时检查图。合成输入与可选真实文本复核分别标识；不改写 PPT，不接摄像头或真实 PLC，不启停已有模型服务。
- 生成脚本会覆盖证据、PPT ；运行前检查目标，提交前审阅这些差异。
- 实际参考外部代码时记录仓库、固定版本、文件、使用方式及许可，不以项目名称推定实现或授权。

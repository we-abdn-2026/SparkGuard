# Spark Guard 项目契约

## 产品边界

- 工业视觉质检旁路复核台；仅提供观测、原因假设和人工核验，不自动停线、放行或剔除。
- Spark 接收文本指标；参考残差检测是演示代理。合成扰动、真实采集和真实缺陷标签必须区分。
- 模型错误、证据冲突和证据不足须保留；不得用默认正常结果替代推理失败。

## 任务入口

- 产品与运行说明：`README.md`、`SUMMARY.md`。
- Git 跟踪范围、基线缺失项与验证边界：`docs/repository.md`。
- 采集与处理：`src/inspection/`、`src/pipeline.py`、`src/monitoring/`。
- 模型与证据：`src/llm/`、`src/storage.py`、`models/manifest*.json`。
- 提交打包：`scripts/build_submission.py`、`scripts/verify_package.py`、`tests/test_submission.py`。

## 验证

- 完整依赖与源码恢复后：`python -m pytest tests -q`。
- 模型、浏览器与摄像头验证按 `docs/verification.md` 和 `docs/deployment.md` 执行，并说明实际硬件与范围。
- UI 入口为 `src/ui/app.py`；监测源码已恢复为 `.py`。默认合成演示不依赖模型服务，不能将历史测试记录算作当前验证。
- 生成脚本会覆盖证据、PPT 或依赖锁；运行前检查目标，提交前审阅这些差异。
- 实际参考外部代码时记录仓库、固定版本、文件、使用方式及许可，不以项目名称推定实现或授权。

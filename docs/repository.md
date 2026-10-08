# 仓库维护

## 目录职责

| 路径 | 职责 |
| --- | --- |
| `frontend/` | React 页面、共享组件、主题、构建配置与 npm 锁文件 |
| `src/api/` | 本地 REST API、工作站生命周期与采集调度 |
| `src/pipeline.py` | 基线、测量快照、事件和异步模型复核 |
| `src/inspection/` | 相机、视频、合成图像与软件扰动 |
| `src/monitoring/` | 成像质量、配准、检测一致性与规则观测 |
| `src/llm/` | Ollama 客户端、输出契约、解析和证据冲突检查 |
| `src/storage.py` | SQLite 证据记录与查询 |
| `config/`、`models/` | 运行配置、模型来源清单及 Modelfile |
| `scripts/`、`tests/` | 部署、评估、打包、复现与自动化测试 |
| `docs/`、`artifacts/` | 项目文档、来源快照及经选择保留的实验材料 |

提示词由 `src/pipeline.py` 的 `review_snapshot` 构建。当前推理通过 Ollama HTTP 接口完成，不依赖 PyTorch 或 Transformers。

## 文件跟踪

Git 跟踪源码、测试、配置模板、依赖锁、模型来源清单、文档和经审阅的历史证据。不跟踪虚拟环境、`node_modules`、构建产物、密钥、模型权重、运行数据库、日志与临时下载。

`artifacts/` 采用显式白名单。新增实验记录须检查数据来源和敏感信息后纳入版本控制；被忽略的本地报告不会随仓库分发。历史 JSON 保留原始字节，避免换行转换破坏记录中的关联哈希。

本仓库于 2026-10-06 从既有文件夹建立 Git 历史。导入提交不代表原始开发过程或权属证明。导入时缺失的 UI 与监测源码已完成恢复及 React 迁移，旧实现可通过 Git 历史追溯。

## 依赖维护

Python 直接依赖定义在 `requirements.txt`，解析结果保存在 `requirements-lock.txt`：

```sh
uv pip compile requirements.txt --python-version 3.12 --universal --output-file requirements-lock.txt
```

前端依赖定义在 `frontend/package.json`，精确版本由 `frontend/package-lock.json` 锁定。安装使用 `npm ci --prefix frontend`；更新依赖后应提交清单与锁文件，并验证构建。

依赖锁应从项目声明解析，不从包含无关软件包的开发环境整体导出。

## 变更验证

从最新 `main` 创建短期分支。提交前审阅差异，并根据影响面执行：

```sh
python -m pytest tests -q
npm run build --prefix frontend
npm run format:check --prefix frontend
git diff --check
```

界面行为变化另行执行浏览器验收；涉及模型和硬件的变更按[验证说明](verification.md)记录实际环境与未覆盖项。

## 打包与生成文件

Git 跟踪范围与源码 ZIP 白名单分别管理。`scripts/build_submission.py` 收集 Python、PowerShell、前端源码、构建配置、锁文件、文档及精选证据；不包含 `node_modules`、`frontend/dist`、运行数据库和权重。解包后仍需安装依赖并构建前端。

打包保留已审阅的依赖锁，但会覆盖目标 PPT 和 ZIP。模型基准、摄像头验证及 PPT 渲染也会生成或覆盖证据；执行前检查脚本参数与输出路径。复现流程见[提交材料](submission.md)。

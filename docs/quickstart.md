# 安装与日常启动

服务运行在后端电脑，仅供本机浏览器使用。需要 Python 3.12；首次构建需要 Node.js 22.12+。构建后日常运行不需要 Node 服务。

## 首次准备

```sh
python scripts/prepare_workstation.py --check
python scripts/prepare_workstation.py
```

准备入口创建或使用项目内 `.venv`，安装锁定 Python 依赖、检查冲突、安装 npm 锁定依赖并构建前端。现有非 3.12 虚拟环境会被拒绝，不删除或替换。可加 `--vision` 安装固定视觉依赖；不隐式下载模型或视觉权重。

已手工安装的环境继续支持 `python run.py` 前台运行。准备脚本依赖 Python 标准库，故可在安装项目依赖前执行。

## 受管后台运行

以下 `python` 指 `.venv` 中的解释器：macOS／Linux 为 `.venv/bin/python`，Windows 为 `.venv\Scripts\python.exe`。

```sh
python scripts/workstation.py start
python scripts/workstation.py status
python scripts/workstation.py restart
python scripts/workstation.py stop
```

默认地址 `http://127.0.0.1:8501`。前台和受管入口端口占用时均明确失败，不顺延；同参数重复启动返回当前受管实例。控制器持有实际子进程，认证状态与实例身份均核验；停止通过私有本机请求触发正常退出，清理应用自建模型。历史 PID、过期文件及未知服务不能用于接管。意外退出记录保留，控制器离线不计运行。

Windows `scripts/start_app.ps1` 调用同一管理入口。关闭终端或浏览器不停止后台采集；先在页面暂停，或执行 `stop`。日志有界轮转；`runtime/workstation-<端口>.json` 含控制器凭据，不应分享。

## 独立演示工作空间

页面完整操作引导及合成演示步骤见[从准备到留证](workflow.md)。

```sh
python scripts/workstation.py start --port 8505 --database data/demo/evidence.db
```

数据库、样本、视觉资产及模型配置随目录隔离；官方语言模型权重和运行时缓存仍属于设备资源。演示不要启用模型自动启动，也不要同时争用日常 11435 服务。停止或重启该实例时保留 `--port 8505`，未指定数据库将继续使用已保存路径。相同端口传入不同数据库会被拒绝。

## 单端口双工作区

日常入口统一为 `http://127.0.0.1:8501`。管理员在顶栏切换“产线监测”和“研发实验台”，无需启动另一个服务。`run.py`、`workstation.py` 与 `serve_remote.py` 的工位端口默认均为 8501；显式 `--port` 仅用于另一个独立工位或隔离演示。

| 所有权 | 产线监测 | 研发实验台 |
| --- | --- | --- |
| API | 原 `/api/*`，保留既有 82 个端点 | `/api/lab/*` |
| 默认证据数据库 | `data/db/drift_monitor.db` | `data/lab/lab.db` |
| 会话、基线、事件、评估、复核研究 | 生产实例持有 | 独立 Lab 实例持有 |
| 采集 | 实时或合成演示 | 仅固定数据集回放 |
| 样本资产 | DatasetStore、ResultStore、AcquisitionStore 由两个实例共享 | 生产留存发布后直接可用 |

传入 `--database /path/evidence.db` 时，Lab 自动使用 `/path/evidence-lab/lab.db`，不会在生产目录打开第二个证据库。`.spark-profile.json` 校验生产／Lab 目录归属，禁止通过软链、硬链接或修改路径混用数据库；不删除标记来切换用途。现有证据不迁移、不重写。

Lab 启动不打开摄像头、合成源或模型健康恢复，不生成预热帧与基线。导入后用 `POST /api/lab/replay` 建立固定回放，`POST /api/lab/replay/step` 单步推进，或通过 `/api/lab/capture` 的 `start`／`pause` 连续回放与暂停。独立线程和锁不会占用产线采集锁。两侧维护屏障也分别生效。实验基线和实验事件只读，不能发起现场模型复核或人工改写。

远程工位例如：

```sh
python scripts/workstation.py start --mode edge --origin http://127.0.0.1:8501 --token-file /path/to/key
# 前台运行时使用下列入口，二选一
python scripts/serve_remote.py edge --origin http://127.0.0.1:8501 --token-file /path/to/key
```

本机管理员与远程管理员的 `/api/access` 返回 `capabilities.lab: true`。viewer／operator 不显示实验台入口，直接访问任何 `/api/lab/*` 都返回 403。Fleet 的 `/stations/<id>/api/access` 将边缘能力与个人角色取交集，代理 Lab 请求同样拒绝非管理员。远程导入仍受对应工位的 `imports/` 白名单限制。Fleet 是集中管理应用，工位内的两个工作区共享一个工位端口。

显式 `--profile lab` 仍保留旧离线服务的脚本兼容入口，默认也为 8501；新日常流程不使用该入口。不同服务档案不得用 `restart` 接管原实例，须先显式停止再启动，受管实例身份规则不变。

## 无网络准备

先在匹配目标系统、架构与 Python 版本的环境准备 wheelhouse 和 npm 缓存，再执行：

```sh
python scripts/prepare_workstation.py --offline --wheelhouse /path/to/wheels --npm-cache /path/to/npm-cache
```

离线模式明确禁用 pip 索引与 npm 网络获取；缺少包则失败，不自动联网补齐。可选视觉依赖也需包含在缓存中。该命令只准备依赖与构建；GGUF、Ollama 运行包和视觉权重需另行准备并按固定清单校验。离线准备不代表已经完成断网推理验证。

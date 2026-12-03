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

默认地址 `http://127.0.0.1:8501`。此入口端口占用时明确失败，不顺延；同参数重复启动返回当前受管实例。控制器持有实际子进程，认证状态与实例身份均核验；停止通过私有本机请求触发正常退出，清理应用自建模型。历史 PID、过期文件及未知服务不能用于接管。意外退出记录保留，控制器离线不计运行。

Windows `scripts/start_app.ps1` 调用同一管理入口。关闭终端或浏览器不停止后台采集；先在页面暂停，或执行 `stop`。日志有界轮转；`runtime/workstation-<端口>.json` 含控制器凭据，不应分享。

## 独立演示工作空间

页面完整操作引导及合成演示步骤见[从准备到留证](workflow.md)。

```sh
python scripts/workstation.py start --port 8505 --database data/demo/evidence.db
```

数据库、样本、视觉资产及模型配置随目录隔离；官方语言模型权重和运行时缓存仍属于设备资源。演示不要启用模型自动启动，也不要同时争用日常 11435 服务。停止或重启该实例时保留 `--port 8505`，未指定数据库将继续使用已保存路径。相同端口传入不同数据库会被拒绝。

## Edge 与独立 Lab

无参数启动继续使用兼容全量工作台 `workstation`（8501，`data/db/drift_monitor.db`）。产品档案由后端选择，浏览器不能通过地址参数、请求头或 API 切换。

```sh
python scripts/workstation.py start --profile edge
python scripts/workstation.py start --profile lab
python scripts/workstation.py status --profile lab
python scripts/workstation.py stop --profile lab
```

Lab 默认地址 `http://127.0.0.1:8502`，独立数据库 `data/lab/lab.db`；可用 `--port`／`--database` 指定另一新目录。Lab 不打开相机或合成源，不自动写基线或 12 帧演示数据，不启动连续采样和模型自动健康／恢复线程。未导入数据时证据会话为空。固定回放先调用 `POST /api/replay` 选择数据集，再逐次调用 `POST /api/replay/step` 执行一帧；随后使用既有导出、评估和比较入口。Lab 没有 `/api/capture`、源切换、扰动与模拟停线路由。前端按档案和动作能力展示将在 Slice 11 接入；本切片现有全量界面可能仍显示已卸载的操作，以后端 `/api/access` 的 `profile` 和 `capabilities` 为准。

运行目录的 `.spark-profile.json` 绑定 Lab 或产线域，不删除标记来切换用途。Edge／Workstation 与 Lab 禁止共用数据库或相邻资产目录；Lab 拒绝默认生产目录及未标记的旧数据库／非空目录，请在新目录启动后通过数据集／结果包／研究报告显式导入。生产旧目录仍可纳管，原证据不迁移、不重写。同端口切换 profile 必须先显式 `stop --port <原端口>`，再用另一目录启动；`restart` 拒绝切换运行中的 profile。不同 profile 启动不会接管原进程。

工厂调用 `create_app(..., profile="lab")` 或环境变量 `SPARK_PROFILE=lab` 同样有效，显式参数优先；`SPARK_DATABASE` 若指向生产目录会使 Lab 拒绝启动。前台入口也支持 `python run.py --profile lab`。受管启动会把档案写入 receipt，并与实时控制器和健康检查核对。

远程认证部署仍使用原传输入口，例如：

```sh
python scripts/workstation.py start --mode edge --profile lab --origin http://127.0.0.1:8502 --token-file /path/to/key
python scripts/serve_remote.py edge --profile lab --origin http://127.0.0.1:8502 --token-file /path/to/key
```

这两条命令是受管／前台两种启动方式，选择一种。`--mode edge` 表示带认证的工位传输，`--profile lab` 决定产品路由与生命周期；Fleet 继续使用独立应用，不能套用 Lab 档案。远程文件导入仍受 `imports/` 白名单和管理员权限约束。operator 的诊断读取、日常取景预检能力和配置／维护写权限分别返回；既有 82 端点角色授权不变。

## 无网络准备

先在匹配目标系统、架构与 Python 版本的环境准备 wheelhouse 和 npm 缓存，再执行：

```sh
python scripts/prepare_workstation.py --offline --wheelhouse /path/to/wheels --npm-cache /path/to/npm-cache
```

离线模式明确禁用 pip 索引与 npm 网络获取；缺少包则失败，不自动联网补齐。可选视觉依赖也需包含在缓存中。该命令只准备依赖与构建；GGUF、Ollama 运行包和视觉权重需另行准备并按固定清单校验。离线准备不代表已经完成断网推理验证。

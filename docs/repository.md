# Git 仓库与导入基线

本仓库于 2026-10-06 从已有文件夹建立版本控制。此前没有 `.git`，因此首个提交仅记录导入时的文件状态，不代表原始开发历史，也不能用于推断代码作者或第三方授权。

## 跟踪范围

保留业务源码、测试、脚本、配置模板、依赖清单、文档、模型来源清单与 Modelfile。现有基准 JSON、三张界面截图及 PPT 草稿作为历史交付证据纳入版本控制；新证据须审阅内容并显式加入 `.gitignore` 白名单。

不跟踪虚拟环境、Python 缓存、系统与编辑器状态、密钥、本地配置、模型权重与 Ollama 缓存、运行数据库、上传素材、日志、临时下载、ZIP 和隔离复现目录。忽略规则不删除本地文件，也不保护已经跟踪文件里的敏感内容。团队资料填写真实联系方式、证据加入现场数据后，发布前需重新检查。

当前保留的二进制证据体积较小，直接使用 Git；大型模型由固定版本与 SHA-256 清单恢复，不纳入仓库。未配置远程地址，未推送或公开发布。

## 已知缺失与证据边界

- `run.py` 引用的 `src/ui/app.py` 不存在，`src/ui/` 为空，Git 不跟踪空目录。
- 三个监测模块仅存在 `src/monitoring/*.py.larkcache`。文件内是 Python 源码，但标准导入所需的 `.py` 文件缺失；`import src.monitoring` 报 `ModuleNotFoundError`。
- 这三个缓存名源码被明确纳入 Git，避免丢失恢复材料。后续恢复需单独提交，恢复完成后再移除对应忽略例外。
- 文档引用的 `artifacts/test-results.xml`、`artifacts/package-verification.json`、`artifacts/submission/build-report.json` 和 `docs/original-proposal/` 不在当前文件夹中。
- 基准与截图记录的是此前 Windows 环境；本次导入环境缺少 OpenCV、NumPy 和 Streamlit。历史“65 项测试通过”不能证明本基线可运行。
- 初始化 Git 不改变业务逻辑，也不补造缺失源文件、模型权重或验证报告。

## 日常协作

默认主分支为 `main`。后续独立工作在短期分支进行，例如：

```sh
git switch -c fix/restore-source
git status --short
git diff
git add <本次修改的文件>
git diff --cached
git diff --cached --check
git commit -m "fix: restore runnable source layout"
```

提交按目的保持聚焦，使用 `feat:`、`fix:`、`docs:`、`test:` 或 `chore:` 前缀。涉及行为变更时运行对应验证，记录未执行项目及原因。不要为生成干净状态覆盖他人的未提交修改。

`.gitattributes` 在仓库中规范文本换行，PowerShell 检出为 CRLF，其余指定文本为 LF。历史证据 `artifacts/*.json` 例外保留原始字节，以免换行转换使记录中的文件哈希失效。Git 忽略规则与比赛 ZIP 的文件白名单分别管理；当前打包脚本仅收集 `.py` / `.ps1` 源码，不会打包 `.larkcache`，恢复源码前不能把生成 ZIP 当可用版本。

`scripts/build_submission.py` 会按执行环境重新生成 `requirements-lock.txt`，并覆盖 PPT；不要在未准备好依赖的环境里仅为查看效果运行它。模型与 UI 测试也会覆盖同名历史证据，应逐项审阅再提交。

远程托管平台、仓库地址与可见性确定后再配置 `origin` 和推送；本地基线提交不包含这些外部动作。

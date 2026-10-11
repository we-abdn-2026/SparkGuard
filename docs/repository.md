# 仓库约定

## 跟踪范围

仓库保留 Python 与 React 源码、测试、开发脚本、配置模板、依赖锁、操作及技术文档、模型来源清单与 Modelfile。`artifacts/` 仅跟踪 README 使用的一张监测工作台截图：`artifacts/delivery-ui/monitor.png`。截图使用合成 PCB 和软件失焦，模拟停线不代表实际 PLC；它用于说明界面，不作为效果验收证据。

虚拟环境、node_modules、frontend/dist、系统缓存、凭据、本地配置、模型权重、Ollama 缓存、运行数据库、采集素材和实验输出均不入 Git。忽略规则不会删除本地文件，也不会移除已跟踪的敏感内容。

## 本地输出

浏览器检查使用独立输出目录；完成视觉审阅后可删除截图、布局报告及恢复测试副本。日常服务的数据与运行状态位于 `data/` 和 `runtime/`，不属于临时 UI 材料。

视觉与复核实验中的来源清单、模型配方、原始响应、封存摘要和最终集消费记录仍有研发用途，保留在原实验路径。不能删除消费记录后把已观察图像重新称为盲测，也不能用重跑成功覆盖原失败。研发留档不随源码分发。

PPT 精选截图、截图索引、旧提交草稿及专用生成链路已移除；需要追溯时从 Git 历史读取，不作为当前交付入口。

## 协作与依赖

默认主分支为 `main`，独立任务使用短期分支。提交前检查 diff、运行与改动相关的验证，并保留他人未提交修改。提交使用 `feat:`、`fix:`、`docs:`、`test:` 或 `chore:` 前缀。

Python 依赖由 `requirements.txt` 与 `requirements-lock.txt` 管理，视觉模型依赖保持可选；前端使用 npm 锁文件。更新 Python 锁使用：

```sh
uv pip compile requirements.txt --python-version 3.12 --universal --output-file requirements-lock.txt
```

`.gitattributes` 规范文本换行：PowerShell 为 CRLF，其余指定文本为 LF。二进制截图不进行文本转换；实验文件的摘要以实际字节为准。

## 历史边界

仓库从已有文件夹导入，首个提交只记录当时文件状态，不证明原始作者或第三方授权。旧 Windows 测量、历史截图和曾通过的测试均不能证明当前源码与本机环境已经验证；当前工程检查及效果限制见[验证记录](verification.md)。

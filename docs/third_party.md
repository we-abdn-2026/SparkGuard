# 第三方组件与原创边界

现有方案与代码由当前工作目录提供。此次工程迭代保留其工业质检漂移监测方向，补充真实推理、异步复核、证据、测试与提交材料。不推定原始代码的所有权或授权情况，团队提交前应核验。

| 组件 | 用途 | 许可证 / 核验方式 |
| --- | --- | --- |
| Spark-X2.5 官方模型 | 文本证据复核 | Apache-2.0，官方 README 与模型仓库 LICENSE |
| Ollama | 本地 GGUF 推理，包含 llama.cpp 运行能力 | 保留对应版本的上游许可证与依赖声明 |
| OpenCV | 图像质量、配准与合成扰动 | 查安装发行版及对应上游 LICENSE |
| React / React DOM / Vite / TypeScript | 独立前端与构建 | React、Vite 为 MIT；TypeScript 为 Apache-2.0，见 npm 发行包 LICENSE |
| Recharts / Lucide | 趋势图与图标 | Recharts 为 MIT；Lucide 为 ISC，见 npm 发行包 LICENSE |
| FastAPI / Uvicorn | 本地 API、后台服务与静态托管 | FastAPI 为 MIT；Uvicorn 为 BSD-3-Clause，见安装发行版许可 |
| SQLite / Python | 本地证据持久化与应用 | 各自上游许可证 |
| NumPy / SciPy | 数值计算 | 各自上游许可证 |
| python-pptx | 可编辑提交材料 | 各自上游许可证 |
| Playwright / Edge | 自动化浏览器验证 | 各自上游许可与使用条款 |

本项目没有训练新的基础模型，也不把上游框架算法宣称为原创。候选创新是面向质检现场的证据组织、竞争原因复核和人工验证闭环；真实用户增益尚需实验验证。

## 公开数据来源

本轮通过 GitHub 和官方数据入口访问，未克隆或复制下列仓库实现代码。下载的图像与标注只用于本地实验，不随源码分发；数据许可与代码许可分别核验。

| 来源与固定版本 | 核对文件／页面 | 使用方式与许可 |
| --- | --- | --- |
| [amazon-science/spot-diff](https://github.com/amazon-science/spot-diff/tree/2a692ab575001cbde74d402d897a7286086c6199) | `README.md`、`split_csv/1cls.csv`、README 的官方 VisA S3 tar | PCB1 原始图像与官方划分用于离线实验；数据 CC BY 4.0。本地 Lab patch 高斯基线独立编写，不复制 Spot-the-Difference 代码。 |
| [zhangzilongc/MMR](https://github.com/zhangzilongc/MMR/tree/22d1b171687509024e6f5b53b5a5e772d653d32b) | `README.md`、`datasets/aebad_S.py`、`LICENSE-DATASET` | 仅研究 AeBAD 域偏移设计和读取约定，尚未获得数据或运行 MMR；代码 Apache-2.0、数据 CC BY 4.0。 |
| [MVTec AD 2 官方页](https://www.mvtec.com/research-teaching/datasets/mvtec-ad-2) | 数据设计、划分、下载表单与许可条款，2026-10-09 访问 | 仅评估适用性，未下载、运行或复制实现；数据 CC BY-NC-SA 4.0，官方明确不得商用。 |

VisA 作者来源为 Zou 等，*SPot-the-Difference Self-Supervised Pre-training for Anomaly Detection and Segmentation*，ECCV 2022。来源摘要、逐图文件身份和实测边界见[公开数据实验](public-data.md)。

Python 安装版本固定在 `requirements-lock.txt`，前端版本固定在 `frontend/package-lock.json`。界面参考位置与借鉴边界见 [UI 设计](ui-design.md)。分发第三方可执行文件或大模型权重前，应附各组件许可证，不因本 README 而免除许可义务。提交 ZIP 默认不分发 Ollama 可执行文件与权重。

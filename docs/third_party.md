# 第三方组件与许可

本仓库尚未声明项目源码许可证，原始代码权属与分发授权须由项目团队确认。上游模型、框架与工具的许可证仅适用于对应组件，不构成本项目全部源码的授权。

## 主要组件

| 组件 | 用途 | 许可证 / 核验方式 |
| --- | --- | --- |
| Spark-X2.5 官方模型 | 文本证据复核 | Apache-2.0，官方 README 与模型仓库 LICENSE |
| Ollama | 本地 GGUF 推理，包含 llama.cpp 运行能力 | 保留对应版本的上游许可证与依赖声明 |
| OpenCV | 图像质量、配准与合成扰动 | 查安装发行版及对应上游 LICENSE |
| React / React DOM / Vite / TypeScript | 独立前端与构建 | React、React DOM、Vite 为 MIT；TypeScript 为 Apache-2.0，见 npm 发行包 LICENSE |
| Recharts / Lucide | 趋势图与图标 | Recharts 为 MIT；Lucide 为 ISC，见 npm 发行包 LICENSE |
| FastAPI / Uvicorn | 本地 API、后台服务与静态托管 | FastAPI 为 MIT；Uvicorn 为 BSD-3-Clause，见安装发行版许可 |
| SQLite / Python | 本地证据持久化与应用 | SQLite 公有领域声明；Python 发行版 LICENSE 与第三方声明 |
| NumPy / SciPy | 数值计算 | 各自上游许可证 |
| python-pptx | 可编辑提交材料 | 各自上游许可证 |
| Playwright / 浏览器 | 自动化浏览器验证 | Playwright 为 Apache-2.0；浏览器遵循各自许可与使用条款 |

Python 安装版本固定在 `requirements-lock.txt`，前端版本固定在 `frontend/package-lock.json`。上表为主要组件索引，不是完整传递依赖清单；分发时应核对实际发行包附带的 LICENSE、NOTICE 和依赖声明。源码 ZIP 默认不包含 Ollama 可执行文件与模型权重。

## 设计参考

界面参考项目的固定版本、文件位置和借鉴范围见[界面设计](ui-design.md#设计参考)。这些参考用于信息组织与交互设计，未复制其源码、样式、图片或标志。

早期质量评分、模型漂移、基线对比与相机标定项目属于研究线索，不据此认定本仓库采用了对应实现或已获得授权。实际引入外部代码时，应记录仓库地址、固定提交、文件路径、使用方式及许可证，并保留要求的声明。

## 项目贡献与声明

项目工作集中于本地视觉链路集成、冻结事件与文本证据组织、模型冲突呈现及人工核验流程。基础模型与上游框架算法属于第三方成果；排查效率和模型增益仍需独立评估。

[原创性与真实性声明](originality.md)为待签署草稿，正式提交前由团队核验并签署。

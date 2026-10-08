# Implementation Verification

## Dataset replay — 2026-10-08

新增样本清单导入与固定回放。验证使用 macOS arm64、Python 3.12 和 Chrome，数据为明确标注的合成图像与生成视频；不涉及真实摄像头、模型推理或产线准确率评估。

- 后端覆盖非法清单、路径越界、重复样本、坏图像、视频指定帧、摘要损坏、基线失败、标签隔离、会话切换和重启后导出。
- 同一数据集按相同顺序独立回放两次，逐样本测量及汇总摘要一致；执行时间与耗时不纳入比较。
- 浏览器覆盖导入、分组／批次筛选、分页、图像预览、单帧／连续回放、暂停、完成与部分结果下载；检查桌面和 390 px 布局。
- 原工作台浏览器回归继续覆盖监测、事件核验、基线、离线恢复与模型输出展示夹具。
- 新报告和截图位于本地 `artifacts/ui-replay/`，未纳入 Git。复现方法与范围见[样本管理](datasets.md)。

## React migration — 2026-10-08

Current application: React + TypeScript + Recharts frontend, FastAPI local backend, Python 3.12.13 on macOS arm64. The browser suite uses installed Chrome 154 at 1440px desktop and 390px mobile widths.

- `python -m pytest tests -q`: 72 backend/API/packaging tests passed. One upstream Starlette TestClient deprecation warning remains.
- Vite development proxy and production endpoint both accepted same-origin writes and rejected a foreign Origin; Vite explicitly preserves the original Host.
- `npm run build --prefix frontend`: TypeScript and production build passed. Charts are a separate bundle; no CDN assets are required.
- `scripts/test_ui.py`: synthetic capture and continuous background sampling, pause, image dialog keyboard behavior, metric switching, automatic incidents, human review, search/filter, JSON export, baseline reset/rebuild, model endpoint rejection, four mobile pages and offline recovery.
- Current report and screenshots: `artifacts/ui-react/`. Desktop review and mobile baseline screenshots were visually inspected during development. The automated report does not claim human visual approval.
- Dependencies resolved from the new requirements into a separate environment without Streamlit. Frontend and Python dependencies have separate lock files.
- Source ZIP reproduced in `/private/tmp/spark-react-package`: CRC/source checks, offline installation of 39 Python and 110 npm packages, React build, and all 72 tests passed. Generated PPT/ZIP stayed in this isolated directory; historical project evidence was preserved. Current reproduction report is copied to `artifacts/ui-react/package-verification.json`. This is a same-device cache-based reproduction, not an offline-model or second-device test.

This validates a synthetic workstation and its UI/API workflow. No genuine model inference or camera acquisition was performed on the current Mac. Historical model benchmarks below remain historical evidence, not React acceptance results.

## Historical implementation evidence — 2026-10-04 / 2026-10-05

The following records describe the previous Windows environment and UI. Some referenced reports were absent from the imported folder; consult `docs/repository.md` before citing them.

## Completed Engineering Checks

| Requirement | Evidence | Scope |
| --- | --- | --- |
| Official model deployment | `models/manifest*.json`, archived official file lists, genuine `spark2_5` inference and `/api/ps` records | Official 1.7B / 4B Q4_K_M; loopback Ollama; GPU-resident models; 4096-token inference context |
| Local interactive workflow | `artifacts/ui-test.json` | 11 browser workflows, including real 4B review, human assessment, latest-data download, model evidence, pause/reset and local-only endpoint recovery |
| Desktop/mobile rendering | `artifacts/screenshots/`, screenshot pixel checks | 1440x1080 / 390x844, nonblank output, no horizontal document overflow; not a human visual review |
| Algorithm and evidence behavior | `artifacts/test-results.xml` | 65 tests; zero failures/errors/skips; zero baselines, signal gates, simulator identity, inference failure evidence, session history and provenance |
| Submission structure | `artifacts/submission/build-report.json` | Editable 12-slide PPT; no detected out-of-slide geometry, estimated text overflow or text/table overlap |
| Fresh source reproduction | `artifacts/package-verification.json` | ZIP extracted to an isolated workspace; 55 dependencies installed offline from local cache into a fresh environment; all 65 tests passed |
| Packaging safety | Package verifier | ZIP CRC, source freshness, locked dependencies; weights, runtime caches, databases and logs excluded |

The package reproduction is a fresh environment on this computer, not a second-device deployment or a disconnected-network model test.

## Measured Model Behavior

The latest `benchmark-4b.json` contains one fast-mode call per synthetic scenario:

| Scenario | Rule Observation | Model Category | Wall Time |
| --- | --- | --- | --- |
| Normal | none | none | 5.20 s |
| Focus blur | optical | none | 2.50 s |
| Dimmed light | illumination | optical | 3.32 s |
| Position shift | mechanical | mechanical | 3.11 s |

Each scenario's measured vision-analysis p50 is about 13.2-13.6 ms. Model wall time is separate, includes applicable loading/queue overhead, and is not a statistically estimated latency distribution.

The focus and light cases demonstrate a miss and a category error. The application flags known measurement contradictions; it preserves the original model answer. An absence of warnings does not establish correctness. These debugging examples were used during prompt iteration and are not held-out accuracy or model-irreplaceability evidence.

Fixed-prompt 4B thinking-mode replays exhausted 2048 and 3072 token budgets without a valid final answer (approximately 24-42 seconds per failed call). Both failed runs are retained. The tested thinking setting is not made the default.

## Camera Evidence

Camera index 0 is accessible with approved device permissions and supplies 640x480 frames. Its latest observed scene is nearly uniform and dark (brightness around 7, contrast below 0.1). `artifacts/device-camera.json` records that the calibration gate rejected this signal. No camera pictures or videos were persisted.

An earlier low-signal trial completed model calls before this gate was added; it is retained separately and is not a valid quality-inspection evaluation.

## Still Not Proven

- A usable real industrial scene, physically induced faults, independent defect labels and real upstream inspection results.
- Measurable user benefit or evidence that the official model is difficult to replace.
- Disconnected-network model operation, physical power consumption and another-device reproduction.
- Human visual review of the interface/PPT, including font substitution and screenshot readability.
- Team biographies, partners/resources, signed originality declaration and final submission deadline confirmation.

## Current Release Status

Engineering prototype and submission draft available. **Not a final competition-ready or factory-validated release.**

Before submission, follow `docs/submission.md` and `ROADMAP.md`. Do not present placeholders, synthetic cases, failed thinking calls or low-signal camera frames as completed field validation.

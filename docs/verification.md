# Implementation Verification

Evidence collected during the 2026-10-04 / 2026-10-05 implementation session.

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

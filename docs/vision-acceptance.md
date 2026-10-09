# 视觉研发验收

三个模块共用版本固定的 `vision-research-v1` 门槛，定义见 `src/acceptance.py`。指标不达标保持 `failed`，样本不足保持 `insufficient_evidence`；工程测试通过不替代效果验收。门槛是本轮研发目标，尚未由工位误报成本或漏检损失确定生产标准。

| 模块 | 必须交付 | 效果通过门槛 |
| --- | --- | --- |
| 1：误差分析与方法对照 | 原图／对齐 PaDiM、正常数据限定的 ROI、非空间正常 patch 记忆对照；FP/FN 热点与姿态分组 | 至少正常／缺陷各 30 张；总体召回 ≥90%，正常误报 ≤10%，总体及每类覆盖 ≥98%；每个声明的姿态组正常／缺陷各 ≥10，并满足相同效果门槛。观察数据只支持开发诊断。 |
| 2：独立最终集 | 未观察类别预划分、验证集选择、代码与参数冻结、最终集单次消费记录 | 数据身份及归一化像素无交叉；独立最终集正常／缺陷各 ≥30；满足上述总体效果门槛，不在最终结果出来后改阈值再报同一集。 |
| 3：真实成像条件 | 真实公开多域数据入口、固定配方跨域评估、现场验收缺口 | 各真实域正常／缺陷各 ≥30，满足总体门槛；相对原始域召回下降 ≤10 个百分点。软件变换不能通过真实域门槛；公开数据不能代替固定工位实测。 |

召回使用全部计划缺陷作分母，包括推理失败；正常误报使用成功的正常图，同时单独约束每类覆盖率。报告保留 TP/TN/FP/FN、两类不可用数、样本数和 Wilson 95% 区间。点估计门槛通过不表示区间下界达到生产要求。重复根身份与软件派生图不能增加独立支持数。

## 开发对照

```sh
python scripts/compare_visual_methods.py --output artifacts/method-comparison-pcb1
```

沿用已观察 PCB1 的 120 张评估图；正常训练前 40 张拟合、后 20 张标定，95% higher 分位固定阈值。ROI 从对齐后的正常拟合图蓝色板区域确定包围矩形，固定边距 20px，不读取缺陷掩码或测试标签，可能遗漏板外缺陷；是检验背景热点的候选假设。Patch memory 使用同一 ResNet18 特征，14×14 池化，seed=0 抽取最多 4096 个正常 patch，最近邻距离及 Gaussian σ=4 平滑；不包含 PatchCore 的 coreset／重加权，不能称完整 PatchCore 复现。所有候选独立实现，未复制外部代码，也未接入实时默认检测器。

结果保留模型统计、固定正常标定分数、逐图判定、错误分组和最多 12 张错误热点示意。热点是异常分数位置，无像素级缺陷真值时不能解释为正确缺陷定位。

2026-10-09，macOS arm64、CPU、固定 ResNet18 权重实测，正常／缺陷各 60 张：

| 开发候选 | 全部缺陷召回 | 正常误报 | 覆盖 | 总体门槛 |
| --- | --- | --- | --- | --- |
| 原图 PaDiM | 95.0% | 58.3% | 100% | 未通过 |
| 对齐 PaDiM | 50.0% | 3.3% | 100% | 未通过 |
| 对齐 ROI PaDiM | 90.0% | 25.0% | 100% | 未通过 |
| 原图 patch memory | 93.3% | 55.0% | 100% | 未通过 |
| 对齐 patch memory | 21.7% | 1.7% | 100% | 未通过 |

ROI 版使用自己的正常标定阈值，因此召回提升不能解释成删背景本身的纯收益。对齐全图的最大热点在 ROI 外有 26/120 张，其中正常 15 张、缺陷 11 张；错误预览也存在背景热点。结果支持背景影响标定的假设，同时 ROI 的 25% 误报仍不达标。简单非空间记忆未解决问题；没有理由替换实时默认算法或声称完整 PatchCore 无效。近参考方向仅 4 张缺陷，分组支持也不足。

## 独立最终评估协议

PCB1 的异常测试图均已观察，因此新协议使用未观察的 PCB2。先按官方身份的固定 SHA 排序，每类 100 张测试图分成验证 50 张／最终 50 张；正常训练固定 40 拟合／20 标定。划分时核对全部文件摘要和归一化像素，包括已观察 PCB1；计算摘要不做最终预测或可视化。跨类别须重新拟合该类别正常图，不能报告为 PCB1 模型的零样本迁移。

```sh
python scripts/prepare_visa.py --category pcb2 --train 60 --normal 100 --anomaly 100 --output data/public-datasets/visa-pcb2-sealed
python scripts/validate_visual_release.py partition --source data/public-datasets/visa-pcb2-sealed --protocol artifacts/pcb2-release-v1 --observed-source data/public-datasets/visa-pcb1-expanded
python scripts/validate_visual_release.py validate --source data/public-datasets/visa-pcb2-sealed --protocol artifacts/pcb2-release-v1
python scripts/validate_visual_release.py freeze --source data/public-datasets/visa-pcb2-sealed --protocol artifacts/pcb2-release-v1
python scripts/validate_visual_release.py final --source data/public-datasets/visa-pcb2-sealed --protocol artifacts/pcb2-release-v1
```

验证阶段明确使用验证标签选择阈值：遍历固定模型的验证分数切点，在满足效果门槛的候选中先最小误报、再最大召回，平局按固定方法顺序选择。原正常标定结果仍保留；这是有标签的研发选择，不冒称正常数据独立决定最终阈值。若无人通过，不冻结、不消耗最终集，也不声称方法有效。

冻结保存统计、正常参考、可选 ROI、阈值、代码／权重／依赖版本／划分／验证报告摘要。最终推理只加载这份统计，不重新训练或标定；全部预测完成后才拼接标签。划分或配方被修改会拒绝执行。首帧最终预测前以排他创建写入源目录的 `final-consumed.json`，换报告目录不能绕过消费记录；中断也留 `aborted` 并拒绝重试，避免选择性报告。该机制防误操作，不是对本地文件所有者的访问控制；复制数据、删除记录或隐瞒观察历史仍可能破坏独立性。新的算法迭代需要另留未观察数据。

2026-10-09，同一 CPU 环境，PCB2 验证集仅 ROI PaDiM 通过阈值选择后的门槛（召回 92%、误报 8%、覆盖 100%）。冻结阈值 15.568836212158203 后，最终 100 张得到 TP/TN/FP/FN = 44/44/6/6：召回 **88%**、误报 **12%**、覆盖 **100%**，效果验收 **未通过**。召回 Wilson 95% 区间 76.2%–94.4%，误报区间 5.6%–23.8%。保留失败结论，不在同一最终集降低门槛或调整阈值。协议报告在忽略的 `artifacts/pcb2-release-v1/`，源目录已有最终集消费记录；这批最终图已观察，后续不能再次称盲测。

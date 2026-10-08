"""
提示词构建器

构建结构化的提示词，用于 Spark-X 模型推理
"""

from typing import Dict, Any, Optional
import json


class PromptBuilder:
    """提示词构建器"""

    def __init__(self, system_prompt: Optional[str] = None):
        """
        Args:
            system_prompt: 系统提示词
        """
        self.system_prompt = system_prompt or self._default_system_prompt()

    @staticmethod
    def _default_system_prompt() -> str:
        """默认系统提示词"""
        return """你是一个工业视觉检测系统的专家诊断助手。
你的任务是分析检测系统的运行数据，判断当前系统是否可信，
并给出专业的漂移原因分析和复核建议。

你需要区分以下几种情况：
1. **光学漂移**：镜头污染、失焦、镜头老化等导致图像质量下降
2. **机械漂移**：相机位置偏移、角度变化导致检测不稳定
3. **光照漂移**：光源老化、环境光变化导致亮度/对比度异常
4. **产品漂移**：真实的产品质量问题（图像系统正常但NG率上升）

请基于数据给出客观判断，并提供可操作的建议。"""

    def build_drift_analysis_prompt(self,
                                   image_quality: Dict[str, float],
                                   baseline_quality: Dict[str, float],
                                   consistency: Dict[str, float],
                                   baseline_consistency: Dict[str, float],
                                   environment: Optional[Dict[str, Any]] = None) -> str:
        """构建漂移分析提示词"""

        # 计算变化
        quality_changes = {
            key: ((image_quality.get(key, 0) - baseline_quality.get(key, 1e-6)) /
                  max(baseline_quality.get(key, 0), 1.0) * 100)
            for key in ['sharpness', 'brightness', 'contrast', 'noise_level']
        }

        consistency_changes = {
            key: ((consistency.get(key, 0) - baseline_consistency.get(key, 1e-6)) /
                  max(baseline_consistency.get(key, 0), 0.05) * 100)
            for key in ['confidence_mean', 'ng_rate']
        }

        prompt = f"""{self.system_prompt}

## 当前检测系统运行数据分析

### 图像质量指标
**当前值 vs 基线值（变化百分比）**
- 清晰度（拉普拉斯方差）：{image_quality.get('sharpness', 0):.2f} vs {baseline_quality.get('sharpness', 0):.2f} ({quality_changes['sharpness']:+.1f}%)
- 平均亮度：{image_quality.get('brightness', 0):.2f} vs {baseline_quality.get('brightness', 0):.2f} ({quality_changes['brightness']:+.1f}%)
- 对比度：{image_quality.get('contrast', 0):.2f} vs {baseline_quality.get('contrast', 0):.2f} ({quality_changes['contrast']:+.1f}%)
- 噪声水平：{image_quality.get('noise_level', 0):.2f} vs {baseline_quality.get('noise_level', 0):.2f} ({quality_changes['noise_level']:+.1f}%)
- 过曝比例：{image_quality.get('overexposure_ratio', 0):.2%}
- 欠曝比例：{image_quality.get('underexposure_ratio', 0):.2%}

### 检测一致性指标
**当前值 vs 基线值（变化百分比）**
- 平均置信度：{consistency.get('confidence_mean', 0):.3f} vs {baseline_consistency.get('confidence_mean', 0):.3f} ({consistency_changes['confidence_mean']:+.1f}%)
- 置信度标准差：{consistency.get('confidence_std', 0):.3f} vs {baseline_consistency.get('confidence_std', 0):.3f}
- NG率：{consistency.get('ng_rate', 0):.2%} vs {baseline_consistency.get('ng_rate', 0):.2%} ({consistency_changes['ng_rate']:+.1f}%)
- 稳定性评分：{consistency.get('stability_score', 0):.3f}

### 环境数据
{self._format_environment(environment)}

## 分析要求

请以 JSON 格式输出分析结果，包含以下字段：

```json
{{
  "confidence_score": 0-100的整数，表示当前检测系统的可信度评分,
  "drift_detected": true或false，是否检测到漂移,
  "drift_type": "optical"或"mechanical"或"illumination"或"product"或"none",
  "root_cause": "简短的根本原因描述（1-2句话）",
  "evidence": ["证据1", "证据2", "证据3"],
  "recommendations": ["建议1", "建议2", "建议3"],
  "urgency": "low"或"medium"或"high"或"critical"
}}
```

**重要提示**：
1. confidence_score 应综合考虑图像质量和检测一致性
2. 如果图像质量正常但NG率上升，很可能是产品真实问题
3. 如果图像质量下降明显，优先考虑光学或光照问题
4. 建议要具体可操作，不要空泛
"""
        return prompt

    def _format_environment(self, environment: Optional[Dict[str, Any]]) -> str:
        """格式化环境数据"""
        if not environment or not environment.get('enabled', False):
            return "（环境监测未启用）"

        lines = []
        if 'temperature' in environment:
            lines.append(f"- 温度：{environment['temperature']:.1f}°C")
        if 'humidity' in environment:
            lines.append(f"- 湿度：{environment['humidity']:.1f}%")
        if 'vibration' in environment:
            lines.append(f"- 振动：{environment['vibration']:.2f}")

        return "\n".join(lines) if lines else "（无环境数据）"

    def build_simple_query(self, query: str, context: Optional[str] = None) -> str:
        """构建简单查询提示词"""
        if context:
            return f"{self.system_prompt}\n\n上下文：\n{context}\n\n问题：{query}"
        else:
            return f"{self.system_prompt}\n\n问题：{query}"


if __name__ == "__main__":
    # 测试代码
    builder = PromptBuilder()

    # 测试漂移分析提示词
    image_quality = {
        'sharpness': 120.5,
        'brightness': 145.2,
        'contrast': 45.3,
        'noise_level': 8.5,
        'overexposure_ratio': 0.02,
        'underexposure_ratio': 0.01,
    }

    baseline_quality = {
        'sharpness': 180.0,
        'brightness': 150.0,
        'contrast': 50.0,
        'noise_level': 5.0,
        'overexposure_ratio': 0.01,
        'underexposure_ratio': 0.01,
    }

    consistency = {
        'confidence_mean': 0.68,
        'confidence_std': 0.12,
        'ng_rate': 0.08,
        'stability_score': 0.75,
    }

    baseline_consistency = {
        'confidence_mean': 0.85,
        'confidence_std': 0.05,
        'ng_rate': 0.05,
        'stability_score': 0.92,
    }

    prompt = builder.build_drift_analysis_prompt(
        image_quality, baseline_quality,
        consistency, baseline_consistency
    )

    print(prompt)
    print(f"\n提示词长度: {len(prompt)} 字符")

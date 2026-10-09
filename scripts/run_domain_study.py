"""Evaluate local AeBAD-S domains with one normal-only fit and frozen normal calibration threshold."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import tempfile

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.acquisition import write_json
from src.inspection.padim import PaDiM, ResNetFeatures
from src.inspection.vision_model import WEIGHTS_SHA256
from src.monitoring.image_analyzer import ImageQualityAnalyzer
from scripts.run_padim import metrics
from scripts.prepare_aebad import DOMAINS


def run(source, weights, output, features=None):
    if output.exists(): raise ValueError('Output exists; preserve domain evidence')
    metadata = json.loads((source / 'domains.json').read_bytes())
    rows = metadata['files']
    if metadata.get('dataset') != 'AeBAD-S': raise ValueError('Expected declared AeBAD-S domains')
    fit = [r for r in rows if r['partition'] == 'fit']
    calibration = [r for r in rows if r['partition'] == 'calibration']
    tests = [r for r in rows if r['partition'] == 'evaluation']
    if len(fit) < 10 or len(calibration) != 20 or any(r['label'] != 'normal' for r in fit+calibration):
        raise ValueError('Normal-only fit and 20 independent calibration samples required')
    if len({r['id'] for r in rows}) != len(rows): raise ValueError('Duplicate domain image identity')
    frames = {}
    hashes = set()
    for row in rows:
        path = (source / row['path']).resolve()
        if not path.is_relative_to(source.resolve()): raise ValueError('Domain path escapes source root')
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != row['image_sha256']: raise ValueError('Domain image digest mismatch')
        frame = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
        if frame is None or frame.shape != (480, 640, 3): raise ValueError('Invalid normalized domain image')
        identity = hashlib.sha256(frame.tobytes()).hexdigest()
        if identity in hashes: raise ValueError('Duplicate normalized domain image')
        hashes.add(identity); frames[row['id']] = frame
    if set(r['domain'] for r in tests) != set(DOMAINS): raise ValueError('Missing or unknown domain')
    if any({r['label'] for r in tests if r['domain'] == domain} != {'normal', 'defect'} for domain in DOMAINS):
        raise ValueError('Every declared domain needs both classes')
    features = features or ResNetFeatures(weights, WEIGHTS_SHA256)
    def embeddings(selected):
        return np.concatenate([features([frames[r['id']] for r in selected[i:i+8]]) for i in range(0, len(selected), 8)])
    model = PaDiM(); model.fit(embeddings(fit))
    calibration_scores = [model.predict(e)[0] for e in embeddings(calibration)]
    threshold = float(np.quantile(calibration_scores, .95, method='higher'))
    analyzer = ImageQualityAnalyzer(); analyzer.set_baseline([frames[r['id']] for r in fit])
    predictions = []
    for row in tests:
        frame = frames[row['id']]
        result = {'sample_id': row['id'], 'domain': row['domain']}
        try:
            score, _ = model.predict(features([frame])[0])
            result.update(status='ok', anomaly_score=score, is_ng=score > threshold)
        except (RuntimeError, ValueError, cv2.error, FloatingPointError) as exc:
            result.update(status='error', error=str(exc)[:2000])
        image_drift = analyzer.detect_drift(analyzer.analyze(frame))
        result['image_issues'] = [i['type'] for i in image_drift['issues']]
        predictions.append(result)
    labels = {r['id']: r['label'] for r in tests}
    for result in predictions: result['label'] = labels[result['sample_id']]
    report = {'schema_version': 1, 'dataset': 'AeBAD-S', 'provenance': metadata['provenance'],
        'source_sha256': hashlib.sha256((source / 'domains.json').read_bytes()).hexdigest(),
        'method': 'Raw ResNet18 PaDiM; no domain-specific fitting, alignment or test normalization',
        'fit_ids': [r['id'] for r in fit], 'calibration_ids': [r['id'] for r in calibration],
        'calibration_scores': calibration_scores, 'threshold': threshold,
        'domains': {domain: {'metrics': metrics([r for r in predictions if r['domain'] == domain]),
            'normal_image_rule_count': sum(bool(r['image_issues']) for r in predictions if r['domain'] == domain and r['label'] == 'normal'),
            'image_issues': dict(Counter(i for r in predictions if r['domain'] == domain for i in r['image_issues']))} for domain in DOMAINS},
        'predictions': predictions, 'limitations': ['AeBAD blades are not PCB workstations',
            'Domain names do not prove one isolated physical cause; no independent cause-accuracy evaluation',
            'Image-level evaluation only; no segmentation, camera or per-hour alert measurements']}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.domain-study-', dir=output.parent) as temporary:
        root = Path(temporary) / 'study'; root.mkdir()
        write_json(root / 'domain-study.json', report); model.save(root / 'normal-model.npz')
        if output.exists(): raise ValueError('Output appeared during study')
        root.rename(output)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--weights', type=Path, default=ROOT / 'data/models/resnet18-f37072fd.pth')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(); report = run(args.source, args.weights, args.output)
    print(json.dumps(report['domains'], ensure_ascii=False))

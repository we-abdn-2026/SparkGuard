import numpy as np
import pytest

from src.acceptance import evaluate, wilson
from src.inspection.methods import PatchMemory, normal_roi, score_map


def rows():
    return [{'sample_id': f'{label}-{i}', 'label': label, 'status': 'ok',
             'is_ng': label == 'defect', 'anomaly_score': 2. if label == 'defect' else 0., 'group': 'a'}
            for label in ('normal', 'defect') for i in range(50)]


def test_acceptance_counts_unavailable_defects_and_blocks_development_claims():
    predictions = rows()
    assert evaluate(predictions)['status'] == 'passed'
    assert not evaluate(predictions)['accepted']
    assert evaluate(predictions, evidence='independent_final')['accepted']
    for row in predictions[-10:]: row.update(status='error', is_ng=None, anomaly_score=None)
    gate = evaluate(predictions, evidence='independent_final')
    assert gate['overall']['recall_all_defects'] == .8
    assert gate['overall']['unavailable']['defect'] == 10
    assert gate['status'] == 'failed' and not gate['accepted']


def test_small_groups_and_duplicate_views_never_increase_evidence():
    predictions = rows()
    predictions[-49:][0]['group'] = 'small'
    assert evaluate(predictions, groups=('small',))['status'] == 'insufficient_evidence'
    assert not evaluate(predictions, evidence='controlled_transform')['accepted']
    with pytest.raises(ValueError, match='Repeated'): evaluate(predictions+predictions[:1])
    predictions[0]['anomaly_score'] = float('nan')
    with pytest.raises(ValueError, match='finite'): evaluate(predictions)
    assert wilson(0,0) is None
    assert wilson(50,50)[0] < 1


def test_patch_memory_matches_normal_patches_and_roi_rejects_empty_normal_reference():
    embeddings = np.random.default_rng(0).normal(size=(10,14,14,3)).astype(np.float32)
    model = PatchMemory(); model.fit(embeddings)
    assert model.predict(embeddings[0])[0] < 1e-6
    assert model.predict(embeddings[0]+100)[0] > 100
    mask = np.zeros((224,224), bool); mask[100:120,100:120] = True
    heat = np.ones((224,224)); heat[0,0] = 10
    assert score_map(heat,mask) == 1 and score_map(heat) == 10
    with pytest.raises(ValueError, match='ROI'): normal_roi([np.zeros((480,640,3),np.uint8)])

"""Versioned research gates. Failures stay in the defect and coverage denominators."""

import math

POLICY = {
    'id': 'vision-research-v1', 'minimum_normal': 30, 'minimum_defect': 30,
    'minimum_group_normal': 10, 'minimum_group_defect': 10,
    'minimum_recall': .90, 'maximum_false_positive_rate': .10,
    'minimum_coverage': .98, 'maximum_domain_recall_drop': .10,
}


def wilson(successes, total):
    if not total:
        return None
    z = 1.959963984540054
    p = successes / total
    denominator = 1 + z*z/total
    center = (p + z*z/(2*total)) / denominator
    radius = z * math.sqrt(p*(1-p)/total + z*z/(4*total*total)) / denominator
    return [max(0., center-radius), min(1., center+radius)]


def assess(predictions, *, minimum_normal=30, minimum_defect=30):
    rows = list(predictions)
    if any(r.get('label') not in ('normal', 'defect') for r in rows):
        raise ValueError('Acceptance requires independent binary labels for every planned sample')
    if any(r.get('status') == 'ok' and (type(r.get('is_ng')) is not bool
           or not isinstance(r.get('anomaly_score'), (float, int))
           or not math.isfinite(r['anomaly_score'])) for r in rows):
        raise ValueError('Successful prediction requires a finite score and boolean verdict')
    counts = {label: sum(r['label'] == label for r in rows) for label in ('normal', 'defect')}
    valid = [r for r in rows if r.get('status') == 'ok']
    tp = sum(r['is_ng'] and r['label'] == 'defect' for r in valid)
    fp = sum(r['is_ng'] and r['label'] == 'normal' for r in valid)
    vn = sum(r['label'] == 'normal' for r in valid)
    vd = len(valid) - vn
    recall = tp / counts['defect'] if counts['defect'] else None
    fpr = fp / vn if vn else None
    coverage = len(valid) / len(rows) if rows else None
    class_coverage = {label: n/counts[label] if counts[label] else None
                      for label, n in [('normal', vn), ('defect', vd)]}
    checks = {
        'sample_support': counts['normal'] >= minimum_normal and counts['defect'] >= minimum_defect,
        'recall_all_defects': recall is not None and recall >= POLICY['minimum_recall'],
        'normal_false_positive_rate': fpr is not None and fpr <= POLICY['maximum_false_positive_rate'],
        'coverage': coverage is not None and coverage >= POLICY['minimum_coverage'],
        'class_coverage': all(v is not None and v >= POLICY['minimum_coverage'] for v in class_coverage.values()),
    }
    return {
        'status': 'insufficient_evidence' if not checks['sample_support'] else 'passed' if all(checks.values()) else 'failed',
        'policy_id': POLICY['id'], 'checks': checks, 'planned': len(rows), 'counts': counts,
        'tp': tp, 'fp': fp, 'tn': vn-fp, 'fn': vd-tp,
        'unavailable': {label: counts[label]-n for label, n in [('normal', vn), ('defect', vd)]},
        'recall_all_defects': recall, 'false_positive_rate_assessed_normal': fpr,
        'coverage': coverage, 'class_coverage': class_coverage,
        'recall_wilson_95': wilson(tp, counts['defect']), 'fpr_wilson_95': wilson(fp, vn),
    }


def evaluate(predictions, *, evidence='development', groups=()):
    rows = list(predictions)
    ids = [r['sample_id'] for r in rows]
    if len(set(ids)) != len(ids):
        raise ValueError('Repeated sample identities cannot increase acceptance support')
    if evidence not in ('development', 'independent_final', 'real_domains', 'controlled_transform'):
        raise ValueError('Unknown evidence scope')
    overall = assess(rows)
    grouped = {g: assess([r for r in rows if r.get('group') == g],
                        minimum_normal=POLICY['minimum_group_normal'],
                        minimum_defect=POLICY['minimum_group_defect']) for g in groups}
    states = [overall['status']] + [v['status'] for v in grouped.values()]
    status = 'failed' if 'failed' in states else 'insufficient_evidence' if 'insufficient_evidence' in states else 'passed'
    return {'policy': dict(POLICY), 'evidence': evidence, 'status': status, 'overall': overall,
            'groups': grouped, 'accepted': status == 'passed' and evidence in ('independent_final', 'real_domains')}

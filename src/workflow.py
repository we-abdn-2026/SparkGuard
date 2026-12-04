"""Read-only operating guidance derived from current state and durable evidence."""
import time


def operating_workflow(station):
    with station.lock:
        monitor = station.monitor
        session = monitor.session
        baseline = monitor.baseline
        error = monitor.capture_error
        source = monitor.source
        running = station.running
        frame_count = monitor.frame_count
        generation = monitor.baseline_generation
        store = monitor.store
    model = station.models.snapshot() if station.models is not None else station.inactive_model_state()
    queue = store.incident_page(session, limit=1)
    pending = store.incident_page(session, limit=1, status='pending')
    with store.connect() as db:
        counts = {kind: count for kind, count in db.execute(
            'SELECT kind,COUNT(*) FROM events WHERE session=? AND kind IN (?,?,?,?) GROUP BY kind',
            (session, 'incident', 'incident_assessment', 'model_review', 'model_error'))}
    has_event = bool(queue['items'])
    has_assessment = bool(counts.get('incident_assessment'))
    available = model['connected'] and not model['stale']
    steps = [
        {'id': 'source', 'title': '准备数据与取景', 'page': 'settings/capture',
         'status': 'blocked' if error else 'ready',
         'detail': error or ('当前为合成演示；可直接体验流程。实际采集请先预检取景。' if source == 'synthetic' else '采集源已连接；确认取景与正常工况后建立基线。')},
        {'id': 'baseline', 'title': '确认参考基线', 'page': 'baseline',
         'status': 'ready' if baseline else 'needed',
         'detail': f"已建立 B{generation}；是否代表正常工况需人工确认。" if baseline else '先预检取景，再采集正常参考样本。'},
        {'id': 'observe', 'title': '监测变化与留存事件', 'page': 'monitor',
         'status': 'ready' if has_event else 'active' if running else 'needed',
         'detail': f"本会话已留存 {counts.get('incident', 0)} 个事件。" if has_event else ('监测运行中；切页不会暂停。' if running else '开始监测或采样；变化触发事件，也可主动标记。')},
        {'id': 'model', 'title': '本地模型复核（可选）', 'page': 'review' if available and has_event else 'models',
         'status': 'ready' if counts.get('model_review') else 'blocked' if model['error'] or counts.get('model_error') else 'available' if available else 'optional',
         'detail': '已保留真实模型复核；回答仍需人工核验。' if counts.get('model_review') else model['error'] or ('本地模型可连接；到事件页提交复核。' if available else '模型未连接。可先完成人工记录，不生成替代回答。')},
        {'id': 'human', 'title': '记录人工核验', 'page': 'review',
         'status': 'ready' if has_assessment else 'needed',
         'detail': ('已有人工记录；仍有待复核事件。' if pending['items'] else '当前事件均已有人工记录。') if has_assessment else '查看冻结事实与失败记录，再保存人工结论；证据不足也是有效记录。'},
        {'id': 'export', 'title': '导出与备份证据', 'page': 'settings/maintenance',
         'status': 'available' if has_event else 'optional',
         'detail': '导出完整会话；暂停采集后可备份。下载发生不证明文件已在目标设备核验。'},
    ]
    return {'session': session, 'observed_at': time.time(), 'source': source, 'running': running,
            'frame_count': frame_count, 'steps': steps, 'counts': counts,
            'next_step': next((s['id'] for s in steps if s['status'] in ('blocked', 'needed')), 'export'),
            'scope': '操作状态与证据留存提示；不判定检测效果、复核正确性或现场验收。'}

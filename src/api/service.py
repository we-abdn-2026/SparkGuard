"""One local workstation per process, with serialized capture and explicit lifecycle."""

from pathlib import Path
from contextlib import nullcontext
from datetime import datetime, timezone
import copy
import math
import sqlite3
import threading
import time
import uuid

import cv2

from src.pipeline import Monitor, ROOT
from src.api.profiles import claim_database, resolve_profile
from src.api.transitions import run_replay_transition, run_vision_transition
from src.asset_io import SharedAssets
from src.acquisition import acquisition_io
from src.composition import Composition
from src.review_study import ReviewStudyStore
from src.inspection.results import detection_record
from src.inspection.quality_gate import quality_reasons
from src.monitoring.image_analyzer import ImageQualityAnalyzer
from src.llm.management import ModelManager
from src.llm.policy import DEFAULT_POLICY
from src.inspection.catalog import VisionCatalog
from src.inspection.live_stream import ConfigureInspectionStreamCommand, LiveInspectionStream
from src.forecasting.backtesting import ForecastBacktestRunner
from src.forecasting.contracts import FORECAST_SCHEMA_VERSION, ForecastConfigureCommand
from src.forecasting.runtime import ForecastRuntime
from src.line_control import LineControl
from src.regimes import RegimeStore

from src.api.history import HistoryQueries, capture_history


class Workstation:
    def __init__(self, database: Path | None = None, station_id='local', profile='workstation', shared_assets=None):
        self.profile = resolve_profile(profile)
        self.monitor = Monitor(claim_database(database, self.profile))
        if self.profile == 'lab':
            self.monitor.source = 'offline'
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.running = False
        self.maintenance_busy = False
        self.write_requests = 0
        self.scenario = "none"
        self.intensity = 0.8
        self.line_control = (LineControl(self.monitor.store, self.monitor.session, station_id=station_id)
                             if self.profile != 'lab' else None)
        self.models = (ModelManager(self.monitor.store.path, self.monitor.settings['model'],
                                    threading.RLock(), self._model_busy)
                       if self.profile != 'lab' else None)
        self.shared_assets = (shared_assets if isinstance(shared_assets, SharedAssets) else
                              shared_assets.shared_assets if shared_assets is not None else
                              SharedAssets(self.monitor.store.path.parent))
        self.datasets = self.shared_assets.datasets
        self.acquisition = self.shared_assets.acquisition
        self.composition = Composition(self.datasets, self.acquisition)
        self.review_studies = ReviewStudyStore(self.monitor.store.path.parent / 'review-studies')
        self.preview = None
        self.preview_content: bytes | None = None
        self.preview_deadline = 0.0
        self.preview_error = ""
        self.preview_saving = 0
        self.results = self.shared_assets.results
        self.replay = None
        self.vision_frame = None
        self.vision_frame_captured: tuple[float, float] | None = None
        self.stream_frame = None
        self.stream_frame_captured: tuple[float, float] | None = None
        self.vision_loading = False
        self.replay_loading = False
        self.regime_loading = False
        self._transition_id: str | None = None
        self._transition_kind: str | None = None
        self._state_epoch = 0
        self.vision_management_error = ''
        self.vision_catalog = VisionCatalog(self.monitor.store.path) if self.profile != 'lab' else None
        self.regimes = RegimeStore(self.monitor.store.path) if self.profile != 'lab' else None
        self.live_stream = (
            LiveInspectionStream(self.monitor.store.path, station_id=station_id)
            if self.profile != 'lab'
            else None
        )
        if self.live_stream is not None:
            self.monitor.live_stream_reference_resolver = (
                lambda img, idx: self.live_stream.resolve_reference_frame(
                    img, session=self.monitor.session, index=idx
                )
            )
        self.forecasting = ForecastRuntime(
            self.monitor.store.path,
            station_id=station_id,
            enabled=(self.profile != 'lab'),
        )
        self.monitor.forecast_snapshot_provider = self._safe_forecast_for_snapshot
        self.forecast_backtests = (
            ForecastBacktestRunner(self.monitor.store.path, self.shared_assets)
            if self.profile == 'lab'
            else None
        )
        if self.profile != 'lab':
            self.monitor.open_source("synthetic")
            if (
                self.live_stream is None
                or self.live_stream.snapshot()["status"] != "configured_pending_connect"
            ):
                self.monitor.calibrate()
                self.on_context_changed()
                for _ in range(12):
                    self.sample()
            else:
                self.on_context_changed()
        self.thread = threading.Thread(target=self._loop, name=self.profile, daemon=True)

    def _model_busy(self) -> bool:
        with self.lock:
            return self.stop.is_set() or self.monitor.pending is not None or self.maintenance_busy

    @staticmethod
    def inactive_model_state() -> dict:
        return {
            'status': 'disabled',
            'name': '',
            'endpoint': '',
            'connected': False,
            'details': {},
            'checked_at': None,
            'stale': False,
            'error': '',
            'log_error': '',
            'fault': None,
            'progress': None,
            'health_error': '',
            'operation': None,
            'tasks': [],
            'task_error': '',
            'catalog': [],
            'owned': False,
            'pid': None,
            'loaded': [],
            'resident_checked_at': None,
            'resources': {},
            'resources_checked_at': None,
            'deployment': None,
            'executable': '',
            'runtime_plan': None,
            'policy': {**DEFAULT_POLICY, 'autostart': False, 'auto_restart': False},
            'policy_presets': {},
            'recovery': {'attempts_in_window': 0, 'message': ''},
            'validation': None,
            'previous_name': None,
            'validations': [],
            'config_path': '',
            'health_interval_seconds': None,
        }

    def start(self):
        if self.models is not None:
            self.models.start_health()
        self.thread.start()

    @property
    def acquisition_revision(self) -> int:
        return self.shared_assets.current_revision()

    def require_preview_idle(self):
        if self.preview_saving > 0:
            raise RuntimeError('预览样本留存进行中，请等待完成后操作')

    def begin_maintenance(self):
        model_guard = self.models.lock if self.models is not None else nullcontext()
        with model_guard:
            with self.lock:
                if (self.maintenance_busy or self.write_requests > 1 or self.running or self.vision_loading or
                        self.replay_loading or self.regime_loading or self.vision_frame is not None or
                        self.is_stream_frame_pending() or self.preview_saving > 0 or
                        self.monitor.pending is not None or
                        (self.forecast_backtests is not None and self.forecast_backtests.has_active_jobs()) or
                        (self.models is not None and self.models.operation is not None) or
                        (self.line_control is not None and self.line_control.snapshot()['state'] == 'pending')):
                    raise RuntimeError('请先暂停采集并等待其他保存、加载、复核、模型或控制反馈任务结束，再执行存储维护')
                self.maintenance_busy = True
                self._state_epoch += 1

    def request_review(self, session: str, event_id: int, context: str) -> None:
        if self.models is None:
            raise RuntimeError('Lab 不启用实时语言模型复核')
        with self.models.lock:
            with self.lock:
                if self.maintenance_busy:
                    raise RuntimeError('存储维护进行中，请等待完成后再操作')
                self.require_transition_idle()
                if session != self.monitor.session:
                    raise ValueError("历史会话可人工复核，模型复核仅支持当前会话")
                model = self.models.review_gate()
                if model['operation'] is not None:
                    raise RuntimeError('模型管理操作进行中，请等待完成')
                if not model['connected']:
                    raise RuntimeError("请先在本地模型页启动服务或核验连接")
                self.monitor.request_review(
                    context, model['name'], model['endpoint'],
                    incident_id=event_id, deployment=model['validation'], policy=model['policy'],
                )
                self._state_epoch += 1

    def end_maintenance(self):
        with self.lock: self.maintenance_busy = False

    def _loop(self):
        interval = self.monitor.settings["monitoring"]["refresh_seconds"]
        next_capture = time.monotonic()
        while not self.stop.wait(0.03):
            with self.lock:
                self.monitor.poll_review()
                if self.vision_frame is not None:
                    try:
                        self.finish_vision()
                    except (RuntimeError, ValueError, cv2.error):
                        self.running = False
                if self.stream_frame is not None:
                    try:
                        self.finish_stream()
                    except (RuntimeError, ValueError, cv2.error):
                        self.running = False
                if (
                    self.running
                    and self.vision_frame is None
                    and self.stream_frame is None
                    and time.monotonic() >= next_capture
                ):
                    try:
                        self.sample()
                    except (RuntimeError, ValueError, cv2.error):
                        pass  # sample preserves the capture failure in state
                    next_capture = time.monotonic() + interval

    def sample(self):
        if self.profile == 'lab' and self.replay is None:
            raise RuntimeError('Lab 只允许显式固定回放，不允许实时采样')
        if self.vision_loading or self.vision_frame is not None or self.stream_frame is not None:
            raise RuntimeError('视觉模型加载或上一帧推理／流对齐进行中，请等待完成')
        if self.replay_loading or self.regime_loading:
            raise RuntimeError('回放或工况准备进行中，请等待完成后操作')
        self.require_preview_idle()
        self.clear_preview()
        try:
            captured_utc = time.time()
            captured_mono = time.monotonic()
            if self.replay is None:
                frame = self.monitor.read()
                if self.monitor.vision is not None:
                    self.monitor.vision.submit(frame)
                    self.vision_frame = frame.copy()
                    self.vision_frame_captured = (captured_utc, captured_mono)
                elif self.monitor.inspection_source.get('kind') == 'external_live_stream':
                    assert self.live_stream is not None
                    _, immediate_record = self.live_stream.submit_frame(
                        frame,
                        session=self.monitor.session,
                        baseline_generation=self.monitor.baseline_generation,
                    )
                    if immediate_record is not None:
                        self.monitor.process(
                            frame, detection_record=immediate_record
                        )
                        self._observe_forecast(captured_utc, captured_mono)
                    else:
                        self.stream_frame = frame.copy()
                        self.stream_frame_captured = (captured_utc, captured_mono)
                else:
                    self.monitor.process(frame, self.scenario, self.intensity)
                    self._observe_forecast(captured_utc, captured_mono)
            else:
                replay = self.replay
                if replay["position"] >= len(replay["samples"]):
                    raise RuntimeError("回放已完成，请在样本管理中重新建立回放")
                sample = replay["samples"][replay["position"]]
                frame = self.datasets.image(replay["dataset_id"], sample)
                package = replay.get("inspection_results")
                record = detection_record(package, sample, replay["position"]) if package else None
                self.monitor.process(frame, sample={**sample, "dataset_id": replay["dataset_id"]}, detection_record=record)
                self._observe_forecast(captured_utc, captured_mono, persist_events=False)
                replay["position"] += 1
                if replay["position"] == len(replay["samples"]):
                    self.running = False
            if self.vision_frame is None and self.stream_frame is None and self.line_control is not None:
                self.line_control.session = self.monitor.session
                self.line_control.observe({**self.monitor.latest, 'session': self.monitor.session})
            self.monitor.capture_error = ""
            self._state_epoch += 1
        except (RuntimeError, ValueError, cv2.error, sqlite3.Error, OSError) as exc:
            self.running = False
            self._state_epoch += 1
            if self.line_control is not None:
                self.line_control.interrupt('采集失败，连续触发计数已清除')
            self.monitor.alerts.interrupt()
            self.monitor.spatial_tracker.reset_streak()
            try:
                if self.monitor.capture_error != str(exc):
                    self.monitor.store.append(self.monitor.session, "capture_error", time.time(), {
                        "error": str(exc), "frame": self.monitor.frame_count,
                        "baseline_generation": self.monitor.baseline_generation,
                        "alert": self.monitor.alerts.snapshot(),
                    })
            except (sqlite3.Error, OSError) as storage_error:
                self.monitor.capture_error = f"{exc}；失败记录也无法保存：{storage_error}"
                raise RuntimeError(self.monitor.capture_error) from exc
            self.monitor.capture_error = str(exc)
            raise RuntimeError(str(exc)) from exc

    def finish_vision(self):
        record = self.monitor.vision.poll()
        if record is None: return
        frame, self.vision_frame = self.vision_frame, None
        cap_times, self.vision_frame_captured = self.vision_frame_captured, None
        cap_utc, cap_mono = cap_times if cap_times is not None else (time.time(), time.monotonic())
        try:
            self.monitor.process(frame, detection_record=record)
            self._observe_forecast(cap_utc, cap_mono)
            self.line_control.session = self.monitor.session
            self.line_control.observe({**self.monitor.latest, 'session': self.monitor.session})
            self.monitor.capture_error = ''
            self._state_epoch += 1
        except (RuntimeError, ValueError, cv2.error, sqlite3.Error, OSError) as exc:
            self.running = False
            self._state_epoch += 1
            self.line_control.interrupt('视觉推理失败，连续触发计数已清除')
            self.monitor.capture_error = str(exc)
            self.monitor.alerts.interrupt()
            self.monitor.spatial_tracker.reset_streak()
            raise RuntimeError(str(exc)) from exc

    def finish_stream(self):
        if self.live_stream is None or self.stream_frame is None:
            return
        record = self.live_stream.poll_frame()
        if record is None:
            return
        frame, self.stream_frame = self.stream_frame, None
        cap_times, self.stream_frame_captured = self.stream_frame_captured, None
        cap_utc, cap_mono = cap_times if cap_times is not None else (time.time(), time.monotonic())
        try:
            self.monitor.process(frame, detection_record=record)
            self._observe_forecast(cap_utc, cap_mono)
            if self.line_control is not None:
                self.line_control.session = self.monitor.session
                self.line_control.observe({**self.monitor.latest, 'session': self.monitor.session})
            self.monitor.capture_error = ''
            self._state_epoch += 1
        except (RuntimeError, ValueError, cv2.error, sqlite3.Error, OSError) as exc:
            self.running = False
            self._state_epoch += 1
            if self.line_control is not None:
                self.line_control.interrupt('实时检测流留证失败，连续触发计数已清除')
            self.monitor.capture_error = str(exc)
            self.monitor.alerts.interrupt()
            self.monitor.spatial_tracker.reset_streak()
            raise RuntimeError(str(exc)) from exc

    def is_stream_frame_pending(self) -> bool:
        return self.stream_frame is not None

    def configure_live_stream(self, command: ConfigureInspectionStreamCommand) -> dict:
        if self.live_stream is None:
            raise RuntimeError('当前运行档案不启用生产实时检测流')
        with self.lock:
            self.require_transition_idle()
            self.require_preview_idle()
            if self.running:
                raise RuntimeError('请先暂停监测，再修改实时检测流配置')
            if self.live_stream.connected:
                self.monitor.reset_baseline('inspection_source_changed')
                self.on_context_changed()
                snap = self.live_stream.configure(command)
                self.monitor.inspection_source = self.live_stream.inspection_source()
                self._state_epoch += 1
                return snap
        return self.live_stream.configure(command)

    def connect_live_stream(self) -> dict:
        if self.live_stream is None:
            raise RuntimeError('当前运行档案不启用生产实时检测流')
        previous_vision = None
        with self.lock:
            self.require_transition_idle()
            self.require_preview_idle()
            if self.running or self.replay is not None:
                raise RuntimeError('请先暂停监测并退出数据集回放，再连接实时检测流')
            self.monitor.poll_review()
            if self.monitor.pending is not None:
                raise RuntimeError('语言模型复核进行中，请等待完成后切换检测源')
            self.monitor.reset_baseline('inspection_source_changed')
            previous_vision = self.monitor.vision
            self.monitor.vision = None
            self.scenario = 'none'
            self.on_context_changed()
            snap = self.live_stream.connect_stream()
            self.monitor.inspection_source = self.live_stream.inspection_source()
            self._state_epoch += 1
        if previous_vision is not None:
            previous_vision.close()
        return snap

    def disconnect_live_stream(self) -> dict:
        if self.live_stream is None:
            raise RuntimeError('当前运行档案不启用生产实时检测流')
        with self.lock:
            self.require_transition_idle()
            self.require_preview_idle()
            if self.running or self.replay is not None:
                raise RuntimeError('请先暂停监测并退出数据集回放，再断开实时检测流')
            self.monitor.poll_review()
            if self.monitor.pending is not None:
                raise RuntimeError('语言模型复核进行中，请等待完成后断开检测源')
            was_active = self.monitor.inspection_source.get('kind') == 'external_live_stream'
            if was_active:
                self.monitor.reset_baseline('inspection_source_changed')
                self.monitor.inspection_source = {
                    'kind': 'reference_residual_demo',
                    'provenance': 'synthetic_fixture',
                }
                self.scenario = 'none'
                self.on_context_changed()
                self._state_epoch += 1
            return self.live_stream.disconnect_stream()

    def observation_context(self) -> dict:
        m = self.monitor
        return {
            'session': m.session,
            'baseline_generation': m.baseline_generation,
            'context_epoch': m.context_epoch,
            'regime_version_id': m.active_regime['version_id'] if m.active_regime else None,
            'active_regime': copy.deepcopy(m.active_regime),
            'can_save_current_baseline': (
                self.profile != 'lab'
                and self.replay is None
                and m.baseline is not None
                and m.calibrated_reference is not None
                and m.calibrated_reference.get('generation') == m.baseline_generation
            ),
        }

    def _observe_forecast(
        self,
        captured_utc: float,
        captured_mono: float,
        *,
        persist_events: bool = True,
    ) -> None:
        """Feed committed frame measurements into ForecastRuntime without failing capture."""
        if not self.forecasting.enabled or self.monitor.latest is None:
            return
        try:
            closed_items = self.forecasting.observe_committed_frame(
                latest=self.monitor.latest,
                captured_utc=captured_utc,
                captured_mono=captured_mono,
            )
            if persist_events and closed_items:
                self.monitor.store.append(
                    self.monitor.session,
                    'forecast_observation',
                    time.time(),
                    {
                        'schema_version': FORECAST_SCHEMA_VERSION,
                        'frame': self.monitor.frame_count,
                        'baseline_generation': self.monitor.baseline_generation,
                        'closed_series': closed_items,
                    },
                )
        except Exception as exc:
            self.forecasting.record_error(str(exc))
            if persist_events:
                try:
                    self.monitor.store.append(
                        self.monitor.session,
                        'forecast_error',
                        time.time(),
                        {
                            'schema_version': FORECAST_SCHEMA_VERSION,
                            'frame': self.monitor.frame_count,
                            'baseline_generation': self.monitor.baseline_generation,
                            'error': str(exc)[:1000],
                        },
                    )
                except (sqlite3.Error, OSError):
                    pass

    def forecasting_snapshot(self, *, override_since_utc: float | None = None) -> dict:
        if not self.forecasting.enabled:
            raise RuntimeError('当前运行档案不启用实时时序预测')
        return self.forecasting.full_snapshot(
            lock=self.lock,
            window_start_utc=override_since_utc,
        )

    def configure_forecasting(self, command: ForecastConfigureCommand) -> dict:
        if not self.forecasting.enabled:
            raise RuntimeError('当前运行档案不启用实时时序预测')
        with self.lock:
            self.require_transition_idle()
            self.require_preview_idle()
            if self.running:
                raise RuntimeError('请先暂停监测，再修改时序预测配置')
            self.monitor.context_epoch += 1
            self.forecasting.configure(command)
            self.on_context_changed()
            self._state_epoch += 1
        return self.forecasting.full_snapshot(lock=self.lock)

    def _safe_forecast_for_snapshot(self) -> dict | None:
        if not self.forecasting.enabled:
            return None
        raw = self.forecasting.snapshot_in_lock()
        series_summary: dict[str, dict] = {}
        for name, item in (raw.get('series') or {}).items():
            env = item.get('envelope') or {}
            ttd = env.get('time_to_threshold') or {}
            slope = env.get('slope') or {}
            cp = env.get('changepoint') or {}
            series_summary[name] = {
                'status': env.get('status'),
                'reason': env.get('reason', ''),
                'valid_bucket_count': env.get('valid_bucket_count', 0),
                'slope_per_second': slope.get('per_second') if isinstance(slope, dict) else None,
                'changepoint_detected': bool(cp.get('detected')) if isinstance(cp, dict) else False,
                'cusum_score': cp.get('cusum_score') if isinstance(cp, dict) else None,
                'time_to_threshold': {
                    'status': ttd.get('status'),
                    'T_low_seconds': ttd.get('T_low_seconds'),
                    'T_mid_seconds': ttd.get('T_mid_seconds'),
                    'T_high_seconds': ttd.get('T_high_seconds'),
                    'forecast_horizon_seconds': ttd.get('forecast_horizon_seconds'),
                },
            }
        shift_metrics: dict[str, dict] = {}
        for name, sm in ((raw.get('distribution_shift') or {}).get('metrics') or {}).items():
            shift_metrics[name] = {
                'status': sm.get('status'),
                'psi': sm.get('psi'),
                'wasserstein': sm.get('wasserstein'),
                'mmd2': sm.get('mmd2'),
                'valid_current_count': sm.get('valid_current_count'),
                'valid_reference_count': sm.get('valid_reference_count'),
            }
        return {
            'schema_version': raw.get('schema_version'),
            'status': raw.get('status'),
            'bucket_seconds': (raw.get('config') or {}).get('bucket_seconds'),
            'series': series_summary,
            'distribution_shift': {
                'status': (raw.get('distribution_shift') or {}).get('status'),
                'metrics': shift_metrics,
            },
        }

    def on_context_changed(self):
        """Invalidate transient preview, live-stream and forecasting state after a context change."""
        self.clear_preview()
        self.vision_frame_captured = None
        self.stream_frame = None
        self.stream_frame_captured = None
        self.monitor.spatial_tracker.reset()
        self.monitor.last_heatmap_png = None
        if self.monitor.vision is not None and hasattr(self.monitor.vision, 'consume_spatial'):
            self.monitor.vision.consume_spatial()
        if self.live_stream is not None:
            self.live_stream.on_context_changed()
        if self.forecasting.enabled:
            m = self.monitor
            self.forecasting.reset_context(
                session=m.session,
                baseline_generation=m.baseline_generation,
                context_epoch=m.context_epoch,
                regime_version_id=m.active_regime['version_id'] if m.active_regime else None,
                baseline=m.baseline,
                reference_records=m.reference_records,
                inspection_source=m.inspection_source,
                thresholds=m.detector.thresholds,
            )

    def require_vision_idle(self):
        if self.vision_loading or self.vision_frame is not None or self.is_stream_frame_pending():
            raise RuntimeError('请等待当前视觉模型加载／推理完成后操作')

    def require_transition_idle(self):
        self.require_vision_idle()
        if self.replay_loading:
            raise RuntimeError('回放准备进行中，请等待完成后操作')
        if self.regime_loading:
            raise RuntimeError('工况切换准备进行中，请等待完成后操作')

    def connect_vision(self, root: Path, timeout_seconds: float, model_id: str | None = None) -> dict:
        return run_vision_transition(self, root, timeout_seconds, model_id)

    def disconnect_vision(self) -> dict:
        previous = None
        with self.lock:
            self.require_transition_idle()
            self.require_preview_idle()
            if self.running or self.replay is not None:
                raise RuntimeError('请暂停监测并切回普通采集源，再连接视觉模型')
            if self.monitor.pending is not None:
                raise RuntimeError('语言模型复核进行中，请等待完成')
            self.monitor.reset_baseline('visual_detector_changed')
            previous = self.monitor.vision
            self.monitor.vision = None
            self.monitor.inspection_source = {'kind': 'reference_residual_demo', 'provenance': 'synthetic_fixture'}
            self.scenario = 'none'
            self.on_context_changed()
            self.vision_management_error = ''
            self._state_epoch += 1
        if previous is not None:
            previous.close()
        return {'status': 'disabled'}

    def activate_vision(self, runtime):
        self.require_transition_idle()
        self.require_preview_idle()
        if self.running or self.replay is not None:
            raise RuntimeError('请暂停监测并切回普通采集源，再连接视觉模型')
        if self.monitor.pending is not None:
            raise RuntimeError('语言模型复核进行中，请等待完成')
        self.monitor.reset_baseline('visual_detector_changed')
        previous = self.monitor.vision
        self.monitor.vision = runtime
        self.monitor.inspection_source = ({'kind': 'local_visual', 'provenance': runtime.producer['provenance'],
            'producer': runtime.producer, 'model_id': runtime.id} if runtime else
            {'kind': 'reference_residual_demo', 'provenance': 'synthetic_fixture'})
        self.scenario = 'none'; self.on_context_changed()
        self._state_epoch += 1
        if previous is not None: previous.close()

    def clear_preview(self):
        self.preview = None
        self.preview_content = None
        self.preview_deadline = 0.0
        self.preview_error = ""

    def preview_capture(self):
        self.require_transition_idle()
        self.require_preview_idle()
        if self.running or self.replay is not None:
            raise RuntimeError("请暂停监测并切回普通采集源，再进行取景预检")
        self.clear_preview()
        try:
            frame = self.monitor.read()
            quality = ImageQualityAnalyzer().analyze(frame).to_dict()
            reasons = quality_reasons(quality)
            if any(not math.isfinite(value) for value in quality.values()):
                raise RuntimeError("取景指标无效")
            ok, encoded = cv2.imencode(".png", frame)
            if not ok:
                raise RuntimeError("预检图像编码失败")
            properties = self.monitor.camera.get_properties()
            properties = {key: value if isinstance(value, (int, float)) and math.isfinite(value) else None
                          for key, value in properties.items()}
            preview = {"token": uuid.uuid4().hex, "created": datetime.now(timezone.utc).isoformat(),
                       "captured_timestamp": time.time(), "session": self.monitor.session,
                       "generation": self.monitor.baseline_generation, "source": self.monitor.source,
                       "source_properties": properties, "image_quality": quality,
                       "quality_reasons": reasons, "usable_for_baseline": not reasons,
                       "remaining_seconds": 60.0,
                       "normalization": "640x480 BGR; INTER_AREA; PNG"}
            self.preview_content = encoded.tobytes()
            self.preview_deadline = time.monotonic() + 60
            self.preview = preview
            return preview
        except (RuntimeError, ValueError, cv2.error, OSError) as exc:
            self.preview_error = str(exc)
            raise RuntimeError(str(exc)) from exc

    def save_preview(self, batch_id: str, token: str, split: str, origin: str, conditions: dict, label: dict):
        write_token = self.shared_assets.begin_write()
        reserved = False
        published = False
        try:
            with self.lock:
                self.require_transition_idle()
                if self.running or self.replay is not None:
                    raise RuntimeError("请暂停监测并切回普通采集源，再留存预览")
                preview = self.preview
                content = self.preview_content
                if (preview is None or token != preview["token"] or content is None or
                        preview["session"] != self.monitor.session or preview["generation"] != self.monitor.baseline_generation
                        or time.monotonic() > self.preview_deadline):
                    raise RuntimeError("预览已失效，请重新采集一帧再留存")
                preview_snapshot = copy.deepcopy(preview)
                content_bytes = bytes(content)
                effective_origin = ("synthetic" if preview_snapshot["source"] == "synthetic"
                                    else "real" if preview_snapshot["source"] == "camera" else origin)
                self.preview_saving += 1
                reserved = True
            with self.shared_assets.io_lock, acquisition_io():
                record = self.acquisition.save(
                    batch_id, preview_snapshot, content_bytes,
                    split=split, origin=effective_origin, conditions=conditions, label=label,
                )
            published = True
            return record
        finally:
            if reserved:
                with self.lock:
                    self.preview_saving -= 1
            self.shared_assets.end_write(write_token, bump_revision=published)

    def prepare_replay(self, dataset_id: str, result_id: str | None = None):
        """Validate and calibrate outside workstation lock; commit atomically on verification."""
        return run_replay_transition(self, dataset_id, result_id)

    def open_source(self, mode: str, device: int, path: Path | None):
        if self.profile == 'lab':
            raise RuntimeError('Lab 禁止打开实时采集源')
        old_monitor = None
        with self.lock:
            self.require_transition_idle()
            self.require_preview_idle()
            if self.replay is not None:
                self.monitor.poll_review()
                if self.monitor.pending is not None:
                    raise RuntimeError("模型复核进行中，请等待完成后切换采集源")
                candidate = Monitor(self.monitor.store.path)
                if self.live_stream is not None:
                    candidate.live_stream_reference_resolver = (
                        lambda img, idx: self.live_stream.resolve_reference_frame(
                            img, session=candidate.session, index=idx
                        )
                    )
                try:
                    candidate.open_source(mode, device, path)
                    self.monitor.store.append_many(self.monitor.session, self.monitor.alert_closure("source_changed"))
                except Exception:
                    candidate.close()
                    raise
                old_monitor = self.monitor
                candidate.context_epoch = max(candidate.context_epoch, old_monitor.context_epoch + 1)
                candidate.forecast_snapshot_provider = self._safe_forecast_for_snapshot
                self.monitor = candidate
            else:
                self.monitor.open_source(mode, device, path)
            self.running = False
            self.replay = None
            self.scenario = "none"
            self.on_context_changed()
            self._state_epoch += 1
        if old_monitor is not None:
            old_monitor.close()

    def replay_state(self):
        if self.replay is None:
            return None
        r = self.replay
        return {"dataset_id": r["dataset_id"], "name": r["manifest"]["name"],
                "position": r["position"], "total": len(r["samples"]),
                "completed": r["position"] == len(r["samples"]), "fingerprint": r["fingerprint"]}

    def replay_history(self):
        return HistoryQueries(capture_history(self)).replay_history()

    def export_replay(self, session: str | None = None):
        return HistoryQueries(capture_history(self)).export_replay(session)

    def state(self, history_token=None):
        with self.lock:
            m = self.monitor
            store = m.store
            session = m.session
            token = f'{session}:{m.baseline_generation}:{m.frame_count}:{len(m.history)}'
            pending_review = m.pending is not None
            review_error = m.review_error
            result = {
                "session": session, "running": self.running, "source": m.source,
                "maintenance_busy": self.maintenance_busy,
                "line_control": self.line_control.snapshot() if self.line_control is not None else None,
                "scenario": self.scenario, "intensity": self.intensity,
                "frame_count": m.frame_count, "baseline": copy.deepcopy(m.baseline), "latest": copy.deepcopy(m.latest),
                "history_token": token, "capture_error": m.capture_error,
                "replay": self.replay_state(),
                "inspection_source": copy.deepcopy(m.inspection_source),
                "vision_management_error": self.vision_management_error,
                "vision_runtime": {'status': 'loading', 'pending': False, 'error': ''} if self.vision_loading else
                                  m.vision.state() if m.vision else {'status': 'disabled', 'pending': False, 'error': ''},
                "acquisition": {"preview": None if self.preview is None else {
                                    **self.preview, "remaining_seconds": max(0.0, self.preview_deadline - time.monotonic())},
                                "error": self.preview_error,
                                "revision": self.acquisition_revision},
                "alert": m.alerts.snapshot(), "baseline_attempt": copy.deepcopy(m.baseline_attempt),
                "thresholds": copy.deepcopy(m.detector.thresholds), "baseline_generation": m.baseline_generation,
                "context": self.observation_context(),
                "inspection_stream": (
                    {
                        **(stream_snap := self.live_stream.snapshot()),
                        "status": "processing" if self.stream_frame is not None else stream_snap["status"],
                    }
                    if self.live_stream is not None
                    else None
                ),
            }
            if history_token != token:
                result['history'] = list(m.history)
        model_snapshot = self.models.snapshot() if self.models is not None else self.inactive_model_state()
        result["event_revision"] = store.revision(session)
        result["model"] = {**model_snapshot, "pending": pending_review, "review_error": review_error}
        return result

    def close(self):
        self.stop.set()
        try:
            try:
                if self.line_control is not None:
                    self.line_control.close()
            finally:
                try:
                    if self.models is not None:
                        self.models.close()
                finally:
                    try:
                        self.forecasting.close()
                    finally:
                        if self.forecast_backtests is not None:
                            self.forecast_backtests.close()
        finally:
            if self.thread.is_alive():
                self.thread.join(timeout=10)
            with self.lock:
                self.running = False
                self.monitor.close()

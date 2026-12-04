"""Cross-instance shared asset I/O serialization, revisioning and backup write freeze."""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
import threading
import uuid

from src.acquisition import AcquisitionStore, acquisition_io
from src.datasets import DatasetStore
from src.inspection.results import ResultStore


@dataclass(frozen=True)
class AssetWriteToken:
    id: str


@dataclass(frozen=True)
class AssetFreezeToken:
    id: str


class SharedAssets:
    """Own shared dataset, capture-draft and upstream-result stores across Production and Lab.

    Lock discipline:
    - `meta_lock` (`G`) is held only for in-memory token/revision bookkeeping; never does I/O or nests locks.
    - `io_lock` (`A`) serializes mutable draft reads/writes and asset imports; never held with workstation locks.
    """

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.datasets = DatasetStore(self.root / "datasets")
        self.acquisition = AcquisitionStore(self.root / "acquisition", self.datasets)
        self.results = ResultStore(self.root / "inspection-results", self.datasets)
        self.io_lock = threading.RLock()
        self.meta_lock = threading.Lock()
        self._revision = 0
        self._active_writes: set[str] = set()
        self._freeze_token: str | None = None

    def current_revision(self) -> int:
        with self.meta_lock:
            return self._revision

    def is_frozen(self) -> bool:
        with self.meta_lock:
            return self._freeze_token is not None

    def active_write_count(self) -> int:
        with self.meta_lock:
            return len(self._active_writes)

    def begin_write(self) -> AssetWriteToken:
        with self.meta_lock:
            if self._freeze_token is not None:
                raise RuntimeError("存储维护进行中，请等待完成后再操作")
            token = AssetWriteToken(uuid.uuid4().hex)
            self._active_writes.add(token.id)
            return token

    def end_write(self, token: AssetWriteToken | None, *, bump_revision: bool = False) -> None:
        if token is None:
            return
        with self.meta_lock:
            if token.id in self._active_writes:
                self._active_writes.remove(token.id)
                if bump_revision:
                    self._revision += 1

    def freeze_writes(self) -> AssetFreezeToken:
        with self.meta_lock:
            if self._freeze_token is not None or self._active_writes:
                raise RuntimeError("请先暂停采集并等待其他保存、加载、复核、模型或控制反馈任务结束，再执行存储维护")
            token = AssetFreezeToken(uuid.uuid4().hex)
            self._freeze_token = token.id
            return token

    def thaw_writes(self, token: AssetFreezeToken | None) -> None:
        if token is None:
            return
        with self.meta_lock:
            if self._freeze_token == token.id:
                self._freeze_token = None

    @contextmanager
    def read_scope(self, *, map_os_error: bool = False):
        error_guard = acquisition_io() if map_os_error else nullcontext()
        with self.io_lock, error_guard:
            yield

    @contextmanager
    def write_scope(self, *, bump_revision: bool = False, map_os_error: bool = False):
        token = self.begin_write()
        published = False
        error_guard = acquisition_io() if map_os_error else nullcontext()
        try:
            with self.io_lock, error_guard:
                yield
                published = bump_revision
        finally:
            self.end_write(token, bump_revision=published)

import threading
import time
from dataclasses import asdict, dataclass, field
from queue import Queue
from typing import Any, Dict, Optional


class RunCancelled(Exception):
    pass


@dataclass
class Event:
    stage: int
    type: str
    data: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AgentContext:
    def __init__(
        self,
        run_id: str,
        cancel_event: Optional[threading.Event] = None,
        event_queue: Optional[Queue] = None,
    ):
        self.run_id = run_id
        self.cancel_event = cancel_event or threading.Event()
        self.event_queue = event_queue or Queue()

    def emit(self, stage: int, type_: str, **data: Any) -> None:
        self.event_queue.put(Event(stage=stage, type=type_, data=data))

    def check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise RunCancelled()

    @classmethod
    def null(cls) -> "AgentContext":
        return _NullContext()


class _NullContext(AgentContext):
    def __init__(self):
        self.run_id = "null"
        self.cancel_event = threading.Event()
        self.event_queue = Queue()

    def emit(self, stage: int, type_: str, **data: Any) -> None:
        pass

    def check_cancel(self) -> None:
        pass

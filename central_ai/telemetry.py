import time

from .models import EngineEvent


def log_engine(engine, detail, started=None, ok=True):
    ms = int((time.monotonic() - started) * 1000) if started is not None else None
    EngineEvent.objects.create(engine=engine, detail=str(detail)[:300],
                               duration_ms=ms, ok=ok)
"""The current caller (tenant + user) for code deep inside an agent (LLM wrapper, loggers, file paths).

contextvars follow async code automatically but NOT new threads: start background work with
run_in_thread(...) so the worker still knows which customer it works for.
"""
import contextvars
import threading

from .auth import Caller

_current: contextvars.ContextVar[Caller | None] = contextvars.ContextVar("growactive_caller", default=None)


def set_caller(c: Caller | None):
    return _current.set(c)


def caller() -> Caller:
    c = _current.get()
    if c is None:
        raise RuntimeError("No tenant in context: call this inside a request, or start threads with run_in_thread()")
    return c


def caller_or_none() -> Caller | None:
    return _current.get()


def carry(fn):
    """fn for a ThreadPoolExecutor (or any other thread): every call runs with the context of the thread that
    called carry(), in its own copy, so parallel calls do not share one Context.
        with ThreadPoolExecutor(4) as ex: ex.map(carry(work), items)"""
    ctx = contextvars.copy_context()

    def run(*a, **k):
        return ctx.copy().run(fn, *a, **k)
    return run


def run_in_thread(fn, *args, name: str | None = None, **kwargs) -> threading.Thread:
    """threading.Thread that keeps the current tenant/user. Returns the started thread."""
    ctx = contextvars.copy_context()
    t = threading.Thread(target=ctx.run, args=(fn, *args), kwargs=kwargs, name=name, daemon=True)
    t.start()
    return t

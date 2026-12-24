"""Create an isolated process tree *before* loading the model or starting helpers."""

import multiprocessing as mp
import os
import signal
import sys
import threading
from contextlib import suppress


def configure_pdf_helpers(*, worker: bool = False) -> None:
    """Only configure processes we own. Never override the SDK host's start method.

    BabelDOC 0.8.2 uses multiprocessing.Process for saving PDFs. Linux before
    Python 3.14 defaults to forking the application's multi-threaded HTTP runtime.
    """
    if sys.platform.startswith("linux") and (
        worker or mp.get_start_method(allow_none=True) is None
    ):
        mp.set_start_method("forkserver", force=worker)


def isolate_worker() -> None:
    if os.name == "nt":
        _join_kill_on_close_job()
    else:
        os.setsid()
    configure_pdf_helpers(worker=True)
    parent = mp.parent_process()
    if parent is not None:
        # A blocked HTTP call or PDF writer can outlive the control pipe.
        # A new service may already be reconciling this workspace after a
        # supervisor crash, so do not wait for the executor to drain.
        def stop_with_parent():
            parent.join()
            if os.name == "nt":
                os._exit(1)  # closes the last handle of our kill-on-close job
            kill_group(os.getpid())

        threading.Thread(target=stop_with_parent, daemon=True, name="watch-supervisor").start()


def _join_kill_on_close_job() -> None:
    # The worker is the only holder of this non-inheritable handle. Even TerminateProcess
    # closes it and takes down embedded Python subprocesses created by the PDF writer.
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    import ctypes as c
    from ctypes import wintypes as w

    class Limits(c.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", c.c_int64),
            ("PerJobUserTimeLimit", c.c_int64),
            ("LimitFlags", w.DWORD),
            ("MinimumWorkingSetSize", c.c_size_t),
            ("MaximumWorkingSetSize", c.c_size_t),
            ("ActiveProcessLimit", w.DWORD),
            ("Affinity", c.c_size_t),
            ("PriorityClass", w.DWORD),
            ("SchedulingClass", w.DWORD),
        ]

    class Extended(c.Structure):
        _fields_ = [
            ("BasicLimitInformation", Limits),
            ("IoInfo", c.c_uint64 * 6),
            ("ProcessMemoryLimit", c.c_size_t),
            ("JobMemoryLimit", c.c_size_t),
            ("PeakProcessMemoryUsed", c.c_size_t),
            ("PeakJobMemoryUsed", c.c_size_t),
        ]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (
        not handle
        or not kernel.SetInformationJobObject(handle, 9, c.byref(info), c.sizeof(info))
        or not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess())
    ):
        raise c.WinError(c.get_last_error())


def kill_group(pid: int):
    if os.name != "nt":
        # On crash the leader may already have exited while its process group still exists.
        with suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)

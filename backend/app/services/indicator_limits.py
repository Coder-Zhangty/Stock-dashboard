"""OS-enforced limits for the trusted indicator subprocess."""
import os

MEMORY_LIMIT = 256 * 1024 * 1024


def restrict_worker():
    if os.name != "nt":
        import resource

        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = min(MEMORY_LIMIT, hard) if hard != resource.RLIM_INFINITY else MEMORY_LIMIT
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        return

    import ctypes as c
    from ctypes import wintypes as w

    class BasicLimits(c.Structure):
        _fields_ = [
            ("process_time", c.c_longlong), ("job_time", c.c_longlong), ("flags", w.DWORD),
            ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t), ("active_processes", w.DWORD),
            ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD),
        ]

    class ExtendedLimits(c.Structure):
        _fields_ = [("basic", BasicLimits), ("io_counts", c.c_ulonglong * 6),
                    ("process_memory", c.c_size_t), ("job_memory", c.c_size_t),
                    ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]

    dll = c.WinDLL("kernel32", use_last_error=True)
    dll.CreateJobObjectW.argtypes = (c.c_void_p, w.LPCWSTR)
    dll.CreateJobObjectW.restype = w.HANDLE
    dll.SetInformationJobObject.argtypes = (w.HANDLE, c.c_int, c.c_void_p, w.DWORD)
    dll.SetInformationJobObject.restype = w.BOOL
    dll.GetCurrentProcess.restype = w.HANDLE
    dll.AssignProcessToJobObject.argtypes = (w.HANDLE, w.HANDLE)
    dll.AssignProcessToJobObject.restype = w.BOOL
    dll.CloseHandle.argtypes = (w.HANDLE,)
    limits = ExtendedLimits()
    limits.basic.flags = 0x100 | 0x8  # JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
    limits.basic.active_processes = 1
    limits.process_memory = MEMORY_LIMIT
    job = dll.CreateJobObjectW(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    try:
        if not dll.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        if not dll.AssignProcessToJobObject(job, dll.GetCurrentProcess()):
            raise c.WinError(c.get_last_error())
    finally:
        dll.CloseHandle(job)

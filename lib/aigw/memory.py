"""本使用者的另一個程序占用多少記憶體，算法同 macOS。"""
import ctypes

MB = 1024 * 1024

_system = ctypes.CDLL(None)  # libSystem，每個程序都已載入；它也包含 libproc


class _Usage(ctypes.Structure):
    """<sys/resource.h> 的 `struct rusage_info_v0`。"""

    _fields_ = [("uuid", ctypes.c_uint8 * 16), ("before", ctypes.c_uint64 * 7),
                ("phys_footprint", ctypes.c_uint64), ("after", ctypes.c_uint64 * 2)]


def footprint(pid: int) -> int:
    """程序的 `phys_footprint`（位元組）；程序已不在時為 0。

    「活動監視器」與 `footprint` 顯示的就是這個數字。和常駐大小不同，它計入程序在 GPU 上配置的記憶體，以及
    被壓縮或換出的部分。
    """
    usage = _Usage()
    if _system.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(0), ctypes.byref(usage)) != 0:
        return 0
    return int(usage.phys_footprint)


def memory_pressure_level() -> int:
    """回傳 macOS 的虛擬記憶體壓力等級：1=正常，2=警告，4=嚴重（非 macOS 或出錯時為 1）。"""
    level = ctypes.c_int(1)
    size = ctypes.c_size_t(ctypes.sizeof(level))
    try:
        rc = _system.sysctlbyname(
            b"kern.memorystatus_vm_pressure_level",
            ctypes.byref(level),
            ctypes.byref(size),
            None,
            ctypes.c_size_t(0),
        )
        return int(level.value) if rc == 0 and level.value > 0 else 1
    except AttributeError:
        return 1

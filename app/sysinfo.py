"""Cross-platform system info (disk free space, RAM, CPU) with zero external dependencies."""
import ctypes
import os
import shutil
import sys


def _ram_info():
    if sys.platform == "win32":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            total = m.ullTotalPhys / 2**30
            used = (m.ullTotalPhys - m.ullAvailPhys) / 2**30
            return {"used_gb": round(used, 1), "total_gb": round(total, 1), "pct": int(m.dwMemoryLoad)}
    elif os.path.isfile("/proc/meminfo"):
        vals = {}
        with open("/proc/meminfo") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    vals[parts[0].rstrip(":")] = int(parts[1])
        total_kb = vals.get("MemTotal", 0)
        avail_kb = vals.get("MemAvailable", vals.get("MemFree", 0))
        if total_kb:
            used_kb = total_kb - avail_kb
            return {
                "used_gb": round(used_kb / 2**20, 1),
                "total_gb": round(total_kb / 2**20, 1),
                "pct": int(round(used_kb * 100 / total_kb)),
            }
    return None


def _cpu_load():
    if hasattr(os, "getloadavg"):
        try:
            load1 = os.getloadavg()[0]
            cpus = os.cpu_count() or 1
            return {"load_1m": round(load1, 2), "cores": cpus, "pct": min(100, int(round(load1 * 100 / cpus)))}
        except OSError:
            pass
    return {"cores": os.cpu_count() or 1}


def collect(folders=()):
    """Return dict with ram, cpu, and free/total disk space for each unique drive/mount."""
    disks = []
    seen = set()
    targets = list(folders) or [os.path.expanduser("~")]
    for folder in targets:
        if not os.path.exists(folder):
            continue
        key = os.path.splitdrive(os.path.abspath(folder))[0].upper() if sys.platform == "win32" else os.stat(folder).st_dev
        if key in seen:
            continue
        seen.add(key)
        try:
            u = shutil.disk_usage(folder)
            disks.append({
                "label": key if isinstance(key, str) and key else folder,
                "free_gb": round(u.free / 2**30, 1),
                "total_gb": round(u.total / 2**30, 1),
                "pct_used": int(round((u.total - u.free) * 100 / u.total)) if u.total else 0,
            })
        except OSError:
            pass
    return {"ram": _ram_info(), "cpu": _cpu_load(), "disks": disks}

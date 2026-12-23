"""One read-only "is this Windows service running?" check, shared by every script sent to the handheld."""

from __future__ import annotations

# Service handles are 64-bit pointers. ctypes assumes 32-bit integers unless told otherwise, which cuts the
# handle in half and makes every installed service look missing, so the types below must stay declared.
SERVICE_STATE_REMOTE_SNIPPET = r"""
import ctypes, os
from ctypes import wintypes

def ally_service_state(svc_name):
    '''Return Running, Stopped, Not installed, or Unknown.'''
    if os.name != "nt" or not hasattr(ctypes, "windll"):
        return "Unknown"
    try:
        adv = ctypes.windll.advapi32
        try:
            adv.OpenSCManagerW.restype = ctypes.c_void_p
            adv.OpenServiceW.restype = ctypes.c_void_p
            adv.OpenServiceW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD]
            adv.QueryServiceStatus.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            adv.CloseServiceHandle.argtypes = [ctypes.c_void_p]
        except AttributeError:
            pass
        scm = adv.OpenSCManagerW(None, None, 0x0001)
        if not scm:
            return "Unknown"
        try:
            svc = adv.OpenServiceW(scm, svc_name, 0x0004)
            if not svc:
                # 5 is "access denied": the service is there, but this account may not look at it.
                return "Unknown" if getattr(ctypes, "GetLastError", lambda: 0)() == 5 else "Not installed"
            try:
                status = (wintypes.DWORD * 7)()
                if adv.QueryServiceStatus(svc, ctypes.byref(status)):
                    return "Running" if status[1] == 4 else "Stopped"
                return "Unknown"
            finally:
                adv.CloseServiceHandle(svc)
        finally:
            adv.CloseServiceHandle(scm)
    except Exception:
        return "Unknown"
"""

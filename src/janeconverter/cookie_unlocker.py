"""Robust, lock-aware browser cookie database reading for yt-dlp.

On Windows, Chromium-based browsers (Chrome, Edge, Brave, Vivaldi, Opera) lock
their cookie database (Network\\Cookies) exclusively while running. This module
uses non-destructive Win32 handle duplication to safely stream a snapshot of the
active cookie database without terminating or disrupting running browser processes,
background network services, or active WebSockets.
"""

from __future__ import annotations

import os
import shutil
import struct
import threading
from typing import TYPE_CHECKING, Any, List, Optional

if TYPE_CHECKING:
    import sqlite3

from .paths import clean_windows_path as clean_nt_path

# Win32 / NT API definitions for non-destructive handle duplication
if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    rstrtmgr = ctypes.windll.rstrtmgr

    kernel32.DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.DuplicateHandle.restype = wintypes.BOOL

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE

    kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD

    kernel32.GetFileType.argtypes = [wintypes.HANDLE]
    kernel32.GetFileType.restype = wintypes.DWORD

    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL

    kernel32.SetFilePointerEx.argtypes = [
        wintypes.HANDLE,
        wintypes.LARGE_INTEGER,
        ctypes.POINTER(wintypes.LARGE_INTEGER),
        wintypes.DWORD,
    ]
    kernel32.SetFilePointerEx.restype = wintypes.BOOL

    class RM_UNIQUE_PROCESS(ctypes.Structure):
        _fields_ = [
            ("dwProcessId", wintypes.DWORD),
            ("ProcessStartTime", wintypes.FILETIME),
        ]

    class RM_PROCESS_INFO(ctypes.Structure):
        _fields_ = [
            ("Process", RM_UNIQUE_PROCESS),
            ("strAppName", wintypes.WCHAR * 256),
            ("strServiceShortName", wintypes.WCHAR * 64),
            ("ApplicationType", wintypes.DWORD),
            ("AppStatus", wintypes.DWORD),
            ("TSSessionId", wintypes.DWORD),
            ("bRestartable", wintypes.BOOL),
        ]

    SystemExtendedHandleInformation = 64

    class SYSTEM_HANDLE_TABLE_ENTRY_INFO_EX(ctypes.Structure):
        _fields_ = [
            ("Object", ctypes.c_void_p),
            ("UniqueProcessId", ctypes.c_size_t),
            ("HandleValue", ctypes.c_size_t),
            ("GrantedAccess", wintypes.ULONG),
            ("CreatorBackTraceIndex", wintypes.USHORT),
            ("ObjectTypeIndex", wintypes.USHORT),
            ("HandleAttributes", wintypes.ULONG),
            ("Reserved", wintypes.ULONG),
        ]


# Access masks known to deadlock kernel calls on synchronous pipes.
def is_safe_candidate_handle_entry(
    granted_access: int,
    object_type_index: int,
    file_object_type_index: Optional[int] = None,
) -> bool:
    """Return True if a kernel handle table entry is safe to duplicate and inspect."""
    if file_object_type_index is not None and object_type_index != file_object_type_index:
        return False
    # Disk handles readable by SQLite always include FILE_READ_DATA (0x0001).
    if granted_access and not (granted_access & 0x0001):
        return False
    return True


def _query_disk_handle_path(target_handle: Any, timeout_sec: float = 0.1) -> tuple[bool, str]:
    """Query file type and final NT path on a bounded daemon thread to prevent Win32 pipe deadlocks."""
    FILE_TYPE_DISK = 1
    result: list[tuple[bool, str]] = []

    def _probe():
        try:
            if kernel32.GetFileType(target_handle) != FILE_TYPE_DISK:
                result.append((False, ""))
                return
            path_buf = ctypes.create_unicode_buffer(1024)
            plen = kernel32.GetFinalPathNameByHandleW(target_handle, path_buf, 1024, 0)
            result.append((True, path_buf.value if plen > 0 else ""))
        except Exception:
            result.append((False, ""))

    worker = threading.Thread(target=_probe, daemon=True)
    worker.start()
    worker.join(timeout=timeout_sec)
    if worker.is_alive() or not result:
        return False, ""
    return result[0]


def get_locking_pids(file_path: str) -> List[int]:
    """Query locking PIDs via Restart Manager in strictly read-only mode without shutting down anything."""
    if os.name != "nt" or not file_path or not os.path.exists(file_path):
        return []

    try:
        import ctypes
        from ctypes import wintypes

        rstrtmgr = ctypes.windll.rstrtmgr
        cch_rm_session_key = 32
        session_handle = wintypes.DWORD(0)
        session_key = (wintypes.WCHAR * (cch_rm_session_key + 1))()

        res = rstrtmgr.RmStartSession(ctypes.byref(session_handle), 0, session_key)
        if res != 0:
            return []

        try:
            abs_path = os.path.abspath(file_path)
            files = (wintypes.LPCWSTR * 1)(abs_path)
            res = rstrtmgr.RmRegisterResources(session_handle, 1, files, 0, None, 0, None)
            if res != 0:
                return []

            n_needed = wintypes.UINT(0)
            n_proc = wintypes.UINT(0)
            reboot_reasons = wintypes.DWORD(0)

            # Probe for locking processes (strictly informational, no shutdown)
            rm_err = rstrtmgr.RmGetList(
                session_handle,
                ctypes.byref(n_needed),
                ctypes.byref(n_proc),
                None,
                ctypes.byref(reboot_reasons),
            )
            if rm_err not in (0, 234) or n_needed.value == 0:
                return []

            procs = (RM_PROCESS_INFO * n_needed.value)()
            n_proc.value = n_needed.value
            rm_err2 = rstrtmgr.RmGetList(
                session_handle,
                ctypes.byref(n_needed),
                ctypes.byref(n_proc),
                procs,
                ctypes.byref(reboot_reasons),
            )
            if rm_err2 not in (0, 234):
                return []
            return [p.Process.dwProcessId for p in procs[:n_proc.value]]
        finally:
            rstrtmgr.RmEndSession(session_handle)
    except Exception:
        return []


def _discover_file_object_type_index(
    buf: Any,
    header_size: int,
    count: int,
    entry_struct: struct.Struct,
) -> Optional[int]:
    """Identify the kernel ObjectTypeIndex for File objects using a handle in our own process."""
    try:
        import msvcrt

        my_pid = os.getpid()
        with open(os.devnull, "rb") as probe_file:
            raw_handle = msvcrt.get_osfhandle(probe_file.fileno())
            target_val = int(raw_handle)
            for i in range(count):
                _obj, upid, hval, _access, _bt, obj_type, _attr, _res = entry_struct.unpack_from(
                    buf, header_size + i * entry_struct.size
                )
                if upid == my_pid and hval == target_val:
                    return int(obj_type)
    except Exception:
        pass
    return None


def _snapshot_files_via_handle_duplication(file_pairs: list[tuple[str, str]]) -> dict[str, bool]:
    """Snapshot one or more locked files in a single NtQuerySystemInformation pass."""
    results: dict[str, bool] = {src: False for src, _dst in file_pairs}
    if os.name != "nt" or not file_pairs:
        return results

    try:
        targets_by_norm: dict[str, tuple[str, str]] = {}
        pid_set: set[int] = set()
        pids_ordered: list[int] = []
        for src, dst in file_pairs:
            norm = os.path.normcase(os.path.abspath(src))
            targets_by_norm[norm] = (src, dst)
            for pid in get_locking_pids(src):
                if pid not in pid_set:
                    pid_set.add(pid)
                    pids_ordered.append(pid)

        if not pids_ordered:
            return results

        buf_size = 1024 * 1024 * 16
        max_buf_size = 256 * 1024 * 1024
        buf = ctypes.create_string_buffer(buf_size)
        while True:
            size = wintypes.ULONG(buf_size)
            return_len = wintypes.ULONG(0)
            status = ctypes.c_uint32(
                ntdll.NtQuerySystemInformation(
                    SystemExtendedHandleInformation,
                    buf,
                    size,
                    ctypes.byref(return_len),
                )
            ).value
            if status == 0:
                break
            if status != 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH
                return results
            buf_size *= 2
            if buf_size > max_buf_size:
                return results
            buf = ctypes.create_string_buffer(buf_size)

        ptr_size = ctypes.sizeof(ctypes.c_size_t)
        header_size = 2 * ptr_size
        entry_struct = struct.Struct("<QQQLHHLL" if ptr_size == 8 else "<IIILHHLL")
        entry_size = entry_struct.size
        count = struct.unpack_from("<Q" if ptr_size == 8 else "<I", buf, 0)[0]
        max_entries = max(0, (buf_size - header_size) // entry_size)
        count = min(count, max_entries)

        file_object_type_index = _discover_file_object_type_index(buf, header_size, count, entry_struct)
        curr_proc = kernel32.GetCurrentProcess()

        PROCESS_DUP_HANDLE = 0x0040
        DUPLICATE_SAME_ACCESS = 0x0002
        FILE_BEGIN = 0
        FILE_CURRENT = 1

        pid_handles: dict[int, list[tuple[int, int, int]]] = {p: [] for p in pids_ordered}
        unpack_from = entry_struct.unpack_from
        for i in range(count):
            _obj, upid, hval, granted_access, _bt, obj_type_idx, _attr, _res = unpack_from(
                buf, header_size + i * entry_size
            )
            if upid in pid_set:
                if not is_safe_candidate_handle_entry(granted_access, obj_type_idx, file_object_type_index):
                    continue
                pid_handles[upid].append((hval, granted_access, obj_type_idx))

        remaining_norms = set(targets_by_norm.keys())

        for pid in pids_ordered:
            if not remaining_norms:
                break
            handles = pid_handles.get(pid)
            if not handles:
                continue
            h_proc = kernel32.OpenProcess(PROCESS_DUP_HANDLE, False, pid)
            if not h_proc:
                continue
            try:
                for handle_val, granted_access, obj_type_idx in handles:
                    if not remaining_norms:
                        break
                    if not is_safe_candidate_handle_entry(
                        granted_access, obj_type_idx, file_object_type_index
                    ):
                        continue
                    target_handle = wintypes.HANDLE()
                    ok = kernel32.DuplicateHandle(
                        h_proc,
                        wintypes.HANDLE(handle_val),
                        curr_proc,
                        ctypes.byref(target_handle),
                        0,
                        False,
                        DUPLICATE_SAME_ACCESS,
                    )
                    if ok and target_handle.value:
                        try:
                            is_disk, raw_nt_path = _query_disk_handle_path(target_handle)
                            if is_disk:
                                if file_object_type_index is None:
                                    file_object_type_index = obj_type_idx
                                if raw_nt_path:
                                    clean = clean_nt_path(raw_nt_path)
                                    norm_clean = os.path.normcase(clean)
                                    match = targets_by_norm.get(norm_clean)
                                    if match and norm_clean in remaining_norms:
                                        src_path, dst_path = match
                                        os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
                                        tmp_dst = f"{dst_path}.{os.getpid()}.{threading.get_ident()}.tmp"
                                        orig_pos = wintypes.LARGE_INTEGER(0)
                                        has_orig_pos = bool(
                                            kernel32.SetFilePointerEx(
                                                target_handle,
                                                wintypes.LARGE_INTEGER(0),
                                                ctypes.byref(orig_pos),
                                                FILE_CURRENT,
                                            )
                                        )
                                        try:
                                            kernel32.SetFilePointerEx(
                                                target_handle,
                                                wintypes.LARGE_INTEGER(0),
                                                None,
                                                FILE_BEGIN,
                                            )

                                            chunk_size = 64 * 1024
                                            read_buf = ctypes.create_string_buffer(chunk_size)
                                            bytes_read = wintypes.DWORD(0)
                                            read_success = True
                                            with open(tmp_dst, "wb") as out_f:
                                                while True:
                                                    r_ok = kernel32.ReadFile(
                                                        target_handle,
                                                        read_buf,
                                                        chunk_size,
                                                        ctypes.byref(bytes_read),
                                                        None,
                                                    )
                                                    if not r_ok:
                                                        read_success = False
                                                        break
                                                    if bytes_read.value == 0:
                                                        break
                                                    out_f.write(read_buf.raw[: bytes_read.value])
                                        finally:
                                            if has_orig_pos:
                                                kernel32.SetFilePointerEx(
                                                    target_handle,
                                                    orig_pos,
                                                    None,
                                                    FILE_BEGIN,
                                                )

                                        if read_success and os.path.exists(tmp_dst) and os.path.getsize(tmp_dst) > 0:
                                            os.replace(tmp_dst, dst_path)
                                            results[src_path] = True
                                            remaining_norms.discard(norm_clean)
                                        elif os.path.exists(tmp_dst):
                                            try:
                                                os.remove(tmp_dst)
                                            except OSError:
                                                pass
                        finally:
                            if target_handle and target_handle.value:
                                kernel32.CloseHandle(target_handle)
            finally:
                kernel32.CloseHandle(h_proc)

        return results
    except Exception:
        return results


def snapshot_file_via_handle_duplication(file_path: str, dst_path: str) -> bool:
    """Safely snapshot a locked file by duplicating its open handle from the locking process.

    This operates completely non-destructively: it bypasses exclusive sharing locks
    without terminating or interrupting the browser process holding the file lock.
    """
    return _snapshot_files_via_handle_duplication([(file_path, dst_path)]).get(file_path, False)


def _win32_shared_copy(src: str, dst: str) -> bool:
    """Attempt a low-level copy using Win32 API with full sharing flags (READ|WRITE|DELETE)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
        tmp_dst = f"{dst}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateFileW.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            ]
            kernel32.CreateFileW.restype = wintypes.HANDLE

            GENERIC_READ = 0x80000000
            FILE_SHARE_READ = 0x00000001
            FILE_SHARE_WRITE = 0x00000002
            FILE_SHARE_DELETE = 0x00000004
            OPEN_EXISTING = 3
            FILE_ATTRIBUTE_NORMAL = 0x00000080

            handle = kernel32.CreateFileW(
                src,
                GENERIC_READ,
                FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                None,
                OPEN_EXISTING,
                FILE_ATTRIBUTE_NORMAL,
                None,
            )
            invalid_val = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1
            raw_val = int(handle) if handle else 0
            if raw_val == 0 or raw_val == invalid_val:
                return False

            try:
                chunk_size = 64 * 1024
                buf = ctypes.create_string_buffer(chunk_size)
                bytes_read = wintypes.DWORD(0)
                read_success = True
                with open(tmp_dst, "wb") as out_f:
                    while True:
                        success = kernel32.ReadFile(handle, buf, chunk_size, ctypes.byref(bytes_read), None)
                        if not success:
                            read_success = False
                            break
                        if bytes_read.value == 0:
                            break
                        out_f.write(buf.raw[: bytes_read.value])
                if read_success and os.path.exists(tmp_dst) and os.path.getsize(tmp_dst) > 0:
                    os.replace(tmp_dst, dst)
                    return True
                return False
            finally:
                kernel32.CloseHandle(handle)
        finally:
            if os.path.exists(tmp_dst):
                try:
                    os.remove(tmp_dst)
                except OSError:
                    pass
    except Exception:
        return False


class AutoClosingCursor:
    """Cursor proxy that closes its underlying sqlite3 connection when cursor.close() is called."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        try:
            self._cursor = conn.cursor()
        except Exception:
            conn.close()
            raise

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def close(self):
        try:
            self._cursor.close()
        finally:
            self._conn.close()

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def __iter__(self):
        return iter(self._cursor)


def robust_open_database_copy(database_path: str, tmpdir: str) -> sqlite3.Cursor:
    """Open a copy of an SQLite database, safely handling Windows file locks non-destructively."""
    import sqlite3

    database_copy_path = os.path.join(tmpdir, "temporary.sqlite")
    copied = False
    last_err: Optional[Exception] = None
    locked_pairs: list[tuple[str, str]] = []

    try:
        shutil.copy(database_path, database_copy_path)
        copied = True
    except (PermissionError, OSError) as err:
        last_err = err
        if os.name == "nt":
            locked_pairs.append((database_path, database_copy_path))

    # Copy accompanying WAL / journal / SHM files if present, batching any locked ones
    for suffix in ("-wal", "-journal", "-shm"):
        sidecar_src = database_path + suffix
        if os.path.isfile(sidecar_src):
            sidecar_dst = database_copy_path + suffix
            try:
                shutil.copy(sidecar_src, sidecar_dst)
            except (PermissionError, OSError):
                if os.name == "nt":
                    locked_pairs.append((sidecar_src, sidecar_dst))

    if locked_pairs and os.name == "nt":
        if len(locked_pairs) == 1:
            src, dst = locked_pairs[0]
            ok = snapshot_file_via_handle_duplication(src, dst)
            if not ok:
                ok = _win32_shared_copy(src, dst)
            if src == database_path:
                copied = ok
        else:
            snap_results = _snapshot_files_via_handle_duplication(locked_pairs)
            for src, dst in locked_pairs:
                ok = snap_results.get(src, False)
                if not ok:
                    ok = _win32_shared_copy(src, dst)
                if src == database_path:
                    copied = ok

    if not copied:
        if last_err is not None:
            raise last_err
        raise PermissionError(f"Could not copy database file: {database_path}")

    conn = sqlite3.connect(database_copy_path)
    return AutoClosingCursor(conn)  # type: ignore[return-value]


_PATCHED = False
_LOCK = threading.Lock()


def patch_yt_dlp_cookie_database_reader() -> None:
    """Monkey-patch yt-dlp's database reader with our robust lock-aware reader and safe v20 handler."""
    global _PATCHED
    with _LOCK:
        if _PATCHED:
            return
        try:
            import yt_dlp.cookies

            yt_dlp.cookies._open_database_copy = robust_open_database_copy
            orig_decrypt = getattr(yt_dlp.cookies.WindowsChromeCookieDecryptor, "decrypt", None)
            if orig_decrypt and not getattr(yt_dlp.cookies.WindowsChromeCookieDecryptor, "_jane_patched", False):

                def safe_decrypt(self, encrypted_value):
                    if encrypted_value and encrypted_value[:3] == b"v20":
                        return None
                    try:
                        return orig_decrypt(self, encrypted_value)
                    except Exception:
                        return None

                yt_dlp.cookies.WindowsChromeCookieDecryptor.decrypt = safe_decrypt
                yt_dlp.cookies.WindowsChromeCookieDecryptor._jane_patched = True
            _PATCHED = True
        except (ImportError, AttributeError):
            pass

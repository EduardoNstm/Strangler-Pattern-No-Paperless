"""Bounded subprocess execution and ownership, including descendant processes."""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import threading
import time


class ProcessTree:
    def __init__(self, command, **kwargs):
        self.job = None
        if os.name == "nt":
            # Assign the suspended process before it can create descendants.
            import ctypes
            from ctypes import wintypes

            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
            self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            self.kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            self.kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                             ctypes.c_void_p, wintypes.DWORD,
                                                             ctypes.c_void_p]
            self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            self.job = self.kernel.CreateJobObjectW(None, None)
            if not self.job:
                raise OSError("process ownership unavailable")
            try:
                self.process = subprocess.Popen(command, creationflags=0x00000004, **kwargs)
                if not self.kernel.AssignProcessToJobObject(self.job, int(self.process._handle)):
                    raise OSError("process ownership unavailable")
                resume = ctypes.WinDLL("ntdll").NtResumeProcess
                resume.argtypes = [wintypes.HANDLE]
                if resume(int(self.process._handle)) != 0:
                    raise OSError("process resume failed")
            except BaseException:
                if hasattr(self, "process"):
                    self.process.kill()
                    self.process.wait()
                self.kernel.CloseHandle(self.job)
                raise
        else:
            self.process = subprocess.Popen(command, start_new_session=True, **kwargs)

    def kill(self):
        if self.job is not None:
            self.kernel.TerminateJobObject(self.job, 1)
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def close(self):
        self.kill()  # Also reap descendants left behind by a successful parent.
        self.process.wait()
        if self.job is not None:
            import ctypes

            try:
                # TerminateJobObject is asynchronous. Wait for descendants to
                # release file handles before deleting their private workspace.
                deadline = time.monotonic() + 2
                accounting = ctypes.create_string_buffer(48)
                while self.kernel.QueryInformationJobObject(self.job, 1, accounting, 48, None):
                    if not int.from_bytes(accounting.raw[40:44], "little"):
                        break
                    if time.monotonic() >= deadline:
                        raise OSError("process termination timed out")
                    time.sleep(0.01)
            finally:
                self.kernel.CloseHandle(self.job)
                self.job = None


class Supervisor:
    def __init__(self):
        self.lock = threading.Lock()
        self.active = set()
        self.stopping = False

    def stop(self):
        with self.lock:
            self.stopping = True
            for tree in self.active:
                tree.kill()

    def run(self, command, *, timeout, cancel=None, check_limits=lambda: None, env=None):
        deadline = time.monotonic() + timeout
        # No pipes or unbounded communicate(): tool diagnostics are discarded;
        # only small probe outputs (language/version/page count) are retained.
        with tempfile.TemporaryFile() as output:
            with self.lock:
                if self.stopping or (cancel is not None and cancel.is_set()):
                    raise InterruptedError
                tree = ProcessTree(command, stdout=output, stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL, env=env)
                self.active.add(tree)
            try:
                while True:
                    if self.stopping or (cancel is not None and cancel.is_set()):
                        raise InterruptedError
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command[0], timeout)
                    check_limits()
                    if os.fstat(output.fileno()).st_size > 65536:
                        raise OverflowError
                    try:
                        tree.process.wait(timeout=min(0.05, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                check_limits()
                output.seek(0)
                stdout = output.read(65537)
                if len(stdout) > 65536:
                    raise OverflowError
                return subprocess.CompletedProcess(command, tree.process.returncode, stdout, b"")
            finally:
                # Serialize close/stop to avoid PID/handle reuse races.
                with self.lock:
                    try:
                        tree.close()
                    finally:
                        self.active.discard(tree)


DEFAULT_SUPERVISOR = Supervisor()

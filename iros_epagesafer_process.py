import ast
import ctypes
import ntpath
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def open_process(pid, *, terminate=False):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL

    access = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    if terminate:
        access |= 0x0001 | 0x00100000  # PROCESS_TERMINATE | SYNCHRONIZE

    handle = kernel.OpenProcess(access, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield kernel, handle
    finally:
        kernel.CloseHandle(handle)


def process_identity(kernel, handle):
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.GetProcessTimes.argtypes = (
        wintypes.HANDLE, *(ctypes.POINTER(wintypes.FILETIME),) * 4,
    )
    kernel.GetProcessTimes.restype = wintypes.BOOL

    path = ctypes.create_unicode_buffer(32768)
    length = wintypes.DWORD(len(path))
    times = [wintypes.FILETIME() for _ in range(4)]

    if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
        raise ctypes.WinError(ctypes.get_last_error())

    created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    return ntpath.normcase(path.value), created


def identify_epagesafer(pid):
    with open_process(pid) as (kernel, handle):
        identity = process_identity(kernel, handle)
    return identity if ntpath.basename(identity[0]) == "epagesafer_iros.exe" else None


def terminate_verified(pid, identity):
    if not identity or ntpath.basename(identity[0]) != "epagesafer_iros.exe":
        raise ValueError("ePageSafer 실행 파일을 확인하지 못했습니다.")

    with open_process(pid, terminate=True) as (kernel, handle):
        if process_identity(kernel, handle) != identity:
            raise ValueError("실행 파일 또는 시작 시각이 변경됐습니다.")

        kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel.TerminateProcess.restype = wintypes.BOOL
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD

        if kernel.WaitForSingleObject(handle, 0) == 0:
            return
        if not kernel.TerminateProcess(handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        if kernel.WaitForSingleObject(handle, 5000) != 0:
            raise ValueError("ePageSafer 프로세스 종료를 확인하지 못했습니다.")


CAPTURE = '''    from iros_epagesafer_process import identify_epagesafer, terminate_verified

    identity = None
    if on_process_recovery is not None:
        try:
            identity = identify_epagesafer(pid)
        except OSError as error:
            print(f"인쇄 프로세스 조회 실패 / PID {pid}: {error}")

'''


FALLBACK = '''    deadline = time.monotonic() + 10
    while (remaining_windows := windows()):
        core.require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
        if time.monotonic() < deadline:
            frame.page.wait_for_timeout(250)
            continue

        core.require(
            on_process_recovery is not None
            and identity is not None
            and all(window.process_id() == pid for window in remaining_windows),
            "잔여 인쇄창 정리 실패. 현재 작업의 ePageSafer 프로세스를 확정하지 못했습니다.",
        )
        core.require(
            not any(entry.get("event") == "epagesafer_exit_requested"
                    for entry in data.get("recovery_log", [])),
            "이 대상의 ePageSafer 종료는 이미 시도했습니다.",
        )

        on_process_recovery()
        event(data, "epagesafer_exit_requested", process_id=pid,
              executable=identity[0], created_filetime=identity[1])
        core.save_json(path, data)
        core.require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
        try:
            terminate_verified(pid, identity)
        except (OSError, ValueError) as error:
            event(data, "epagesafer_exit_failed", message=str(error))
            core.save_json(path, data)
            raise core.StopWork(f"ePageSafer 종료 실패: {error}") from error

        event(data, "epagesafer_exit_verified", process_id=pid)
        core.save_json(path, data)
        print(f"잔여 ePageSafer 종료 확인 / PID {pid}")
        deadline = time.monotonic() + 2

'''


def patch_auto(source):
    old = "def close_known_markany_error(frame, number):"
    if source.count(old) != 1:
        raise ValueError("기존 인쇄 오류창 정리 함수를 확인할 수 없습니다.")

    start = source.index(old)
    end = source.index("\ndef ", start + len(old))
    body = source[start:end]
    marker = "    message, button = error_dialog_controls(error)\n"
    if body.count(marker) != 1 or "    pid = error.process_id()" not in body:
        raise ValueError("현재 인쇄창 연결 확인 코드를 찾지 못했습니다.")

    body = body.replace(
        old,
        "def close_known_markany_error(frame, number, *, on_process_recovery=None):",
        1,
    )
    body = body.replace(marker, marker + "\n" + CAPTURE, 1)
    start_wait = body.rfind(
        "    deadline = time.monotonic() + 10\n    while windows():"
    )
    end_wait = body.index('    event(data, "known_error_closed"', max(start_wait, 0))
    if start_wait < 0 or "잔여 인쇄창 정리 실패" not in body[start_wait:end_wait]:
        raise ValueError("잔여 인쇄창 대기 위치를 확인할 수 없습니다.")

    return source[:start] + body[:start_wait] + FALLBACK + body[end_wait:] + source[end:]


def patch_batch(source):
    tree = ast.parse(source)
    matches = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "close_known_markany_error"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "auto"
        and [ast.unparse(arg) for arg in node.args] == ["frame", "number"]
        and not node.keywords
    ]
    if len(matches) != 1:
        raise ValueError("일괄 인쇄 오류창 정리 호출을 확인할 수 없습니다.")

    text = ast.get_source_segment(source, matches[0])
    if not text or source.count(text) != 1:
        raise ValueError("인쇄 오류창 정리 호출을 한 곳으로 확인할 수 없습니다.")

    source = source.replace(
        text,
        "auto.close_known_markany_error(frame, number, on_process_recovery=self.consume_process_recovery)",
        1,
    )
    marker = "    def consume(self):"
    if source.count(marker) != 1:
        raise ValueError("실행당 자동 복구 한도를 확인할 수 없습니다.")

    return source.replace(
        marker,
        "    def consume_process_recovery(self):\n"
        '        self.check_error_limit("잔여 ePageSafer 인쇄창")\n'
        "        self.consume()\n\n" + marker,
        1,
    )


def install():
    folder = Path(__file__).resolve().parent
    originals = {}
    updates = {}

    for name, patch in (
        ("iros_auto_recovery.py", patch_auto),
        ("iros_print_batch_recovery.py", patch_batch),
    ):
        path = folder / name
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig")
        newline = "\r\n" if "\r\n" in text else "\n"
        encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
        try:
            updated = patch(text.replace("\r\n", "\n")).replace("\n", newline)
            compile(updated, str(path), "exec")
        except (ValueError, SyntaxError) as error:
            raise ValueError(f"{name} / {error}") from error

        originals[path] = raw
        updates[path] = updated.encode(encoding)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup = folder / "print_navigation_backups" / stamp
    backup.mkdir(parents=True)
    for path, raw in originals.items():
        (backup / path.name).write_bytes(raw)

    with TemporaryDirectory(dir=folder) as scratch:
        staging = Path(scratch)
        for path, raw in updates.items():
            (staging / path.name).write_bytes(raw)

        if any(path.read_bytes() != raw for path, raw in originals.items()):
            raise ValueError("설치 중 원본 파일이 변경됐습니다.")

        written = []
        try:
            for path in updates:
                (staging / path.name).replace(path)
                written.append(path)
        except OSError:
            for path in reversed(written):
                restore = staging / path.name
                restore.write_bytes(originals[path])
                restore.replace(path)
            raise

    print(f"ePageSafer 종료 복구 적용 완료. 원본 백업 {backup}")


if __name__ == "__main__":
    try:
        install()
    except (OSError, ValueError) as error:
        raise SystemExit(f"설치 중단. {error}") from error
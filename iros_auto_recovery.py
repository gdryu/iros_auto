"""동일 MarkAny 오류 복구: 상태 불변 시 재출력, 처리 시 실물 확인."""
import ctypes
from ctypes import wintypes
import time
import iros_print_one as core

READY = "자동 재출력 준비"
SITE_DONE = "사이트 발급 처리 확인·종이 출력 미확인"
DONE = "종이 출력 확인·사이트 발급 처리 확인"
MAX_REPRINTS = 3
ERROR_TITLE = "미래등기 인터넷열람발급"
EPAGE_TITLE = "ePageSafer_iros"
EPAGE_TEXT = (
    "[SEND Error : 6]일시적인 네트워크 장애로 서버에 접속할 수 없습니다. "
    "잠시 후 다시 시도해 주세요! : Error [2]"
)
ERROR_TITLES = {ERROR_TITLE, EPAGE_TITLE}
ERROR_TEXT = (
    "죄송합니다. 현재 시스템 접속 상태가 원활하지 않습니다. "
    "잠시 후 다시 사용하여 주시기 바랍니다. 지속적인 문제가 "
    "발생하는 경우 사용자지원센터(1544-0770)로 문의하시기 바랍니다. [1]"
)


class KnownMarkAnyError(core.StopWork):
    pass


def _read_windows_once():
    from pywinauto import Desktop

    found = {w.handle: w for w in core.native_windows()}
    for window in Desktop(backend="win32").windows(
        visible_only=True, enabled_only=False
    ):
        if (
            window.class_name() == "#32770"
            and window.window_text().strip() in ERROR_TITLES
        ):
            found[window.handle] = window
    return list(found.values())


def windows():
    return core.retry_native_window_scan(_read_windows_once)


def _read_known_error_once():
    candidates = [
        w for w in windows()
        if w.class_name() == "#32770" and w.window_text().strip() in ERROR_TITLES
    ]
    if not candidates:
        return None

    core.require(len(candidates) == 1, "오류창이 여러 개입니다.")
    window = candidates[0]
    matched_error_text(window)
    return window


def known_error():
    return core.retry_native_window_scan(_read_known_error_once)


def error_dialog_controls(window):
    title = window.window_text().strip()
    core.require(
        title in ERROR_TITLES and window.class_name() == "#32770",
        "인쇄 오류창 종류를 확인할 수 없습니다.",
    )

    controls = [control for control in window.descendants() if control.is_visible()]
    buttons = [control for control in controls if control.class_name() == "Button"]
    core.require(
        len(buttons) == 1
        and buttons[0].window_text().strip() == "확인"
        and buttons[0].is_enabled(),
        "인쇄 오류창에 활성 확인 버튼 하나가 필요합니다.",
    )

    static = [control for control in controls if control.class_name() == "Static"]
    parts = list(dict.fromkeys(
        text for control in static if (text := control.window_text().strip())
    ))
    message = "\n".join(parts)
    compact = "".join(message.split()).casefold()
    action_words = (
        "결제", "승인", "등록", "동의", "하시겠", "할까요",
        "하려면확인", "하려면[확인]", "확인을누르면",
    )
    core.require(
        bool(compact)
        and "?" not in compact
        and "？" not in compact
        and not any(word in compact for word in action_words),
        "자동 처리할 수 없는 인쇄 안내창입니다. " + message,
    )
    return message, buttons[0]


def matched_error_text(window):
    message, _ = error_dialog_controls(window)
    return message


def raise_if_known_error():
    window = known_error()
    if window is not None:
        raise KnownMarkAnyError(matched_error_text(window))


def history(number, record=None):
    path = core.HISTORY / f"{number}.json"
    data = core.read_json(path)
    core.require(
        data.get("number") == number
        and data.get("fingerprint") == core.FINGERPRINT,
        "복구 기록 연결 불일치",
    )
    if record is not None:
        core.require(
            data.get("excel_row") == record["row"],
            "복구 엑셀 행 불일치",
        )
    return path, data


def event(data, name, **details):
    data.setdefault("recovery_log", []).append(
        dict(time=core.now(), event=name, **details)
    )
    data["updated_at"] = core.now()


def click_confirm(error, button):
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    core.require(
        bool(user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))),
        "화면 배율 좌표 설정 실패",
    )

    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowRect.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.RECT)
    ]
    user.GetWindowRect.restype = wintypes.BOOL
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.WindowFromPoint.restype = wintypes.HWND
    user.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user.SetCursorPos.restype = wintypes.BOOL
    user.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user.GetCursorPos.restype = wintypes.BOOL
    user.mouse_event.argtypes = [
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, ctypes.c_size_t,
    ]
    user.mouse_event.restype = None

    error.set_focus()
    core.require(
        user.GetForegroundWindow() == error.handle,
        "오류창 포커스 확인 실패",
    )

    rect = wintypes.RECT()
    core.require(
        bool(user.GetWindowRect(button.handle, ctypes.byref(rect))),
        "버튼 좌표 읽기 실패",
    )
    core.require(
        rect.right > rect.left and rect.bottom > rect.top,
        "버튼 영역 오류",
    )
    point = wintypes.POINT(
        (rect.left + rect.right) // 2,
        (rect.top + rect.bottom) // 2,
    )

    core.require(
        user.WindowFromPoint(point) == button.handle,
        "클릭 좌표가 확인 버튼과 다릅니다.",
    )
    core.require(
        bool(user.SetCursorPos(point.x, point.y)),
        "마우스 이동 실패",
    )

    actual = wintypes.POINT()
    core.require(
        bool(user.GetCursorPos(ctypes.byref(actual)))
        and (actual.x, actual.y) == (point.x, point.y)
        and user.WindowFromPoint(point) == button.handle
        and user.GetForegroundWindow() == error.handle,
        "마우스 위치 또는 앞쪽 창 변경. 클릭하지 않습니다.",
    )
    core.require(
        not core.STORE.stop_requested(),
        "중단 요청이 있습니다.",
    )

    try:
        user.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.05)
    finally:
        user.mouse_event(0x0004, 0, 0, 0, 0)

    return [point.x, point.y]


def close_known_markany_error(frame, number, *, on_process_recovery=None):
    error = known_error()
    if error is None:
        return False

    path, data = history(number)
    allowed = {
        "발급 시도 전 기록",
        "마우스 출력 시도 전 기록",
        "마우스 출력 요청 후 결과 확인 필요",
        "재조회 확인 전 기록",
        "목록 조회 전 기록",
    }
    core.require(
        data.get("status") in allowed,
        "현재 기록 단계에서 오류창을 자동 정리할 수 없습니다.",
    )

    attempts = data.get("mouse_click_attempts", [])
    pid = error.process_id()
    clients = [
        w for w in windows()
        if w.window_text().strip() == "MarkAny Client" and w.process_id() == pid
    ]
    phase = data.get("recovery_phase")
    baseline = data.get("pre_issue_window_handles")
    is_new_epage = (
        error.window_text().strip() == EPAGE_TITLE
        and isinstance(baseline, list)
        and error.handle not in baseline
        and phase is not None
    )

    if attempts:
        core.require(
            len(attempts) == 1
            and (attempts[0].get("process_id") == pid or is_new_epage),
            "오류창 프로세스와 현재 출력 기록을 연결할 수 없습니다.",
        )
    else:
        core.require(
            data.get("status") == "발급 시도 전 기록"
            and phase in {"발급 버튼 요청 직전", "인쇄창 대기"}
            and (bool(clients) or is_new_epage),
            "출력 요청 전 오류의 연결을 확인하지 못했습니다.",
        )

    client_windows = {(window.handle, window.process_id()) for window in clients}
    if len(attempts) == 1:
        attempt = attempts[0]
        client_windows.update(
            (window.handle, window.process_id())
            for window in windows()
            if window.window_text().strip() == core.TITLE
            and window.handle == attempt.get("window_handle")
            and window.process_id() == attempt.get("process_id")
        )
    message, button = error_dialog_controls(error)

    from iros_epagesafer_process import identify_epagesafer, terminate_verified

    identity = None
    if on_process_recovery is not None:
        try:
            identity = identify_epagesafer(pid)
        except OSError as error:
            print(f"인쇄 프로세스 조회 실패 / PID {pid}: {error}")


    count = data.get(
        "markany_cleanup_attempts",
        1 if data.get("markany_cleanup_attempted") else 0,
    )
    core.require(
        isinstance(count, int) and 0 <= count < 2,
        "현재 인쇄 시도의 창 정리 횟수 초과",
    )

    from iros_print_support import diagnose

    diagnose(frame, number, KnownMarkAnyError(message))
    data["known_markany_errors"] = (
        data.get("known_markany_errors", 0) + 1
    )
    data["markany_cleanup_attempts"] = count + 1
    event(
        data, "known_error_detected",
        process_id=error.process_id(),
        dialog_title=error.window_text().strip(),
        message=message,
    )
    core.save_json(path, data)

    current_message, current_button = error_dialog_controls(error)
    core.require(
        current_message == message and current_button.handle == button.handle
        and error.process_id() == pid,
        "확인 직전에 오류창 내용이 바뀌었습니다.",
    )
    point = click_confirm(error, current_button)

    deadline = time.monotonic() + 10
    while any(w.handle == error.handle for w in windows()):
        core.require(
            time.monotonic() < deadline,
            "오류 확인창이 닫히지 않았습니다.",
        )
        core.require(
            not core.STORE.stop_requested(),
            "중단 요청이 있습니다.",
        )
        frame.page.wait_for_timeout(250)

    # 확인 버튼만으로 본창도 닫히는 경우를 먼저 기다립니다.
    deadline = time.monotonic() + 3
    while (
        time.monotonic() < deadline
        and any((w.handle, w.process_id()) in client_windows for w in windows())
    ):
        core.require(
            not core.STORE.stop_requested(),
            "중단 요청이 있습니다.",
        )
        frame.page.wait_for_timeout(250)

    remaining = [
        w for w in windows()
        if (w.handle, w.process_id()) in client_windows
    ]
    for client in remaining:
        core.require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
        client.close()

    deadline = time.monotonic() + 10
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

    event(data, "known_error_closed", click_point=point)
    core.save_json(path, data)
    confirm_requery_after_cleanup(frame, number)
    print("동일 오류창 정리 완료. 사이트 건수와 대상을 대조합니다.")
    return True


def confirm_requery_after_cleanup(frame, number):
    import iros_print_run as program

    deadline = time.monotonic() + 2
    while True:
        core.require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
        messages = [
            notice for notice in frame.locator('[id$="_wframe_txt_content"]').all()
            if notice.is_visible()
        ]
        if messages:
            if (
                len(messages) == 1
                and core.compact(messages[0].inner_text()) == core.compact(program.REQUERY)
                and not windows()
            ):
                acknowledge_requery(frame, number)
                print("열람·발급처리 목록 재조회 안내 확인 완료.")
            return
        if time.monotonic() >= deadline:
            return
        frame.page.wait_for_timeout(250)


def assess(before, number, items, total):
    old = before["total"]

    if total == old - 1 and number not in items:
        core.require(
            all(
                items.get(n) == item
                for n, item in before["items"].items()
                if n != number
            ),
            "다른 대상의 내용도 변경됐습니다. 기록 보존.",
        )
        return "processed"

    if (
        total == old
        and items.get(number) == before["items"][number]
    ):
        return "unchanged"

    raise core.StopWork(
        f"사이트 상태 불일치: 전체 {old}→{total}, "
        f"대상 존재 {number in items}. 기록 보존."
    )


def retry_prepared(number, record=None):
    path = core.HISTORY / f"{number}.json"
    if not path.exists():
        return False

    _, data = history(number, record)
    return (
        data.get("status") == READY
        and 1 <= data.get("automatic_reprints", 0) <= MAX_REPRINTS
        and isinstance(data.get("retry_before"), dict)
    )


def prepare_retry(number, snapshot):
    path, data = history(number)
    core.require(
        data.get("known_markany_errors", 0) > 0 or data.get("batch_validated_retry") is True,
        "확인된 인쇄 오류 기록이 없습니다.",
    )
    core.require(
        snapshot["total"] == data["before"]["total"]
        and snapshot["items"].get(number)
        == data["before"]["items"].get(number),
        "재출력 전 사이트 상태가 다릅니다.",
    )
    core.require(
        data.get("automatic_reprints", 0) < MAX_REPRINTS,
        f"{number}: 자동 재출력 {MAX_REPRINTS}회 후에도 해결되지 않았습니다. "
        "결과를 확인해주세요.",
    )

    from iros_print_support import backup

    backup(path)
    data["automatic_reprints"] = (
        data.get("automatic_reprints", 0) + 1
    )
    data["retry_before"] = snapshot
    data["status"] = READY
    event(
        data, "automatic_reprint_prepared",
        reason="전체 건수·대상·잔여 수량 동일",
        reprint_number=data["automatic_reprints"],
    )
    core.save_json(path, data)
    print(f"{number}: 사이트 상태 불변. 자동 재출력 {data['automatic_reprints']}/{MAX_REPRINTS}회.")


def validate_target(number, item, record, retry):
    core.require(
        item["kind"] == "발급"
        and core.compact(item["remaining"]) == "1/1통",
        "재출력 대상의 발급 수량이 다릅니다.",
    )
    core.require(
        core.paid_record(number, item) == record,
        "주소·결제·엑셀 기록 불일치",
    )

    if retry:
        core.require(
            retry_prepared(number, record),
            "허용된 자동 재출력 기록이 없습니다.",
        )
    else:
        from iros_results_audit import may_start

        core.require(
            may_start(number, record, item),
            "기존 인쇄 기록이 있습니다.",
        )


def reserve(number, record, before, retry):
    if not retry:
        return core.reserve(number, record, before)

    path, data = history(number, record)
    core.require(
        retry_prepared(number, record)
        and data["retry_before"] == before,
        "재출력 승인 당시 목록과 다릅니다.",
    )

    data.setdefault("prior_attempts", []).append({
        key: data.get(key)
        for key in (
            "status", "before", "mouse_click_attempts",
            "recovery_phase", "markany_cleanup_attempts",
        )
    })
    data.pop("mouse_click_attempts", None)
    data.pop("markany_cleanup_attempted", None)
    data.pop("markany_cleanup_attempts", None)
    data.pop("retry_before", None)
    data.pop("batch_site_remaining", None)
    data.pop("batch_missing_after_error", None)
    data.pop("batch_validated_retry", None)
    data.update(status="발급 시도 전 기록", before=before)
    event(data, "automatic_reprint_started")
    core.save_json(path, data)
    return path, data


def confirm_paper(path, data):
    number = data["number"]
    core.require(
        core.read_json(path) == data,
        "실물 확인 중 기록 변경",
    )
    answer = core.ask_key(
        f"오류 복구 대상: 엑셀 {data['excel_row']}행 / {number}\n"
        "이 고유번호의 종이가 정상 출력됐나요?",
        "확인",
    )
    event(data, "paper_answer", confirmed=answer == "확인")

    if answer == "확인":
        data.update(
            status=DONE,
            paper_confirmed_at=core.now(),
        )
        core.save_json(path, data)
        return data

    core.save_json(path, data)
    raise core.StopWork(
        f"{number}: 사이트 처리는 됐지만 실물 미확인/미출력입니다. "
        "결과 확인이 필요합니다."
    )


def print_target(
    operation, frame, number, item, expected,
    record, events, recovery=None,
):
    from iros_print_support import diagnose, pause
    import iros_print_run as program

    retry = retry_prepared(number, record)

    try:
        while True:
            try:
                result = operation(
                    frame, number, item, expected,
                    record, events, retry=retry,
                )
            except KeyboardInterrupt:
                raise
            except Exception as error:
                if recovery is None or (
                    not isinstance(error, KnownMarkAnyError)
                    and known_error() is None
                ):
                    raise

                close_known_markany_error(frame, number)
                _, data = history(number, record)
                core.require(
                    data.get("known_markany_errors", 0) > 0,
                    "오류 복구 증거 부족",
                )

                outcome, snapshot = recovery(expected)
                path, data = history(number, record)
                event(
                    data, "site_reconciled",
                    outcome=outcome,
                    before_total=expected["total"],
                    after_total=snapshot["total"],
                )
                core.save_json(path, data)

                if outcome == "processed":
                    data.update(
                        status=SITE_DONE,
                        after=snapshot,
                        site_processing_verified=True,
                    )
                    core.save_json(path, data)
                    result = (snapshot, path, data)
                else:
                    prepare_retry(number, snapshot)
                    expected = snapshot
                    retry = True
                    continue

            after, path, data = result
            if data.get("known_markany_errors", 0) > 0:
                data = confirm_paper(path, data)

            pause(frame, events, program.check_running)
            return after, path, data

    except (Exception, KeyboardInterrupt) as error:
        diagnose(frame, number, error)
        raise


def acknowledge_requery(frame, number):
    import iros_print_run as program

    message = core.web_guard(frame, allowed=program.REQUERY)
    if message is None:
        return

    identifier = message.get_attribute("id")
    core.require(
        identifier and identifier.endswith("_txt_content"),
        "재조회 안내 ID 확인 실패",
    )
    button = frame.locator(
        f'a[id="{identifier.removesuffix("_txt_content")}_btn_confirm1"]'
    )
    core.require(
        button.count() == 1
        and button.is_visible()
        and button.is_enabled()
        and button.inner_text().strip() == "확인",
        "재조회 안내 확인 버튼 불일치",
    )

    path, data = history(number)
    event(data, "requery_confirm_before_refresh")
    core.save_json(path, data)
    button.click(timeout=10000)
    message.wait_for(state="hidden", timeout=30000)


def install_updates():
    from pathlib import Path
    from datetime import datetime
    import hashlib
    import os

    base = Path(__file__).resolve().parent
    core.require(
        Path(__file__).name == "iros_auto_recovery.py",
        "파일명을 iros_auto_recovery.py로 저장해주세요.",
    )

    # 업로드한 원본과 수정 결과를 각각 검사한 뒤 적용합니다.
    patches = {
        'iros_print_range.py': (
            '82894e342060458b1ca0baa588a468a64408c8e3d55c623bd9bae69c9186a837',
            '9b9dd3a195cbbfd3012a936e1966d2b24c5ff36b49d8b508e2c36789bafb9a7e',
            [
                (11, 11, ['import iros_auto_recovery as auto\n']),
                (268, 268, ['            if auto.retry_prepared(number, record):\n', '                targets.append(record)\n', '                continue\n']),
                (453, 454, ['                    core.require(not (core.HISTORY / f"{number}.json").exists()\n', '                                 or auto.retry_prepared(number, record),\n']),
                (520, 520, ['\n']),
                (528, 529, []),
                (530, 530, ['                            core.require(observed["total"] == old_total,\n', '                                         f"사이트 건수 불일치: {old_total}→{observed[\'total\']}")\n']),
                (531, 532, ['                        raise core.StopWork("출력 후 전체 1건 감소를 확인하지 못했습니다. 기록을 보존합니다.")\n', '\n', '                    def recover(expected):\n', '                        nonlocal page_number\n', '                        auto.acknowledge_requery(frame, number)\n', '                        original_refresh(frame, events, number)\n', '                        # 오류창 정리 후 재조회가 안정될 시간을 줍니다.\n', '                        support.pause(frame, events, program.check_running)\n', '                        _, observed = pages.read()\n', '                        current_total = observed["total"]\n', '                        items = pages.scan(current_total)\n', '                        outcome = auto.assess(expected, number, items, current_total)\n', '                        find_backwards.numbers = None\n', '                        if outcome == "unchanged":\n', '                            page_number = list(items).index(number) // 10 + 1\n', '                        destination = min(page_number, max(1, math.ceil(current_total / 10)))\n', '                        snapshot = pages.go(destination, current_total)\n', '                        return outcome, snapshot\n', '\n']),
                (535, 536, ['                            frame, number, before["items"][number], before, record, events,\n', '                            recovery=recover,\n']),
                (609, 611, ['                paper_pending = [(path, data) for path, data in completed\n', '                                 if data.get("status") != program.DONE]\n', '                if paper_pending and core.ask_key("이번에 처리한 종이가 모두 정상 출력됐나요?", "확인") == "확인":\n', '                    for history_path, history in paper_pending:\n']),
                (615, 616, ['                elif paper_pending:\n']),
            ],
        ),
        'iros_print_run.py': (
            '1aefaef7545898ba87c0c12e08c7ad95ec1b9406f8bea6b1035b6e6d2f5dc676',
            '101ddfd3665572d05c24a1b09d5cb1b8425d144439fc0269993e7ba29aef6fc7',
            [
                (7, 7, ['import iros_auto_recovery as auto\n']),
                (97, 98, ['            auto.raise_if_known_error()\n']),
                (142, 153, ['def print_target(frame, number, item, expected, record, events, recovery=None):\n', '    return auto.print_target(_print_target, frame, number, item, expected, record, events, recovery)\n', '\n', '\n', 'def _print_target(frame, number, item, expected, record, events, retry=False):\n']),
                (160, 164, ['    auto.validate_target(number, item, record, retry)\n']),
                (206, 211, ['    path, journal = auto.reserve(number, record, before, retry)\n']),
                (293, 293, ['        auto.raise_if_known_error()\n']),
                (357, 357, ['            journal = core.read_json(path)\n']),
                (359, 359, ['                site_processing_verified=True,\n']),
            ],
        ),
        'iros_print_support.py': (
            'daec9350163e2150deb27103e8c7e69012b542d804635253e2294b75326c1f52',
            '35b497a71c18c719b738c8768d14ea05eb7a7e22508ca48eb561cae6f64ddcc6',
            [
                (8, 8, ['import iros_auto_recovery as auto\n']),
                (112, 112, ['            if data.get("known_markany_errors", 0) > 0 and status != SITE_DONE:\n', '                core.require(auto.assess(data["before"], number, items, initial["total"]) == "processed",\n', '                             "기존 오류 기록의 사이트 처리 대조 실패")\n', '                backup(path)\n', '                _, after = pages.read()\n', '                data.update(status=SITE_DONE, after=after, updated_at=core.now())\n', '                core.save_json(path, data)\n', '                status = SITE_DONE\n']),
                (130, 130, ['\n', '        if data.get("known_markany_errors", 0) > 0:\n', '            core.require(auto.assess(data["before"], number, items, initial["total"]) == "unchanged",\n', '                         "기존 오류 기록과 현재 목록이 다릅니다.")\n', '            if not auto.retry_prepared(number, record):\n', '                target_page = list(items).index(number) // 10 + 1\n', '                snapshot = pages.go(target_page, initial["total"])\n', '                auto.prepare_retry(number, snapshot)\n', '            continue\n']),
            ],
        ),
        'iros_markany_fix.py': (
            '271c7220819615cbb85e0d4b3fd7a997960a273eb29a48b2179fe8361f5fece3',
            'e486b4072bd5d936810df07b2ebd953620b6b84dd66abd5c437acbbbaf935630',
            [
                (5, 5, ['import iros_auto_recovery as auto\n']),
                (9, 176, ['    return auto.close_known_markany_error(frame, number)\n']),
                (179, 268, ['    raise core.StopWork("57행 전용 복구는 사용하지 않습니다. 기존 실물 확인 기록을 보존하고 메인 메뉴의 발급순 인쇄를 이용하세요.")\n']),
            ],
        ),
    }

    with core.STORE.locked():
        updates = {}
        originals = {}

        for name, (old_hash, new_hash, edits) in patches.items():
            path = base / name
            source = path.read_text(encoding="utf-8-sig")

            core.require(
                hashlib.sha256(source.encode()).hexdigest() == old_hash,
                f"{name}: 업로드한 버전과 다릅니다. "
                "파일을 변경하지 않았습니다.",
            )
            originals[path] = path.read_bytes()
            lines = source.splitlines(keepends=True)

            for first, last, replacement in reversed(edits):
                lines[first:last] = replacement

            updated = "".join(lines)
            core.require(
                hashlib.sha256(updated.encode()).hexdigest() == new_hash,
                f"{name}: 수정 결과 검증 실패. 변경하지 않았습니다.",
            )
            compile(updated, name, "exec")
            updates[path] = updated

        folder = (
            base / "print_update_backups"
            / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        )
        folder.mkdir(parents=True, exist_ok=False)

        for path, data in originals.items():
            (folder / path.name).write_bytes(data)

        core.require(
            all(
                path.read_bytes() == data
                for path, data in originals.items()
            ),
            "검증 중 원본 파일이 변경됐습니다. 중단합니다.",
        )

        try:
            for path, source in updates.items():
                temp = path.with_name(path.name + ".update_tmp")
                temp.write_text(source, encoding="utf-8")
                os.replace(temp, path)
        except BaseException:
            for path, data in originals.items():
                path.write_bytes(data)
            raise

        print("자동 복구 설치 완료. 원본 백업:", folder)
        print("인쇄·등록·결제 요청과 기존 인쇄 기록 변경은 하지 않았습니다.")


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--install"]:
        install_updates()
    else:
        print("설치: python -X utf8 iros_auto_recovery.py --install")
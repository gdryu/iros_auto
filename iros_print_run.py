"""기존 집합건물 명단의 현재 페이지에서 최대 3건 인쇄 검증."""
import ctypes
import time
import traceback

import iros_print_one as core
import iros_print_support as support
import iros_auto_recovery as auto
import iros_markany_fix as markany
from playwright.sync_api import sync_playwright

REQUERY = "열람·발급처리 목록을 재조회 합니다."
SITE_DONE = "사이트 발급 처리 확인·종이 출력 미확인"
DONE = "종이 출력 확인·사이트 발급 처리 확인"

LOADING = {
    "목록이 비어 있습니다. 로딩 상태를 확인하세요.",
    "전체 건수를 정확히 읽지 못했습니다.",
}


def check_running(frame, events):
    core.require(
        not core.STORE.stop_requested(),
        "중단 요청이 있습니다.",
    )
    core.require(
        all(event == "새 창" for event in events),
        "브라우저 알림이 발생했습니다. 화면을 확인하세요.",
    )

    pages = [
        page
        for page in frame.page.context.pages
        if not page.is_closed()
    ]

    core.require(
        len(pages) == 1 and pages[0] is frame.page,
        "추가 웹페이지가 열려 있습니다.",
    )


def stable_snapshot(frame, events, progress=None):
    deadline = time.monotonic() + 30
    last = None

    while time.monotonic() < deadline:
        if progress is not None:
            progress()
        check_running(frame, events)

        try:
            current = core.snapshot(frame)

        except core.StopWork as error:
            if str(error) not in LOADING:
                raise

            last = None

        else:
            if current == last:
                return current

            last = current

        frame.page.wait_for_timeout(500)

    raise core.StopWork(
        "30초 안에 안정된 목록을 읽지 못했습니다. "
        "재출력하지 않습니다."
    )


def check_new_target(number, item):
    core.require(
        item["kind"] == "발급"
        and core.compact(item["remaining"]) == "1/1통",
        f"{number}: 발급 1통 상태가 아닙니다.",
    )
    core.require(
        not (core.HISTORY / f"{number}.json").exists(),
        f"{number}: 기존 인쇄 시도 기록이 있습니다. "
        "자동으로 다시 출력하지 않습니다.",
    )

    return core.paid_record(number, item)


def refresh_issue_list(frame, events, number=None):
    print("인쇄 프로그램이 닫히면 목록을 조회합니다.")

    deadline = time.monotonic() + 90
    closed = 0

    while time.monotonic() < deadline:
        check_running(frame, events)

        if number is not None:
            auto.raise_if_known_error()

        if core.native_windows():
            closed = 0

        else:
            closed += 1

            if closed >= 2:
                core.web_guard(frame)

                buttons = [
                    button
                    for button in frame.get_by_text(
                        "조회", exact=True
                    ).all()
                    if button.is_visible()
                ]

                core.require(
                    len(buttons) == 1
                    and buttons[0].is_enabled(),
                    "조회 버튼을 한 개로 확인하지 못했습니다. "
                    "재출력하지 않습니다.",
                )

                check_running(frame, events)

                if core.native_windows():
                    closed = 0

                else:
                    buttons[0].click(timeout=10000)
                    print("목록 조회 실행 완료.")
                    return

        frame.page.wait_for_timeout(500)

    raise core.StopWork(
        "90초 안에 인쇄 프로그램 종료를 확인하지 못했습니다. "
        "재출력하지 않습니다."
    )



def print_target(frame, number, item, expected, record, events, recovery=None):
    return auto.print_target(_print_target, frame, number, item, expected, record, events, recovery)


def _print_target(frame, number, item, expected, record, events, retry=False):
    before = stable_snapshot(frame, events)

    core.require(
        before == expected
        and before["items"].get(number) == item,
        "승인한 목록 또는 대상 내용이 바뀌었습니다.",
    )
    auto.validate_target(number, item, record, retry)
    core.require(
        not core.native_windows(),
        "기존 인쇄 프로그램이 열려 있습니다.",
    )

    rows = [
        cell.locator("xpath=ancestor::tr[1]")
        for cell in frame.locator(core.CELLS).all()
        if cell.is_visible()
        and number in cell.inner_text()
    ]

    core.require(
        len(rows) == 1,
        "대상 행을 하나로 찾지 못했습니다.",
    )

    column = rows[0].locator(
        'td[data-col_id="view_issue"]'
    )

    core.require(
        column.count() == 1,
        "대상 발급 열 확인 실패",
    )

    issue = column.locator(
        '[id="btn_issue"][title="발급 버튼"]'
    )

    core.require(
        issue.count() == 1
        and issue.is_visible()
        and issue.is_enabled()
        and core.compact(issue.inner_text()) == "발급"
        and issue.evaluate(
            "el => el.tagName.toUpperCase()"
        ) == "W2:ANCHOR",
        "발급 요소 구조가 다릅니다.",
    )

    # 발급 버튼을 누르기 전에 기록합니다.
    path, journal = auto.reserve(number, record, before, retry)
    support.remember_print_page(frame, path, journal)

    journal["pre_issue_window_handles"] = [window.handle for window in auto.windows()]
    auto.raise_if_known_error()
    support.phase(path, journal, "발급 버튼 요청 직전")
    issue.click(timeout=10000)
    support.phase(path, journal, "인쇄창 대기")

    window, printer = core.wait_printer(frame, events)
    check_running(frame, events)
    core.web_guard(frame)

    windows = core.native_windows()

    core.require(
        len([
            w
            for w in windows
            if w.window_text().strip() == core.TITLE
        ]) == 1
        and any(
            w.handle == window.handle
            for w in windows
        )
        and all(
            w.process_id() == window.process_id()
            for w in windows
        ),
        "인쇄 프로그램 구성이 바뀌었습니다.",
    )

    window.set_focus()

    foreground = ctypes.windll.user32.GetForegroundWindow
    foreground.restype = ctypes.c_void_p

    core.require(
        foreground() == window.handle,
        "인쇄창을 맨 앞으로 가져오지 못했습니다.",
    )

    core.printer_check(window, printer)
    check_running(frame, events)

    journal["mouse_click_attempts"] = [{
        "started_at": core.now(),
        "window_handle": window.handle,
        "process_id": window.process_id(),
    }]
    journal.update(
        status="마우스 출력 시도 전 기록",
        updated_at=core.now(),
    )
    core.save_json(path, journal)

    support.phase(path, journal, "출력 버튼 요청 직전")
    output, _ = core.printer_check(window, printer)
    core.require(
        foreground() == window.handle
        and not core.STORE.stop_requested(),
        "출력 직전 창 또는 중단 상태가 바뀌었습니다.",
    )

    # 출력 요청은 한 번만 합니다.
    output.click_input()
    support.phase(path, journal, "출력 버튼 요청 반환")

    journal.update(
        status="마우스 출력 요청 후 결과 확인 필요",
        updated_at=core.now(),
    )
    core.save_json(path, journal)

    deadline = time.monotonic() + 90
    message = None

    while time.monotonic() < deadline:
        core.require(
            not core.STORE.stop_requested()
            and all(
                event == "새 창"
                for event in events
            ),
            "중단 요청 또는 브라우저 알림이 있습니다.",
        )

        auto.raise_if_known_error()
        message = core.web_guard(
            frame,
            allowed=REQUERY,
        )

        if message is not None:
            check_running(frame, events)
            break

        frame.page.wait_for_timeout(250)

    core.require(
        message is not None,
        "인쇄 프로그램 종료·재조회 안내를 확인하지 못했습니다.",
    )

    identifier = message.get_attribute("id")

    core.require(
        identifier
        and identifier.endswith("_txt_content"),
        "재조회 안내 ID 확인 실패",
    )

    confirm = frame.locator(
        f'a[id="{identifier.removesuffix("_txt_content")}'
        '_btn_confirm1"]'
    )

    core.require(
        confirm.count() == 1
        and confirm.is_visible()
        and confirm.is_enabled()
        and confirm.inner_text().strip() == "확인",
        "재조회 확인 버튼 확인 실패",
    )

    journal.update(
        status="재조회 확인 전 기록",
        updated_at=core.now(),
    )
    core.save_json(path, journal)

    support.phase(path, journal, "재조회 안내 확인")
    confirm.click(timeout=10000)
    message.wait_for(
        state="hidden",
        timeout=30000,
    )

    journal.update(status="목록 조회 전 기록", updated_at=core.now())
    core.save_json(path, journal)
    refresh_issue_list(frame, events, number)

    deadline = time.monotonic() + 45

    while time.monotonic() < deadline:
        observed = stable_snapshot(frame, events)

        if core.verification_ok(
            before,
            observed,
            number,
        ):
            journal = core.read_json(path)
            journal.update(
                status=SITE_DONE,
                site_processing_verified=True,
                after=observed,
                updated_at=core.now(),
            )
            core.save_json(path, journal)

            print(
                f"사이트 처리 확인: {number} / "
                f"{before['total']}건 → {observed['total']}건"
            )

            return observed, path, journal

        frame.page.wait_for_timeout(500)

    raise core.StopWork(
        "대상 소멸·전체 1건 감소를 확인하지 못했습니다. "
        "재출력하지 않습니다."
    )


def main():
    core.require(
        bool(ctypes.windll.shell32.IsUserAnAdmin()),
        "관리자 권한 PowerShell에서 실행하세요.",
    )

    print(
        "별도 인쇄 검증. 기존 집합건물 명단의 "
        "현재 페이지에서 최대 3건만 처리합니다."
    )
    print(
        "종이 또는 프린터 대기 작업이 있는 건은 "
        "선택하지 마세요."
    )

    with core.STORE.locked():
        core.require(
            not core.native_windows(),
            "기존 인쇄창과 MarkAny 창을 먼저 닫아주세요.",
        )

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(
                "http://127.0.0.1:9222",
                timeout=10000,
            )

            frame = core.find_frame(browser)
            events = []

            def on_dialog(dialog):
                events.append("브라우저 알림")

            def on_popup(popup):
                events.append("새 창")

            frame.page.on("dialog", on_dialog)
            frame.page.on("popup", on_popup)

            try:
                before = stable_snapshot(frame, events)
                numbers = list(before["items"])

                for index, number in enumerate(numbers, 1):
                    print(
                        f"{index}. {number} / "
                        f"{before['items'][number]['address']}"
                    )

                start = int(
                    input(
                        "\n현재 페이지의 시작 번호 [기본 1]: "
                    ).strip() or "1"
                )
                count = int(
                    input(
                        "시험 건수 1~3 [기본 1]: "
                    ).strip() or "1"
                )

                core.require(
                    1 <= start <= len(numbers)
                    and 1 <= count <= 3
                    and start - 1 + count <= len(numbers),
                    "시작 번호·건수를 확인하세요.",
                )

                selected = numbers[
                    start - 1:start - 1 + count
                ]
                records = {}

                print("\n이번 실제 출력 대상:")

                for number in selected:
                    item = before["items"][number]
                    records[number] = check_new_target(
                        number,
                        item,
                    )

                    print(
                        f"엑셀 {records[number]['row']}행 | "
                        f"{number} | {item['address']}"
                    )

                print(core.PRINTER_NOTICE)
                print(
                    "Y 이후에는 마우스·키보드를 조작하지 말고 "
                    "기다리세요."
                )

                core.require(
                    core.ask_key(
                        "위 대상의 실제 출력을 시작할까요?",
                        "승인",
                    ) == "승인",
                    "출력을 취소했습니다.",
                )

                expected = before
                completed = []

                for number in selected:
                    print(f"\n인쇄 진행: {number}")

                    expected, path, journal = print_target(
                        frame,
                        number,
                        before["items"][number],
                        expected,
                        records[number],
                        events,
                    )

                    completed.append((path, journal))

                print(
                    "\n사이트 발급 처리 확인:",
                    len(completed),
                    "건",
                )

                if core.ask_key(
                    "위 대상의 종이가 모두 정상 출력됐나요?",
                    "확인",
                ) == "확인":
                    for path, journal in completed:
                        core.require(
                            core.read_json(path) == journal,
                            "종이 출력 확인 중 인쇄 기록이 변경됐습니다.",
                        )

                        journal.update(
                            status=DONE,
                            paper_confirmed_at=core.now(),
                            updated_at=core.now(),
                        )
                        core.save_json(path, journal)

                    print("종이 출력 확인까지 기록했습니다.")

                else:
                    print(
                        "사이트 처리 기록은 보존했습니다. "
                        "종이 출력은 미확인 상태이며 재출력하지 않습니다."
                    )

            finally:
                frame.page.remove_listener("dialog", on_dialog)
                frame.page.remove_listener("popup", on_popup)


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print(
            "중단. 기존 기록과 시도 기록을 보존합니다. "
            "다시 출력하지 마세요."
        )

    except core.StopWork as error:
        print("인쇄 중단:", error)
        print("기록을 삭제하지 말고 결과를 보내주세요.")

    except Exception:
        traceback.print_exc()
        print(
            "기록을 보존합니다. 이 실행을 반복하지 말고 "
            "오류 내용을 보내주세요."
        )
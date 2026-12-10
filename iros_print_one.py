"""별도 한 건 인쇄 시험. 기존 결제·등록 기록은 수정하지 않습니다."""
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from iros_store import (
    Store, StopWork, require, read_json, save_json, now,
)
from iros_keys import ask_key


ROOT = Path(__file__).resolve().parent.parent
STORE = Store(ROOT)
HISTORY = ROOT / "iros_print_history"

FINGERPRINT = None

PREFIX = "mf_wfm_potal_main_wfm_content_"
HOSTS = ("www.iros.go.kr", "iros.go.kr")

CELLS = (
    f'td[id^="{PREFIX}grd_nview_nissue_list_cell_"]'
    '[data-col_id="real_indi_cont"]'
)

TITLE = "[대법원 등기 인터넷서비스] - [인쇄]"

def printer_settings():
    path = Path(__file__).with_name("printer.json")
    require(path.is_file(), "실제 인쇄 전 printer.json에 프린터를 설정하세요.")
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise StopWork("printer.json을 읽지 못했습니다.") from error
    require(isinstance(config, dict) and all(
        isinstance(config.get(key), str) and config[key].strip()
        for key in ("display_name", "driver", "port")
    ), "printer.json에 표시 이름, 드라이버, 포트를 모두 입력하세요.")
    return {
        312: ("ComboBox", config["display_name"]),
        313: ("Static", config["driver"]),
        314: ("Static", config["port"]),
        315: ("Static", "[지원 가능]"),
    }


def printer_description():
    settings = printer_settings()
    return f"선택한 프린터 {settings[312][1]} / {settings[313][1]} / {settings[314][1]}"


def compact(text):
    return "".join(text.split())


def address_key(text):
    text = re.sub(r"^\[[^\]]+\]\s*", "", text)
    return re.sub(r"[\s,]+", "", text)


def cell_text(row, column):
    locator = row.locator(f'td[data-col_id="{column}"]')
    require(
        locator.count() == 1,
        f"목록 열 확인 실패: {column}",
    )
    return locator.inner_text().strip()


def web_guard(frame, allowed=None):
    requery = "열람·발급처리 목록을 재조회 합니다."

    messages = [
        el
        for el in frame.locator(
            '[id$="_wframe_txt_content"]'
        ).all()
        if el.is_visible()
    ]

    require(
        len(messages) <= 1,
        "여러 안내창이 있습니다.",
    )

    if messages:
        message = messages[0]
        text = compact(message.inner_text())

        if (
            allowed is not None
            and text == compact(allowed)
        ):
            if text == compact(requery) and native_windows():
                # 인쇄 프로그램이 끝나기 전에는
                # 재조회 확인을 누르지 않습니다.
                return None

            return message

        if allowed is None and text == compact(requery):
            windows = native_windows()

            dialogs = [
                window
                for window in windows
                if window.window_text().strip() == TITLE
            ]

            require(
                len(dialogs) == 1
                and all(
                    window.process_id()
                    == dialogs[0].process_id()
                    for window in windows
                ),
                "재조회 안내가 있으나 정상 인쇄창을 "
                "확인하지 못했습니다. "
                "자동으로 확인하거나 재발급하지 않습니다.",
            )

            printer_check(dialogs[0])

            # 정상 인쇄창 뒤에 있는 재조회 안내는 그대로 둡니다.
            return None

        raise StopWork(
            "예상하지 않은 안내창입니다. "
            "자동으로 닫지 않습니다."
        )

    for el in frame.locator(
        '[role="dialog"], '
        '[role="alertdialog"], '
        '[aria-modal="true"]'
    ).all():
        require(
            not el.is_visible(),
            "확인이 필요한 대화상자가 있습니다.",
        )

    return None


def _find_frame_before_results_period(browser):
    pages = [
        page
        for context in browser.contexts
        for page in context.pages
        if not page.is_closed()
        and urlsplit(page.url).hostname in HOSTS
    ]

    require(
        len(pages) == 1,
        "전용 엣지에 인터넷등기소 탭을 하나만 열어주세요.",
    )

    frames = [
        frame
        for frame in pages[0].frames
        if urlsplit(frame.url).hostname in HOSTS
        and any(
            el.is_visible()
            for el in frame.locator(CELLS).all()
        )
    ]

    require(
        len(frames) == 1,
        "미열람·미발급 목록을 열어주세요.",
    )

    return frames[0]


def find_frame(browser):
    from iros_results_period import ensure_period

    frame = _find_frame_before_results_period(browser)
    ensure_period(frame, [])
    return frame


def snapshot(frame):
    web_guard(frame)

    counts = re.findall(
        r"전체\s*([\d,]+)\s*건",
        frame.locator("body").inner_text(),
    )

    require(
        len(counts) == 1,
        "전체 건수를 정확히 읽지 못했습니다.",
    )

    total = int(counts[0].replace(",", ""))
    items = {}

    for cell in frame.locator(CELLS).all():
        if not cell.is_visible():
            continue

        text = cell.inner_text().strip()
        numbers = re.findall(
            r"\b\d{4}-\d{4}-\d{6}\b",
            text,
        )

        require(len(numbers) == 1, "고유번호 해석 실패")
        number = numbers[0]

        require(
            number not in items,
            "현재 페이지에 고유번호가 중복됩니다.",
        )

        row = cell.locator("xpath=ancestor::tr[1]")

        items[number] = {
            "address": text.replace(number, "", 1).strip(),
            "remaining": cell_text(row, "rmnd_bpay_tcnt"),
            "payment": cell_text(row, "bpay_dttm"),
            "kind": cell_text(row, "view_issue"),
        }

    require(
        total >= len(items),
        "전체 건수와 현재 목록이 다릅니다.",
    )
    require(
        bool(items) or total == 0,
        "목록이 비어 있습니다. 로딩 상태를 확인하세요.",
    )

    return {"total": total, "items": items}


def paid_record(number, item):
    path = ROOT / "iros_records" / f"{FINGERPRINT}.json"

    require(
        path.is_file(),
        "지정된 실제 엑셀의 진행 기록을 찾지 못했습니다.",
    )

    ledger = read_json(path)

    require(
        ledger.get("fingerprint") == FINGERPRINT,
        "엑셀 기록 식별값이 다릅니다.",
    )

    records = [
        r
        for r in ledger["records"]
        if r.get("property_number") == number
    ]

    require(
        len(records) == 1,
        "결제 기록에서 고유번호를 한 건으로 찾지 못했습니다.",
    )

    record = records[0]

    require(
        record.get("payment_status") == "결제 확인",
        "결제 확인 기록이 없습니다.",
    )

    require(
        bool(record.get("paid_site_address"))
        and address_key(record["paid_site_address"])
        == address_key(item["address"])
        and compact(record.get("site_payment_time", ""))
        == compact(item["payment"]),
        "결제 기록의 주소·결제일시와 사이트 목록이 다릅니다.",
    )

    return record


def retry_native_window_scan(read_windows):
    from pywinauto.controls.hwndwrapper import InvalidWindowHandle

    for attempt in range(4):
        require(not STORE.stop_requested(), "중단 요청이 있습니다.")
        try:
            return read_windows()
        except InvalidWindowHandle as error:
            if attempt == 3:
                raise StopWork(
                    "인쇄창 목록을 다시 읽었지만 창 상태를 확인하지 못했습니다."
                ) from error
            time.sleep(0.15)


def _read_native_windows_once():
    from pywinauto import Desktop

    return [
        w
        for w in Desktop(backend="win32").windows(
            visible_only=True,
            enabled_only=False,
        )
        if w.class_name() == "#32770"
        and (
            ("등기" in w.window_text() and "인쇄" in w.window_text())
            or "markany" in w.window_text().lower()
        )
    ]


def native_windows():
    return retry_native_window_scan(_read_native_windows_once)


def printer_check(window):
    require(
        window.window_text().strip() == TITLE,
        "인쇄창 제목이 다릅니다.",
    )

    controls = window.descendants()

    def control(identifier, cls):
        matches = [
            c
            for c in controls
            if c.element_info.control_id == identifier
            and c.class_name() == cls
        ]

        require(
            len(matches) == 1,
            f"인쇄창 항목 확인 실패: {identifier}",
        )
        require(
            matches[0].is_visible()
            and matches[0].is_enabled(),
            f"사용할 수 없는 인쇄창 항목: {identifier}",
        )

        return matches[0]

    for identifier, (cls, expected) in printer_settings().items():
        require(
            compact(control(identifier, cls).window_text())
            == compact(expected),
            f"프린터 정보가 예상과 다릅니다: {identifier}",
        )

    button = control(1, "Button")

    require(
        button.window_text().strip() == "출력",
        "출력 버튼 이름이 다릅니다.",
    )

    return button


def wait_printer(frame, unexpected):
    from iros_auto_recovery import raise_if_known_error

    print("인쇄창과 프린터가 준비되면 바로 출력을 이어갑니다.")

    deadline = time.monotonic() + 60
    last_reason = "정상 인쇄창이 나타나지 않았습니다."

    while time.monotonic() < deadline:
        require(
            not STORE.stop_requested(),
            "중단 요청으로 인쇄창 대기를 멈춥니다.",
        )
        require(
            all(event == "새 창" for event in unexpected),
            "새 브라우저 알림이 발생했습니다. 화면을 확인하세요.",
        )

        raise_if_known_error()
        windows = native_windows()
        dialogs = [
            window
            for window in windows
            if window.window_text().strip() == TITLE
        ]

        require(
            len(dialogs) <= 1,
            "인쇄 선택창이 여러 개입니다.",
        )

        if dialogs:
            window = dialogs[0]

            require(
                all(
                    w.process_id() == window.process_id()
                    for w in windows
                ),
                "서로 다른 인쇄 프로그램이 열려 있습니다.",
            )

            pages = [
                page
                for page in frame.page.context.pages
                if not page.is_closed()
            ]

            if len(pages) == 1 and pages[0] is frame.page:
                try:
                    # 창이 보여도 프린터 정보를 읽는 중일 수 있습니다.
                    printer_check(window)

                    # 전환 중 안내가 남아 있으면 닫지 않고 기다립니다.
                    web_guard(frame)

                except StopWork as error:
                    last_reason = str(error)

                else:
                    require(
                        not STORE.stop_requested(),
                        "중단 요청으로 출력을 진행하지 않습니다.",
                    )
                    require(
                        all(
                            event == "새 창"
                            for event in unexpected
                        ),
                        "새 브라우저 알림이 발생했습니다.",
                    )

                    unexpected.clear()
                    print("정상 인쇄창과 프린터 준비 완료.")
                    return window

            else:
                last_reason = (
                    "추가 웹페이지가 아직 열려 있습니다."
                )

        frame.page.wait_for_timeout(250)

    raise StopWork(
        "60초 안에 인쇄 준비를 확인하지 못했습니다. "
        f"마지막 확인 내용: {last_reason} "
        "자동 재발급·재출력하지 않습니다."
    )


def reserve(number, record, before):
    HISTORY.mkdir(parents=True, exist_ok=True)
    path = HISTORY / f"{number}.json"

    data = {
        "version": 1,
        "number": number,
        "excel_row": record["row"],
        "fingerprint": FINGERPRINT,
        "status": "발급 시도 전 기록",
        "created_at": now(),
        "before": before,
    }

    from iros_results_audit import reserve_reconciled

    if reserve_reconciled(path, record, before, data):
        return path, data

    try:
        with path.open("x", encoding="utf-8") as file:
            json.dump(
                data,
                file,
                ensure_ascii=False,
                indent=2,
            )
            file.flush()
            os.fsync(file.fileno())

    except FileExistsError:
        raise StopWork(
            "이 고유번호의 인쇄 시도 기록이 있습니다. "
            "자동 재출력하지 않습니다."
        ) from None

    return path, data


def verification_ok(before, after, number):
    if (
        after["total"] != before["total"] - 1
        or number in after["items"]
    ):
        return False

    survivors = {
        key: value
        for key, value in before["items"].items()
        if key != number
    }

    return all(
        after["items"].get(key) == value
        for key, value in survivors.items()
    )


def print_one(browser):
    require(
        not STORE.stop_requested(),
        "중단 요청이 있습니다.",
    )
    require(
        not native_windows(),
        "기존 인쇄창과 MarkAny 창을 닫은 뒤 실행하세요. "
        "출력은 누르지 마세요.",
    )

    frame = find_frame(browser)
    unexpected = []

    def on_dialog(dialog):
        unexpected.append("브라우저 알림")

    def on_popup(popup):
        unexpected.append("새 창")

    frame.page.on("dialog", on_dialog)
    frame.page.on("popup", on_popup)

    try:
        before = snapshot(frame)

        for number, item in before["items"].items():
            print(number, "/", item["address"])

        number = input(
            "\n출력할 고유번호 전체 입력: "
        ).strip()

        require(
            number in before["items"],
            "현재 페이지에 없는 고유번호입니다.",
        )

        item = before["items"][number]

        require(
            compact(item["remaining"]) == "1/1통"
            and item["kind"] == "발급",
            "미발급 1통 상태가 아닙니다.",
        )

        record = paid_record(number, item)

        print(
            f"\n엑셀 {record['row']}행 / {number}\n"
            f"{item['address']}"
        )
        print(printer_description())
        print(
            "승인하면 발급 후 실제 출력까지 한 번 진행합니다."
        )

        require(
            ask_key(
                "위 한 건을 실제 출력할까요?",
                "승인",
            ) == "승인",
            "출력을 취소했습니다.",
        )

        require(
            not STORE.stop_requested() and not unexpected,
            "중단 요청·새 알림이 있습니다.",
        )
        require(
            not native_windows(),
            "승인 중 다른 인쇄창이 열렸습니다.",
        )
        require(
            snapshot(frame) == before,
            "승인 중 사이트 목록이 변경됐습니다.",
        )
        require(
            paid_record(number, item) == record,
            "승인 중 결제 기록이 변경됐습니다.",
        )

        rows = [
            cell.locator("xpath=ancestor::tr[1]")
            for cell in frame.locator(CELLS).all()
            if cell.is_visible()
            and number in cell.inner_text()
        ]

        require(
            len(rows) == 1,
            "대상 행을 한 건으로 찾지 못했습니다.",
        )

        # 고유번호로 찾은 행의 발급 열 안에서만 선택합니다.
        column = rows[0].locator(
            'td[data-col_id="view_issue"]'
        )

        require(
            column.count() == 1,
            "대상 행의 발급 열 확인 실패",
        )

        button = column.locator(
            '[id="btn_issue"][title="발급 버튼"]'
        )

        require(
            button.count() == 1
            and button.is_visible()
            and button.is_enabled()
            and compact(button.inner_text()) == "발급"
            and button.evaluate(
                "el => el.tagName.toUpperCase()"
            ) == "W2:ANCHOR",
            "대상 행의 발급 요소가 확인된 구조와 다릅니다. "
            "클릭하지 않았습니다.",
        )

        # 이 기록 이후에는 실패해도 자동 재발급하지 않습니다.
        path, journal = reserve(number, record, before)
        button.click(timeout=10000)

        window = wait_printer(frame, unexpected)

        require(
            not STORE.stop_requested() and not unexpected,
            "중단 요청·새 알림이 있습니다.",
        )
        web_guard(frame)

        windows = native_windows()

        require(
            len([
                w for w in windows
                if w.window_text().strip() == TITLE
            ]) == 1
            and any(
                w.handle == window.handle
                for w in windows
            )
            and all(
                w.process_id() == window.process_id()
                for w in windows
            ),
            "인쇄창 구성이 변경됐습니다.",
        )

        printer_check(window)

        journal.update(
            status="출력 요청 전 기록",
            updated_at=now(),
        )
        save_json(path, journal)

        require(
            not STORE.stop_requested() and not unexpected,
            "중단 요청·새 알림이 있습니다.",
        )
        web_guard(frame)

        output = printer_check(window)

        # 실제 출력 요청은 한 번만 합니다.
        output.click()

        journal.update(
            status="출력 요청 후 결과 확인 필요",
            updated_at=now(),
        )
        save_json(path, journal)

        text = "열람·발급처리 목록을 재조회 합니다."
        deadline = time.monotonic() + 90

        while True:
            require(
                not unexpected,
                "새 브라우저 알림·팝업이 발생했습니다.",
            )
            require(
                not STORE.stop_requested(),
                "중단 요청으로 결과 확인을 멈춥니다.",
            )

            message = web_guard(frame, allowed=text)

            if message is not None:
                break

            require(
                time.monotonic() < deadline,
                "재조회 안내를 확인하지 못했습니다. "
                "재출력하지 않습니다.",
            )
            frame.page.wait_for_timeout(250)

        identifier = message.get_attribute("id")

        require(
            identifier
            and identifier.endswith("_txt_content"),
            "재조회 안내 ID 확인 실패",
        )

        confirm = frame.locator(
            f'[id="{identifier.removesuffix("_txt_content")}'
            '_btn_confirm2"]'
        )

        require(
            confirm.count() == 1
            and confirm.is_visible()
            and confirm.is_enabled()
            and confirm.inner_text().strip() == "확인",
            "재조회 확인 버튼 구조 확인 실패",
        )

        confirm.click(timeout=10000)
        message.wait_for(state="hidden", timeout=30000)

        deadline = time.monotonic() + 30
        last = None

        while time.monotonic() < deadline:
            require(
                not unexpected
                and not STORE.stop_requested(),
                "새 알림 또는 중단 요청이 있습니다.",
            )

            after = snapshot(frame)

            if (
                verification_ok(before, after, number)
                and after == last
            ):
                journal.update(
                    status="사이트 발급 처리 확인·종이 출력 미확인",
                    after=after,
                    updated_at=now(),
                )
                save_json(path, journal)

                print(
                    "\n대상 고유번호 소멸과 "
                    "전체 1건 감소를 확인했습니다."
                )
                print(
                    "실제 종이 출력 완료는 "
                    "별도 확인이 필요합니다."
                )
                print("인쇄 기록:", path)
                return

            last = after
            frame.page.wait_for_timeout(500)

        raise StopWork(
            "목록 변경을 확정하지 못했습니다. "
            "기록을 유지하며 재출력하지 않습니다."
        )

    finally:
        frame.page.remove_listener("dialog", on_dialog)
        frame.page.remove_listener("popup", on_popup)

def main():
    print(
        "별도 한 건 인쇄 시험. "
        "기존 결제·등록 기록은 수정하지 않습니다."
    )
    print(
        "현재 페이지에서 고유번호로 지정한 "
        "한 건만 실제 출력합니다."
    )

    from playwright.sync_api import sync_playwright

    with STORE.locked():
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(
                "http://127.0.0.1:9222",
                timeout=10000,
            )
            print_one(browser)


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print(
            "\n사용자 중단. 인쇄 시도 기록을 유지하며 "
            "자동 재출력하지 않습니다."
        )

    except StopWork as error:
        print("\n인쇄 중단:", error)
        print(
            "인쇄 기록을 삭제하지 말고 "
            "현재 화면과 프린터를 확인하세요."
        )

    except Exception as error:
        print("\n오류 종류:", type(error).__name__)
        print(
            "인쇄 기록을 유지합니다. "
            "결과가 불확실하므로 재출력하지 마세요."
        )
"""기존 집합건물 엑셀 행 범위 인쇄. 기본 모드는 조회 검사만 수행합니다."""
import ctypes
import hashlib
import math
import time
import traceback
from pathlib import Path

import iros_print_one as core
import iros_print_run as program
import iros_print_support as support
import iros_auto_recovery as auto
import iros_print_early_scan as early_scan
import iros_print_workbook as print_workbook
import iros_workbook_session as workbook_session
import iros_print_loading_fix as print_loading_fix
import iros_print_page_move_fix as page_move_fix
from iros_store import row_ranges
from iros_print_batch_recovery import PrintBatch
from playwright.sync_api import sync_playwright

PAG = core.PREFIX + "pgl_nview_nissue_list"

DONE = {
    "종이 출력 확인·사이트 처리 미확인",
    "종이 출력 확인·사이트 발급 처리 확인",
    "수동 종이 출력 확인·사이트 발급 처리 확인",
}


class Pages:
    def __init__(self, frame, events):
        self.frame = print_loading_fix.frame_ref(frame)
        self.events = events
        self.dates = self.date_values()
        self._navigation_refresh = program.refresh_issue_list
        print_loading_fix.initialize_print_list(self, program, core)

    def date_values(self):
        values = []

        for part in ("st", "ed"):
            field = self.frame.locator(
                f'[id="{core.PREFIX}ica_bpay_{part}_date_input"]'
            )

            core.require(
                field.count() == 1 and field.is_visible(),
                "조회 날짜 필드를 확인하지 못했습니다.",
            )
            values.append(field.input_value())

        core.require(
            all(values),
            "조회 날짜가 비어 있습니다.",
        )
        return tuple(values)

    def number(self):
        labels = [
            el
            for el in self.frame.locator(
                f'a[id^="{PAG}_page_"].w2pageList_label_selected'
            ).all()
            if el.is_visible()
        ]

        core.require(
            len(labels) == 1,
            "선택된 페이지를 한 개로 읽지 못했습니다.",
        )
        return int(labels[0].inner_text().strip())

    def read(self, progress=None):
        deadline = time.monotonic() + 30

        while time.monotonic() < deadline:
            program.check_running(self.frame, self.events)

            core.require(
                self.date_values() == self.dates,
                "조회 날짜가 변경됐습니다.",
            )

            if progress is not None:
                progress()
            snapshot = program.stable_snapshot(self.frame, self.events, progress=progress)

            if snapshot["total"] == 0:
                return 1, snapshot

            try:
                page = self.number()

            except core.StopWork:
                self.frame.page.wait_for_timeout(500)
                continue

            last = math.ceil(snapshot["total"] / 10)
            expected = min(
                10,
                snapshot["total"] - (page - 1) * 10,
            )

            if (
                1 <= page <= last
                and len(snapshot["items"]) == expected
            ):
                return page, snapshot

            self.frame.page.wait_for_timeout(500)

        raise core.StopWork(
            "페이지 번호와 목록 항목 수를 안정적으로 확인하지 못했습니다."
        )

    def labels(self):
        return print_loading_fix.labels(self, program, core)

    def go(self, target, total):
        return print_loading_fix.go(self, target, total, self._go_without_loading_recovery, program, core, prepare_issue_frame)

    def _go_without_loading_recovery(self, target, total):
        return page_move_fix.move(self, target, total, program, core)

    def scan(self, total):
        return print_loading_fix.scan(self, total, program=program, core=core)

    def find(self, number, total):
        _, snapshot = self.read()

        core.require(
            snapshot["total"] == total,
            "승인 후 전체 건수가 변경됐습니다.",
        )

        if number in snapshot["items"]:
            return self.number(), snapshot

        for page in range(1, math.ceil(total / 10) + 1):
            snapshot = self.go(page, total)

            if number in snapshot["items"]:
                return page, snapshot

        raise core.StopWork(
            f"{number}: 전체 페이지에서 대상을 찾지 못했습니다. "
            "재출력하지 않습니다."
        )


def choose_excel():
    return workbook_session.selected_excel()


from iros_results_audit import may_start, reprint_ready


def plan(ledger, start, end, batch=None):
    targets = []
    excluded = []
    printed = []
    numbers = set()

    for record in ledger["records"]:
        if not start <= record["row"] <= end:
            continue

        if record.get("payment_status") != "결제 확인":
            excluded.append(record["row"])
            continue

        number = record.get("property_number")

        core.require(
            number and number not in numbers,
            "고유번호 누락 또는 명단 내 중복입니다.",
        )
        numbers.add(number)

        path = core.HISTORY / f"{number}.json"

        if path.exists():
            history = core.read_json(path)

            core.require(
                history.get("number") == number
                and history.get("fingerprint") == core.FINGERPRINT
                and history.get("excel_row") == record["row"],
                "기존 인쇄 기록 연결이 다릅니다.",
            )
            if reprint_ready(history) or auto.retry_prepared(number, record):
                targets.append(record)
                continue
            if batch is not None and history.get("status") not in DONE:
                batch.defer(record, "기존 인쇄 결과 미확인으로 이번 출력 보류")
                continue
            core.require(
                history.get("status") in DONE,
                f"{record['row']}행: 이전 인쇄 결과 확인이 필요합니다. "
                "자동 재출력하지 않습니다.",
            )

            printed.append(record["row"])

        else:
            targets.append(record)

    print(
        "결제 확인 안 됨·발급불가 등 제외:",
        row_ranges(excluded),
    )
    print(
        "기존 종이 출력 확인 완료:",
        row_ranges(printed),
    )

    return sorted(
        targets,
        key=lambda record: record["row"],
    )


def prepare_issue_frame(browser, *, batch=None, events=None, recover_action=None):
    import iros_app as app
    from iros_print_browser_recovery import open_print_list

    core.require(
        app.DATA_ROOT.resolve() == core.ROOT.resolve(),
        "등록·결제와 인쇄의 자료 위치가 다릅니다.",
    )
    return open_print_list(
        browser, core, program, print_loading_fix, app._navigate_site_before_results_period,
        batch=batch, events=events, recover_action=recover_action,
    )


def main():
    print("인쇄 방식: 1. 발급순(엑셀 행번호 순) / 2. 빠른 인쇄(첫 페이지 순)")
    order = input("인쇄 방식 [기본 1]: ").strip() or "1"
    print("실행 구분: 1. 검사만 / 2. 실제 인쇄")
    mode = input("실행 구분 [기본 1]: ").strip() or "1"
    core.require(order in ("1", "2") and mode in ("1", "2"), "선택 번호를 확인하세요.")
    if mode == "2":
        core.require(bool(ctypes.windll.shell32.IsUserAnAdmin()), "관리자 권한으로 실행하세요.")
    selected = choose_excel()
    if not selected:
        return
    workbook_session.bind_print(core, selected)

    with core.STORE.locked():
        ledger = core.read_json(core.ROOT / "iros_records" / f"{core.FINGERPRINT}.json")
        core.require(ledger.get("fingerprint") == core.FINGERPRINT, "명단 식별값 불일치")
        batch = PrintBatch(core, program) if mode == "2" else None
        try:
            targets = []
            recovered = None
            if order == "1":
                start = int(input("시작 엑셀 행: ").strip())
                end = int(input("마지막 엑셀 행: ").strip())
                last_row = max(record["row"] for record in ledger["records"])
                core.require(1 <= start <= end <= last_row, "엑셀 행 범위를 확인하세요.")
                if batch is not None:
                    batch.paper_range = (start, end)
                if mode == "2":
                    with sync_playwright() as recovery_playwright:
                        recovery_browser = recovery_playwright.chromium.connect_over_cdp(
                            "http://127.0.0.1:9222", timeout=10000)
                        recovery_frame = print_loading_fix.open_frame(recovery_browser, prepare_issue_frame, core, batch)
                        recovery_events = []
                        def recovery_dialog(dialog):
                            recovery_events.append("브라우저 알림")
                        recovery_frame.page.on("dialog", recovery_dialog)
                        try:
                            recovery_pages = Pages(recovery_frame, recovery_events)
                            recovery_pages._print_batch = batch
                            recovered = support.reconcile(recovery_pages, ledger, start, end, batch=batch)
                        except (Exception, KeyboardInterrupt) as error:
                            support.diagnose(recovery_frame, "recovery", error)
                            raise
                        finally:
                            recovery_frame.page.remove_listener(
                                "dialog", recovery_dialog)
                targets = plan(ledger, start, end, batch=batch)
                print("이번 미출력 대상:", len(targets), "건")
                if not targets:
                    return
            core.require(not core.native_windows(), "기존 인쇄창·MarkAny 창을 먼저 닫아주세요.")

            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=10000)
                frame = print_loading_fix.open_frame(browser, prepare_issue_frame, core, batch)
                events = []
                def on_dialog(dialog):
                    events.append("브라우저 알림")
                def on_popup(popup):
                    events.append("새 창")
                frame.page.on("dialog", on_dialog)
                frame.page.on("popup", on_popup)
                original_refresh = program.refresh_issue_list

                try:
                    completed = []
                    printing = False
                    pages = Pages(frame, events)
                    pages._print_batch = batch
                    _, initial = pages.read()
                    total = initial["total"]
                    if not total:
                        print("현재 조회 목록이 비어 있습니다.")
                        return

                    def verify_target(number, item, expected_record=None):
                        matches = [record for record in ledger["records"]
                                   if record.get("property_number") == number]
                        core.require(len(matches) == 1,
                                     f"{number}: 선택한 명단의 고유번호와 한 건으로 대조하지 못했습니다.")
                        record = matches[0]
                        core.require(record.get("payment_status") == "결제 확인",
                                     "결제 확인된 대상이 아닙니다.")
                        core.require(core.paid_record(number, item) == record,
                                     "주소·결제일시·엑셀 기록이 다릅니다.")
                        core.require(expected_record is None or expected_record == record,
                                     "승인한 엑셀 행과 다릅니다.")
                        core.require(item["kind"] == "발급" and core.compact(item["remaining"]) == "1/1통",
                                     "발급 1통 상태가 아닙니다.")
                        core.require(may_start(number, record, item)
                                     or auto.retry_prepared(number, record),
                                     f"{record['row']}행: 기존 인쇄 시도 기록이 있습니다. 다시 출력하지 않습니다.")
                        return record

                    def find_backwards(number, expected_total):
                        return early_scan.find(find_backwards, pages, targets, number, expected_total, verify_target)

                    skipped_head = []

                    def next_head(expected_total):
                        page, offset = divmod(len(skipped_head), 10)
                        snapshot = pages.go(page + 1, expected_total)
                        numbers = list(snapshot["items"])
                        core.require(
                            len(numbers) > offset and numbers[:offset] == skipped_head[page * 10:],
                            "빠른 인쇄의 다음 대상 위치를 확인하지 못했습니다.",
                        )
                        number = numbers[offset]
                        record = verify_target(number, snapshot["items"][number])
                        return number, record, snapshot

                    def print_one(page_number, before, record):
                        number = record["property_number"]
                        old_total = before["total"]

                        def refresh_and_restore(current_frame, current_events, target_number=None):
                            for _ in range(2):
                                print_loading_fix.wait_ready(pages, program, core)
                                if pages.date_values() != pages.dates:
                                    restored = print_loading_fix.select_print_three_months(pages, program, core)
                                    core.require(restored == pages.dates, "인쇄 후 기존 조회 기간을 복원하지 못했습니다.")
                                original_refresh(current_frame, current_events, number)
                                print_loading_fix.wait_ready(pages, program, core)
                                if pages.date_values() == pages.dates:
                                    break
                            else:
                                raise core.StopWork("조회 후 결제일자가 다시 변경됐습니다.")
                            deadline = time.monotonic() + 45
                            while time.monotonic() < deadline:
                                _, observed = pages.read()
                                if observed["total"] == old_total - 1:
                                    destination = min(page_number, max(1, math.ceil(observed["total"] / 10)))
                                    pages.go(destination, observed["total"])
                                    return
                                core.require(observed["total"] == old_total,
                                             f"사이트 건수 불일치: {old_total}→{observed['total']}")
                                current_frame.page.wait_for_timeout(500)
                            raise core.StopWork("출력 후 전체 1건 감소를 확인하지 못했습니다. 기록을 보존합니다.")

                        def inspect(expected, closed_print_popup):
                            if closed_print_popup:
                                print(f"오류창 정리 후 메인 복귀 / 엑셀 {record['row']}행")
                            allowed = (expected["total"], expected["total"] - 1)
                            print_loading_fix.restore_with_retry(
                                pages, allowed, program, core, prepare_issue_frame,
                                handle_current_notice=not closed_print_popup,
                                refresh_first=not closed_print_popup,
                            )
                            _, current = pages.read()
                            direct = support.direct_recovery(
                                pages, page_number, expected, number, current["total"]
                            )
                            core.require(
                                direct is not None,
                                f"{number}: 재접속한 목록에서 인쇄 결과를 확인하지 못했습니다.",
                            )
                            return direct

                        def reconnect(expected):
                            print(f"자동 재출력 전 메인 복귀 / 엑셀 {record['row']}행")
                            print_loading_fix.restore_with_retry(
                                pages, expected["total"], program, core, prepare_issue_frame
                            )
                            direct = support.direct_recovery(
                                pages, page_number, expected, number, expected["total"]
                            )
                            core.require(
                                direct is not None and direct[0] == "unchanged",
                                f"{number}: 재접속 후 대상 또는 목록이 바뀌었습니다.",
                            )
                            return direct[1]

                        program.refresh_issue_list = refresh_and_restore
                        try:
                            return batch.print_target(pages, before, record, inspect, reconnect)
                        finally:
                            program.refresh_issue_list = original_refresh

                    if order == "1":
                        if mode == "1":
                            print("대상 검사: 이번 대상이 모두 확인되면 탐색을 종료합니다.")
                            items = early_scan.collect(pages, total, [record["property_number"] for record in targets])

                            for record in targets:
                                number = record["property_number"]
                                program.check_running(frame, events)
                                core.require(
                                    pages.date_values() == pages.dates,
                                    "조회 날짜가 변경됐습니다.",
                                )
                                core.require(
                                    number in items,
                                    f"{number}: 전체 목록에서 대상을 찾지 못했습니다.",
                                )
                                verify_target(number, items[number], record)
                                print(
                                    f"검사 확인: {record['row']} | {number} | "
                                    f"{items[number]['address']}"
                                )

                            print("발급순 대상 검사 완료. 인쇄·기록 변경 없음.")
                            return

                        early_scan.prepare(
                            pages, targets, total, verify_target, find_backwards,
                            recovered=recovered,
                        )
                        count = len(targets)
                        print(f"{Path(selected).name} / {start}~{end}행 / 최대 {count}건")
                        print("엑셀 행번호 순으로 처리하며, 누락·불확실한 대상이 있으면 중단합니다.")
                    else:
                        number, first_record, first = next_head(total)
                        print(f"현재 첫 건: 엑셀 {first_record['row']}행 | {number} | {first['items'][number]['address']}")
                        if mode == "1":
                            print("빠른 인쇄 검사 완료: 현재 첫 건만 대조했습니다.")
                            print("인쇄·기록 변경 없음. 다음 건은 실제 처리 직전에 대조합니다.")
                            return
                        count = int(input("이번 인쇄 건수 [기본 1]: ").strip() or "1")
                        core.require(1 <= count <= total, "현재 전체 건수 이내로 입력하세요.")
                        print(f"현재 조회 조건의 첫 건부터 최대 {count}건을 처리합니다.")
                        print("선택 명단과 다른 건이나 기존 시도 기록이 나오면 출력하지 않고 멈춥니다.")

                    print(core.printer_description())
                    core.require(core.ask_key("위 방식과 대상의 실제 출력을 승인할까요?", "승인") == "승인",
                                 "취소했습니다.")
                    printing = True
                    for index in range(count):
                        batch.record = None
                        if order == "1":
                            record = targets[index]
                            batch.record = record
                            number = record["property_number"]
                            page_number, before = find_backwards(number, total)
                            verify_target(number, before["items"][number], record)
                        else:
                            number, record, before = next_head(total)
                            batch.record = record
                            page_number = len(skipped_head) // 10 + 1
                        print(f"인쇄 {index + 1}/{count}: 엑셀 {record['row']}행 / {number}")
                        after, _, history = print_one(page_number, before, record)
                        if after["total"] == total:
                            if order == "1":
                                find_backwards.last_target = None
                            else:
                                skipped_head.append(number)
                        total = after["total"]
                        if history.get("status") == support.SITE_DONE:
                            completed.append(record["row"])
                    printing = False
                    print("이번 사이트 처리 확인:", len(completed), "건")
                except (Exception, KeyboardInterrupt) as error:
                    support.diagnose(frame, locals().get("number", "navigation"), error)
                    if printing and order == "1":
                        remaining = targets[index + 1:] if batch.record is not None else targets[index:]
                        print("아직 시도하지 않은 행:", row_ranges([r["row"] for r in remaining]))
                    raise
                finally:
                    program.refresh_issue_list = original_refresh
                    frame.page.remove_listener("dialog", on_dialog)
                    frame.page.remove_listener("popup", on_popup)
        except (Exception, KeyboardInterrupt) as error:
            if batch is not None:
                batch.note(error)
            raise
        finally:
            if batch is not None:
                try:
                    batch.finish(ledger)
                except (Exception, KeyboardInterrupt) as error:
                    print(f"종이 확인 중단 / 미확인 이력 보존: {error}")


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print(
            "중단. 인쇄 시도 기록을 보존합니다. "
            "다시 출력하지 마세요."
        )

    except core.StopWork as error:
        print("범위 인쇄 중단:", error)

    except Exception:
        traceback.print_exc()
        print(
            "시도 기록을 삭제하거나 "
            "같은 건을 다시 출력하지 마세요."
        )
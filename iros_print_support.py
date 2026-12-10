
"""인쇄 진단과 재실행 복구. 프린터 대기열에 접근하지 않습니다."""
import json
import shutil
import time
import traceback
from datetime import datetime
import iros_print_one as core
import iros_auto_recovery as auto

SITE_DONE = "사이트 발급 처리 확인·종이 출력 미확인"
DONE = "종이 출력 확인·사이트 발급 처리 확인"
MANUAL_DONE = "수동 종이 출력 확인·사이트 발급 처리 확인"
PAPER_ONLY = "종이 출력 확인·사이트 처리 미확인"
PAUSE_SECONDS = 3


def paper_candidate(record):
    number = record.get("property_number")
    if not number:
        return None
    path = core.HISTORY / f"{number}.json"
    if not path.is_file():
        return None
    data = core.read_json(path)
    if (
        data.get("number") != number
        or data.get("excel_row") != record["row"]
        or data.get("fingerprint") != core.FINGERPRINT
        or isinstance(data.get("results_reprint"), dict)
        or data.get("paper_confirmed_at")
        or data.get("status") in {DONE, MANUAL_DONE, PAPER_ONLY}
    ):
        return None
    if data.get("results_missing") or data.get("status") == SITE_DONE or data.get("mouse_click_attempts"):
        return path, data
    return None



def backup(path):
    folder = core.HISTORY / "recovery_backups" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    folder.mkdir(parents=True, exist_ok=False)
    shutil.copy2(path, folder / path.name)
    return folder


def phase(path, journal, name):
    journal.update(recovery_phase=name, updated_at=core.now())
    core.save_json(path, journal)


def diagnose(frame, number, error):
    if getattr(error, '_iros_diagnosed', False):
        return
    try:
        folder = core.ROOT / "iros_print_diagnostics" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        folder.mkdir(parents=True, exist_ok=False)
        detail = {
            "number": number,
            "time": core.now(),
            "error": str(error),
            "traceback": traceback.format_exc(),
        }
        path = core.HISTORY / f"{number}.json"
        if path.exists():
            detail["journal"] = core.read_json(path)
        try:
            detail["url"] = frame.page.url
            detail["screen_text"] = frame.locator("body").inner_text(timeout=3000)
        except Exception as exc:
            detail["text_error"] = str(exc)
        (folder / "error.json").write_text(
            json.dumps(detail, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            frame.page.screenshot(
                path=str(folder / "screen.png"),
                timeout=5000,
            )
        except Exception as exc:
            (folder / "screenshot_error.txt").write_text(
                str(exc), encoding="utf-8",
            )
        error._iros_diagnosed = True
        print("오류 자료 저장:", folder)
    except Exception as exc:
        print("오류 자료 저장 실패:", type(exc).__name__)


def pause(frame, events, check):
    print(f"다음 출력 전 {PAUSE_SECONDS}초 대기…")
    deadline = time.monotonic() + PAUSE_SECONDS
    while time.monotonic() < deadline:
        check(frame, events)
        frame.page.wait_for_timeout(250)


def confirm_paper(entries, errors=(), deferred=None):
    """이력과 일치하는 항목만 사용자가 고른 만큼 기록합니다."""
    entries = sorted(entries, key=lambda entry: entry[1]["excel_row"])
    print("종이 확인 대상")
    print("번호 | 엑셀 행번호 | 고유번호 | 사이트 상태")
    for index, (_, data) in enumerate(entries, 1):
        site = "확인" if data.get("status") == SITE_DONE else data.get("site_print_status", "미확인")
        if data.get("batch_missing_after_error"):
            site = "미확인 (오류발생)"
        elif data.get("known_markany_errors") or any(
            event.get("event") == "batch_print_error" for event in data.get("recovery_log", [])
        ):
            site += " (오류발생)"
        print(f"{index} | {data['excel_row']} | {data['number']} | {site}")

    if errors:
        print("행 번호 | 고유번호 | 오류종류")
        for kind, row, number in sorted(errors, key=lambda entry: (entry[1] or float("inf"), entry[2], entry[0])):
            print(f"{str(row) + '행' if row else '-'} | {number} | {kind}")
    if deferred:
        print("출력 보류 행:", ", ".join(str(row) for row in sorted(deferred)))
    if not entries:
        return

    while True:
        answer = input("모두 출력됐으면 확인, 빠진 건이 있으면 미출력 번호만 쉼표로 입력 [Enter: 보류]: ").strip()
        if not answer:
            return
        if answer == "확인":
            selected = entries
            break
        parts = [part.strip() for part in answer.split(",")]
        choices = {str(index): entry for index, entry in enumerate(entries, 1)}
        if all(part in choices for part in parts):
            missing = set(parts)
            selected = [entry for index, entry in choices.items() if index not in missing]
            break
        print("표의 번호를 확인하세요.")

    for path, data in selected:
        core.require(core.read_json(path) == data, "종이 확인 중 기록이 변경됐습니다.")
        backup(path)
        status = DONE if data.get("status") == SITE_DONE else PAPER_ONLY
        core.save_json(path, dict(data, status=status, paper_confirmed_at=core.now(), updated_at=core.now()))
    print(f"종이 확인 {len(selected)}건 기록 / {len(entries) - len(selected)}건 미확인")


def confirm_saved_paper(ledger):
    entries = {}
    for record in ledger["records"]:
        candidate = paper_candidate(record)
        if candidate is not None:
            path, data = candidate
            entries[path] = data
    confirm_paper(entries.items())


def remember_print_page(frame, path, journal):
    prefix = core.PREFIX + "pgl_nview_nissue_list_page_"
    labels = [
        label for label in frame.locator(
            f'a[id^="{prefix}"].w2pageList_label_selected'
        ).all() if label.is_visible()
    ]
    journal.pop("print_page", None)
    journal.pop("print_dates", None)
    if len(labels) == 1:
        text = labels[0].inner_text().strip()
        fields = [
            frame.locator(f'[id="{core.PREFIX}ica_bpay_{part}_date_input"]')
            for part in ("st", "ed")
        ]
        if text.isdigit() and all(field.count() == 1 for field in fields):
            dates = [field.input_value() for field in fields]
            if all(dates):
                journal.update(print_page=int(text), print_dates=dates)
    core.save_json(path, journal)


def direct_recovery(pages, page, before, number, total):
    if (
        type(page) is not int
        or not 1 <= page <= (total + 9) // 10
        or not isinstance(before, dict)
        or total not in (before.get("total"), (before.get("total") or 0) - 1)
        or number not in before.get("items", {})
    ):
        return None

    snapshot = pages.go(page, total)
    old_items = before["items"]
    new_items = snapshot["items"]

    if total == before["total"] and list(old_items.items()) == list(new_items.items()):
        return "unchanged", snapshot

    survivors = [(n, item) for n, item in old_items.items() if n != number]
    if (
        total == before["total"] - 1
        and number not in new_items
        and list(new_items.items())[:len(survivors)] == survivors
        and survivors
    ):
        return "processed", snapshot

    return None


def recovery_items(pages, initial, pending, observed):
    total = initial["total"]
    records = {path: (record, data) for record, path, data in pending}
    records.update(observed)
    snapshots = {}
    positions = {}

    for record, data in records.values():
        number = record["property_number"]
        page = data.get("print_page")
        before = data.get("before")
        if list(pages.dates) != data.get("print_dates"):
            page = None
            # 예전 이력은 현재 페이지의 항목과 직접 일치할 때만 활용합니다.
            if (
                "print_dates" not in data
                and isinstance(before, dict)
                and before.get("total") == total
                and number in initial["items"]
                and list(before.get("items", {}).items()) == list(initial["items"].items())
            ):
                current, _ = pages.read()
                page = current

        result = direct_recovery(pages, page, before, number, total)
        if result is None:
            print(f"인쇄 복구: {record['row']}행 / {number} 직접 대조 불가, 이력 유지")
            continue
        _, snapshot = result
        snapshots[number] = snapshot
        positions[number] = page
        print(f"인쇄 복구: {record['row']}행 / {page}페이지 직접 대조")

    return snapshots, positions


def reconcile(pages, ledger, start, end, batch=None):
    pending = []
    observed_candidates = {}
    for record in ledger["records"]:
        if not start <= record["row"] <= end:
            continue
        candidate = paper_candidate(record)
        if candidate is not None and candidate[1].get("status") != SITE_DONE:
            path, data = candidate
            observed_candidates[path] = (record, data)
        number = record.get("property_number")
        if not number:
            continue
        path = core.HISTORY / f"{number}.json"
        if not path.exists():
            continue
        data = core.read_json(path)
        core.require(
            data.get("number") == number
            and data.get("excel_row") == record["row"]
            and data.get("fingerprint") == core.FINGERPRINT,
            "복구 기록 연결 불일치",
        )
        if data.get("results_missing") or isinstance(data.get("results_reprint"), dict):
            observed_candidates.pop(path, None)
            continue
        if data.get("status") not in {DONE, MANUAL_DONE, SITE_DONE}:
            pending.append((record, path, data))

    if not pending and not observed_candidates:
        return

    core.require(
        not core.native_windows(),
        "기존 인쇄창을 닫은 뒤 다시 실행하세요.",
    )
    _, initial = pages.read()
    snapshots, positions = recovery_items(pages, initial, pending, observed_candidates)
    for path, (record, data) in observed_candidates.items():
        number = record["property_number"]
        item = snapshots.get(number, {}).get("items", {}).get(number)
        if item is None:
            continue
        try:
            matches = (
                item.get("kind") == "발급"
                and core.compact(item.get("remaining", "")) == "1/1통"
                and core.paid_record(number, item) == record
            )
        except core.StopWork:
            matches = False
        if not matches:
            continue
        core.require(core.read_json(path) == data, "복구 중 기록 변경")
        backup(path)
        data = dict(
            data,
            site_print_status="발급-미인쇄",
            site_print_checked_at=core.now(),
            updated_at=core.now(),
        )
        core.save_json(path, data)
        observed_candidates[path] = (record, data)
        print(f"{record['row']}행 / {number}: 발급-미인쇄 (사이트 잔여 1/1통)")

    pending = [
        (record, path, observed_candidates[path][1] if path in observed_candidates else data)
        for record, path, data in pending
    ]
    confirmed = []

    for record, path, data in pending:
        number = record["property_number"]
        core.require(core.read_json(path) == data, "복구 중 기록 변경")
        status = data.get("status")
        snapshot = snapshots.get(number)
        if snapshot is None:
            continue
        items = snapshot["items"]

        if status == PAPER_ONLY:
            before = data.get("before")
            if (
                isinstance(before, dict)
                and isinstance(before.get("total"), int)
                and isinstance(before.get("items"), dict)
                and number in before["items"]
                and initial["total"] == before["total"] - 1
                and number not in items
                and all(items.get(n) == item for n, item in before["items"].items() if n != number)
            ):
                backup(path)
                core.save_json(path, dict(
                    data, status=DONE, site_processing_verified=True,
                    after=snapshot, updated_at=core.now(),
                ))
                print(f"{record['row']}행 / {number}: 사이트 처리 확인")
            else:
                print(f"{record['row']}행 / {number}: 종이 확인 / 사이트 미확인 유지")
            continue

        if number not in items:
            if (number in positions or data.get("known_markany_errors", 0) > 0) and status != SITE_DONE:
                core.require(auto.assess(data["before"], number, items, initial["total"]) == "processed",
                             "기존 오류 기록의 사이트 처리 대조 실패")
                backup(path)
                data.update(status=SITE_DONE, after=snapshot, updated_at=core.now())
                core.save_json(path, data)
                status = SITE_DONE
            core.require(
                status == SITE_DONE and data.get("after") is not None,
                f"{record['row']}행: 대상은 목록에 없지만 처리 완료 증거가 부족합니다. 기록 보존.",
            )
            confirmed.append((record, path, data))
            continue

        core.require(
            status != SITE_DONE,
            "처리 완료 기록과 현재 목록이 충돌합니다.",
        )
        item = items[number]
        core.require(
            core.paid_record(number, item) == record
            and item["kind"] == "발급"
            and core.compact(item["remaining"]) == "1/1통",
            "복구 대상의 주소·결제·발급 상태 불일치",
        )

        if data.get("known_markany_errors", 0) > 0:
            core.require(auto.assess(data["before"], number, items, initial["total"]) == "unchanged",
                         "기존 오류 기록과 현재 목록이 다릅니다.")
            if batch is not None and data.get("automatic_reprints", 0) >= auto.MAX_REPRINTS:
                continue
            if not auto.retry_prepared(number, record):
                target_page = positions[number]
                snapshot = pages.go(target_page, initial["total"])
                auto.prepare_retry(number, snapshot)
            continue

        if data.get("mouse_click_attempts"):
            if batch is not None:
                continue
            answer = input(
                f"엑셀 {record['row']}행 / {number}: "
                "종이가 안 나왔고 기존 인쇄창도 닫혔나요? "
                "재개하려면 미출력 입력: "
            ).strip()
            core.require(
                answer == "미출력",
                "출력 결과 확인 필요. 기록을 보존합니다.",
            )
        else:
            core.require(
                status == "발급 시도 전 기록",
                "알 수 없는 인쇄 단계입니다. 기록을 보존합니다.",
            )

        folder = backup(path)
        path.rename(folder / (path.name + ".released"))
        print(f"{record['row']}행: 중단 기록 보관, 출력 대상 복구")

    if batch is None:
        confirm_paper([(path, data) for _, path, data in confirmed])

    return None

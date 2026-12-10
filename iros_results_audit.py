import ast
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory


def linked(history, record, fingerprint):
    return (
        history.get("number") == record.get("property_number")
        and history.get("excel_row") == record["row"]
        and history.get("fingerprint") == fingerprint
    )


def reprint_ready(history, item=None):
    marker = history.get("results_reprint")
    return isinstance(marker, dict) and (item is None or item == marker)


def may_start(number, record, item):
    import iros_print_one as core

    path = core.HISTORY / f"{number}.json"
    if not path.exists():
        return True
    data = core.read_json(path)
    return linked(data, record, core.FINGERPRINT) and reprint_ready(data, item)


def reserve_reconciled(path, record, before, data):
    import iros_print_one as core
    import iros_print_support as support

    if not path.exists():
        return False
    old = core.read_json(path)
    if not reprint_ready(old):
        return False

    number = record["property_number"]
    core.require(
        linked(old, record, core.FINGERPRINT)
        and number in before["items"]
        and reprint_ready(old, before["items"][number]),
        "목록 대조 후 인쇄 대상이 변경됐습니다.",
    )
    archived = support.backup(path)
    data["prior_history_backup"] = str(archived / path.name)
    core.require(core.read_json(path) == old, "이전 인쇄 이력이 변경됐습니다.")
    core.save_json(path, data)
    return True


def date_only(text):
    match = re.match(
        r"\s*(\d{4})[-./]?(\d{2})[-./]?(\d{2})(?!\d)", str(text)
    )
    if match:
        try:
            return date(*(int(part) for part in match.groups()))
        except ValueError:
            pass
    return None


def record_results(core, support, ledger, items, dates):
    first, last = map(date_only, dates)
    core.require(
        first is not None and last is not None and first <= last,
        "조회 기간을 해석하지 못했습니다.",
    )
    counts = Counter(record.get("property_number") for record in ledger["records"])
    absent = []
    remaining = []
    unresolved = []
    core.HISTORY.mkdir(parents=True, exist_ok=True)

    for record in sorted(ledger["records"], key=lambda entry: entry["row"]):
        if record.get("payment_status") != "결제 확인":
            continue
        row = record["row"]
        number = record.get("property_number")
        if (
            not isinstance(number, str)
            or not re.fullmatch(r"\d{4}-\d{4}-\d{6}", number)
            or counts[number] != 1
        ):
            unresolved.append((row, number, "고유번호 누락·중복 또는 형식 불일치"))
            continue

        path = core.HISTORY / f"{number}.json"
        try:
            data = core.read_json(path) if path.exists() else None
        except (OSError, ValueError):
            unresolved.append((row, number, "인쇄 이력을 읽지 못했습니다"))
            continue
        if data is not None and (
            not isinstance(data, dict) or not linked(data, record, core.FINGERPRINT)
        ):
            unresolved.append((row, number, "인쇄 이력 연결 불일치"))
            continue
        payment = date_only(record.get("site_payment_time"))

        if number in items:
            item = items[number]
            if (
                not record.get("paid_site_address")
                or core.address_key(record["paid_site_address"])
                != core.address_key(item["address"])
                or not record.get("site_payment_time")
                or core.compact(record["site_payment_time"]) != core.compact(item["payment"])
                or item["kind"] != "발급"
                or core.compact(item["remaining"]) != "1/1통"
            ):
                unresolved.append((row, number, "주소·결제일시·발급 가능 상태 불일치"))
                continue

            remaining.append(row)
            if data is None or (
                data.get("status") == "목록 대조 후 미인쇄"
                and reprint_ready(data, item) and not data.get("results_missing")
            ):
                continue

            support.backup(path)
            updated = dict(
                data,
                status="목록 대조 후 미인쇄",
                results_reprint=item,
                site_print_status="발급-미인쇄",
                site_print_checked_at=core.now(),
                updated_at=core.now(),
            )
            updated.pop("results_missing", None)
            core.save_json(path, updated)
            continue

        if data and not reprint_ready(data) and (
            data.get("paper_confirmed_at")
            or data.get("status") in {support.DONE, support.MANUAL_DONE, support.PAPER_ONLY}
        ):
            continue
        if payment is None or not first <= payment <= last:
            unresolved.append((row, number, "결제일 미확인 또는 조회 기간 밖"))
            continue

        if data is None:
            data = dict(
                version=1, number=number, excel_row=row,
                fingerprint=core.FINGERPRINT, created_at=core.now(),
            )
        else:
            support.backup(path)

        updated = dict(
            data, status="사이트 목록 부재·종이 출력 미확인",
            results_missing=True, updated_at=core.now(),
        )
        for key in (
            "results_reprint", "paper_confirmed_at", "site_print_status",
            "site_processing_verified", "batch_site_remaining",
        ):
            updated.pop(key, None)
        core.save_json(path, updated)
        absent.append((path, updated))

    return remaining, absent, unresolved


def audit():
    import iros_print_range as printing
    import iros_print_support as support

    core = printing.core
    selected = printing.choose_excel()
    if not selected:
        return
    printing.workbook_session.bind_print(core, selected)

    with core.STORE.locked():
        ledger = core.read_json(core.ROOT / "iros_records" / f"{core.FINGERPRINT}.json")
        core.require(ledger.get("fingerprint") == core.FINGERPRINT, "명단 식별값 불일치")

        with printing.sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(
                "http://127.0.0.1:9222", timeout=10000
            )
            frame = printing.print_loading_fix.open_frame(
                browser, printing.prepare_issue_frame, core, None
            )
            events = []

            def on_dialog(dialog):
                events.append("브라우저 알림")
                dialog.dismiss()

            def on_popup(popup):
                events.append("새 창")

            frame.page.on("dialog", on_dialog)
            frame.page.on("popup", on_popup)
            try:
                pages = printing.Pages(frame, events)
                _, initial = pages.read()
                total = initial["total"]
                first = pages.go(1, total) if total else initial
                items = pages.scan(total)
                core.require(len(items) == total, "전체 목록 대조가 끝나지 않았습니다.")

                if total:
                    ordered = list(items.items())
                    last_page = (total + 9) // 10
                    last = pages.go(last_page, total)
                    verified_first = pages.go(1, total)
                    core.require(
                        list(first["items"].items()) == ordered[:10]
                        and list(verified_first["items"].items()) == ordered[:10]
                        and list(last["items"].items()) == ordered[(last_page - 1) * 10:],
                        "전체 스캔 중 목록 경계가 변경됐습니다.",
                    )

                current_page, current = pages.read()
                core.require(
                    current_page == 1 and current["total"] == total and not events
                    and not core.STORE.stop_requested(),
                    "전체 목록을 안정적으로 확인하지 못했습니다.",
                )
                remaining, absent, unresolved = record_results(
                    core, support, ledger, items, pages.dates
                )
            except (Exception, KeyboardInterrupt) as error:
                support.diagnose(frame, "results_audit", error)
                raise
            finally:
                frame.page.remove_listener("dialog", on_dialog)
                frame.page.remove_listener("popup", on_popup)

        print(
            f"사이트 전체 {total}건 / 미인쇄 {len(remaining)}건 "
            f"/ 종이 확인 대상 {len(absent)}건"
        )
        for row, number, reason in unresolved:
            print(f"{row}행 | {number or '-'} | {reason}")

        if absent:
            support.confirm_paper(absent)
            for path, _ in absent:
                state = core.read_json(path)
                if not state.get("paper_confirmed_at"):
                    print(f"{state['excel_row']}행 | {state['number']} | 중단/오류 등 확인필요")


def replace(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"수정 위치 확인 실패. {old.strip().splitlines()[0]}")
    return source.replace(old, new, 1)


def patch_app(source):
    source = replace(
        source, '    "미발급 목록 이동·결제 결과 대조",',
        '    "미열람·미발급 목록 대조",',
    )
    source = replace(
        source, "                '6': recover,", "                '6': results_audit_menu,"
    )
    source = replace(
        source, "def main():",
        '''def results_audit_menu():
    from iros_results_audit import audit

    print("1. 미열람·미발급 목록 대조")
    print("2. 미발급 목록 이동·결제 결과 대조")
    choice = input("번호 [기본 1, 0은 돌아가기]: ").strip() or "1"
    if choice == "1":
        audit()
    elif choice == "2":
        recover()
    elif choice != "0":
        print("메뉴 번호를 확인하세요.")


def main():''',
    )
    return replace(
        source, '            status = history.get("status")',
        '''            if isinstance(history.get("results_reprint"), dict):
                unprinted.append(row)
                continue

            status = history.get("status")''',
    )


def patch_range(source):
    source = replace(
        source, "def plan(ledger, start, end, batch=None):",
        "from iros_results_audit import may_start, reprint_ready\n\n\n"
        "def plan(ledger, start, end, batch=None):",
    )
    source = replace(
        source, "            if auto.retry_prepared(number, record):",
        "            if reprint_ready(history) or auto.retry_prepared(number, record):",
    )
    return replace(
        source, 'core.require(not (core.HISTORY / f"{number}.json").exists()',
        'core.require(may_start(number, record, item)',
    )


def patch_support(source):
    source = replace(
        source, '        or data.get("paper_confirmed_at")',
        '        or isinstance(data.get("results_reprint"), dict)\n'
        '        or data.get("paper_confirmed_at")',
    )
    source = replace(
        source, '    if data.get("status") == SITE_DONE or data.get("mouse_click_attempts"):',
        '    if data.get("results_missing") or data.get("status") == SITE_DONE or data.get("mouse_click_attempts"):',
    )
    return replace(
        source, '        if data.get("status") not in {DONE, MANUAL_DONE, SITE_DONE}:',
        '''        if data.get("results_missing") or isinstance(data.get("results_reprint"), dict):
            observed_candidates.pop(path, None)
            continue
        if data.get("status") not in {DONE, MANUAL_DONE, SITE_DONE}:''',
    )


def patch_one(source):
    start = source.index("def reserve(")
    end = source.index("\ndef ", start + 1)
    body = replace(
        source[start:end], '    try:\n        with path.open("x", encoding="utf-8") as file:',
        '''    from iros_results_audit import reserve_reconciled

    if reserve_reconciled(path, record, before, data):
        return path, data

    try:
        with path.open("x", encoding="utf-8") as file:''',
    )
    return source[:start] + body + source[end:]


def patch_auto(source):
    start = source.index("def validate_target(")
    end = source.index("\ndef ", start + 1)
    body = replace(
        source[start:end],
        '''    else:
        core.require(
            not (core.HISTORY / f"{number}.json").exists(),''',
        '''    else:
        from iros_results_audit import may_start

        core.require(
            may_start(number, record, item),''',
    )
    return source[:start] + body + source[end:]


def install():
    patches = {
        "iros_app.py": patch_app,
        "iros_print_range.py": patch_range,
        "iros_print_support.py": patch_support,
        "iros_print_one.py": patch_one,
        "iros_auto_recovery.py": patch_auto,
    }
    folder = Path(__file__).resolve().parent
    originals = {}
    updates = {}

    for name, patch in patches.items():
        path = folder / name
        raw = path.read_bytes()
        source = raw.decode("utf-8-sig")
        newline = "\r\n" if "\r\n" in source else "\n"
        encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
        try:
            updated = patch(source.replace("\r\n", "\n")).replace("\n", newline)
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
        staged = Path(scratch)
        for path, raw in updates.items():
            (staged / path.name).write_bytes(raw)
        if any(path.read_bytes() != raw for path, raw in originals.items()):
            raise ValueError("설치 중 원본 파일이 변경됐습니다.")

        written = []
        try:
            for path in updates:
                (staged / path.name).replace(path)
                written.append(path)
        except OSError:
            for path in reversed(written):
                restore = staged / path.name
                restore.write_bytes(originals[path])
                restore.replace(path)
            raise

    print(f"6번 미열람·미발급 목록 대조 적용 완료. 원본 백업 {backup}")


if __name__ == "__main__":
    try:
        install()
    except (OSError, ValueError) as error:
        raise SystemExit(f"설치 중단. {error}") from error
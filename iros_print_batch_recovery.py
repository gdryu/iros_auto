import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory


class PrintBatch:
    def __init__(self, core, program):
        self.core = core
        self.program = program
        self.record = None
        self.paper_range = None
        self.attempted_rows = set()
        self.errors = set()
        self.deferred = {}
        self.recoveries = 0
        self.last_error = None
        self.consecutive_errors = 0

    def note(self, error):
        if isinstance(error, KeyboardInterrupt):
            return
        row = self.record["row"] if self.record else 0
        number = self.record["property_number"] if self.record else "-"
        message = " ".join(str(error).split()).replace("|", "/")
        if any(word in message for word in ("네트워크 장애", "시스템 접속 상태")):
            message = "네트워크 접속 오류"
        self.errors.add((message or type(error).__name__, row, number))

    def record_error(self, error, popup=None, *, navigation=False, check_limit=True):
        if popup is None:
            title = type(error).__name__
            message = str(error)
        else:
            import iros_auto_recovery as auto

            title = popup.window_text().strip()
            message = auto.matched_error_text(popup)

        key = (navigation, title.casefold(), "".join(message.split()).casefold())
        self.consecutive_errors = self.consecutive_errors + 1 if key == self.last_error else 1
        self.last_error = key
        print(f"같은 오류 연속 발생 {self.consecutive_errors}/3")
        if check_limit:
            self.check_error_limit(message)
        return message

    def check_error_limit(self, message):
        self.core.require(
            self.consecutive_errors < 3,
            f"같은 오류가 3회 연속 발생했습니다. {message}",
        )

    def clear_navigation_error(self):
        if self.last_error and self.last_error[0]:
            self.last_error = None
            self.consecutive_errors = 0

    def consume_process_recovery(self):
        self.check_error_limit("잔여 ePageSafer 인쇄창")
        self.consume()

    def consume(self):
        self.recoveries += 1
        print(f"자동 복구 누적 {self.recoveries}회")

    def defer(self, record, reason):
        self.deferred[record["row"]] = (record["property_number"], reason)
        print(f"엑셀 {record['row']}행 / {record['property_number']}: {reason}")

    def print_target(self, pages, before, record, inspect, reconnect):
        import iros_auto_recovery as auto
        import iros_print_loading_fix as loading
        import iros_print_support as support

        core = self.core
        program = self.program
        frame = pages.frame
        events = pages.events
        number = record["property_number"]
        self.attempted_rows.add(record["row"])
        retry = auto.retry_prepared(number, record)

        if retry:
            self.consume()
            reconnect(before)
            _, journal = auto.history(number, record)
            core.require(
                journal.get("retry_before") == before,
                "재출력 준비 기록과 현재 페이지가 다릅니다.",
            )

        while True:
            try:
                result = program._print_target(
                    frame, number, before["items"][number], before, record, events,
                    retry=retry,
                )
            except Exception as error:
                self.note(error)
                support.diagnose(frame, number, error)
                if not (core.HISTORY / f"{number}.json").is_file():
                    raise

                path, data = auto.history(number, record)
                allowed = {
                    "발급 시도 전 기록",
                    "마우스 출력 시도 전 기록",
                    "마우스 출력 요청 후 결과 확인 필요",
                    "재조회 확인 전 기록",
                    "목록 조회 전 기록",
                }
                core.require(
                    data.get("status") in allowed and data.get("before") == before,
                    "현재 인쇄 시도와 오류 이력을 연결할 수 없습니다.",
                )
                popup = auto.known_error()
                if (
                    popup is None
                    and not loading.retryable(error)
                    and not isinstance(error, auto.KnownMarkAnyError)
                ):
                    recoverable_print_waits = (
                        "출력 후 전체 1건 감소를 확인하지 못했습니다",
                        "60초 안에 인쇄 준비를 확인하지 못했습니다",
                        "인쇄 프로그램 종료·재조회 안내를 확인하지 못했습니다",
                    )
                    if not any(message in str(error) for message in recoverable_print_waits):
                        raise

                auto.event(data, "batch_print_error", message=str(error))
                core.save_json(path, data)
                message = self.record_error(error, popup, check_limit=False)
                if popup is not None:
                    core.require(
                        auto.close_known_markany_error(frame, number, on_process_recovery=self.consume_process_recovery),
                        "인쇄 오류창 정리 실패",
                    )
                else:
                    core.require(
                        not core.native_windows(),
                        "기존 인쇄창 상태를 확인해야 합니다.",
                    )
                self.check_error_limit(message)
                self.consume()

                outcome, snapshot = inspect(before, popup is not None)
                path, data = auto.history(number, record)
                auto.event(data, "site_reconciled", outcome=outcome, after_total=snapshot["total"])
                if outcome == "processed":
                    data.update(
                        status=support.SITE_DONE,
                        after=snapshot,
                        site_processing_verified=True,
                        batch_missing_after_error=True,
                    )
                    core.save_json(path, data)
                    result = snapshot, path, data
                    break

                data.update(site_print_status="발급-미인쇄", site_print_checked_at=core.now())
                core.save_json(path, data)
                if data.get("automatic_reprints", 0) >= auto.MAX_REPRINTS:
                    data.update(batch_site_remaining=True, updated_at=core.now())
                    core.save_json(path, data)
                    self.defer(record, "재출력 후에도 사이트에 남아 있어 미인쇄로 기록")
                    result = snapshot, path, data
                    break

                # 오류 직후 복원한 목록에서 얻은 대조 결과를 사용합니다.
                if not data.get("known_markany_errors"):
                    data["batch_validated_retry"] = True
                    core.save_json(path, data)
                auto.prepare_retry(number, snapshot)
                before = snapshot
                retry = True
                continue
            self.last_error = None
            self.consecutive_errors = 0
            break

        support.pause(frame, events, program.check_running)
        return result

    def finish(self, ledger):
        import iros_print_support as support

        entries = {}
        for record in ledger["records"]:
            row = record["row"]
            if self.paper_range is None:
                if row not in self.attempted_rows:
                    continue
            else:
                start, end = self.paper_range
                if not start <= row <= end:
                    continue
            candidate = support.paper_candidate(record)
            if candidate is not None:
                path, data = candidate
                if not data.get("batch_site_remaining"):
                    entries[path] = data
        if entries or self.errors or self.deferred:
            support.confirm_paper(entries.items(), errors=self.errors, deferred=self.deferred)


def replace(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"코드 위치 확인 실패: {old.strip().splitlines()[0]}")
    return source.replace(old, new, 1)


def patch_range(source):
    source = replace(
        source, "from iros_store import row_ranges",
        "from iros_store import row_ranges\nfrom iros_print_batch_recovery import PrintBatch",
    )
    source = replace(source, "def plan(ledger, start, end):", "def plan(ledger, start, end, batch=None):")
    anchor = '            core.require(\n                history.get("status") in DONE,'
    source = replace(source, anchor, '''            if batch is not None and history.get("status") not in DONE:
                batch.defer(record, "기존 인쇄 결과 미확인으로 이번 출력 보류")
                continue
''' + anchor)
    source = replace(source, '''        if mode == "2":
            support.confirm_saved_paper(ledger)
''', '''        batch = PrintBatch(core, program) if mode == "2" else None
''')
    source = replace(source, '''                        recovered = support.reconcile(
                            Pages(recovery_frame, recovery_events),
                            ledger, start, end)''', '''                        recovery_pages = Pages(recovery_frame, recovery_events)
                        recovery_pages._print_batch = batch
                        recovered = support.reconcile(recovery_pages, ledger, start, end, batch=batch)''')
    source = replace(
        source, '            targets = plan(ledger, start, end)',
        '            targets = plan(ledger, start, end, batch=batch)',
    )
    source = replace(
        source, '                attempted_record = None\n                pages = Pages(frame, events)',
        '                pages = Pages(frame, events)\n                pages._print_batch = batch',
    )
    source = replace(source, '''                def next_head(expected_total):
                    snapshot = pages.go(1, expected_total)
                    core.require(bool(snapshot["items"]), "첫 페이지가 비어 있습니다.")
                    number = next(iter(snapshot["items"]))
                    record = verify_target(number, snapshot["items"][number])
                    return number, record, snapshot''', '''                skipped_head = []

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
                    return number, record, snapshot''')

    begin = source.index("                    def recover(expected):")
    end = source.index("                    finally:\n                        program.refresh_issue_list = original_refresh", begin)
    source = source[:begin] + '''                    def inspect(expected):
                        try:
                            auto.acknowledge_requery(frame, number)
                            original_refresh(frame, events, number)
                            support.pause(frame, events, program.check_running)
                            _, current = pages.read()
                        except Exception as error:
                            if not print_loading_fix.retryable(error):
                                raise
                            batch.note(error)
                            batch.consume()
                            allowed = (expected["total"], expected["total"] - 1)
                            print_loading_fix.restore(pages, allowed, program, core, prepare_issue_frame)
                            _, current = pages.read()

                        direct = support.direct_recovery(
                            pages, page_number, expected, number, current["total"]
                        )
                        core.require(
                            direct is not None,
                            f"{number}: 인쇄 직전 페이지에서 결과를 확인하지 못했습니다.",
                        )
                        return direct

                    def reconnect(expected):
                        print(f"자동 재출력 전 메인 복귀 / 엑셀 {record['row']}행")
                        print_loading_fix.restore(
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
''' + source[end:]
    source = replace(source, '''                for index in range(count):
                    if order == "1":''', '''                for index in range(count):
                    batch.record = None
                    if order == "1":''')
    source = replace(source, '''                        record = targets[index]
                        number = record["property_number"]''', '''                        record = targets[index]
                        batch.record = record
                        number = record["property_number"]''')
    source = replace(source, '''                        number, record, before = next_head(total)
                        page_number = 1
                    pass''', '''                        number, record, before = next_head(total)
                        batch.record = record
                        page_number = len(skipped_head) // 10 + 1''')

    begin = source.index("                    attempted_record = record")
    end = source.index("            finally:\n                program.refresh_issue_list = original_refresh", begin)
    source = source[:begin] + '''                    after, _, history = print_one(page_number, before, record)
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
''' + source[end:]

    begin = source.index("        targets = []", source.index("def main():"))
    end = source.index('\nif __name__ == "__main__":', begin)
    block = "".join(
        "    " + line if line.strip() else line
        for line in source[begin:end].splitlines(keepends=True)
    )
    return source[:begin] + "        try:\n" + block + '''        except (Exception, KeyboardInterrupt) as error:
            if batch is not None:
                batch.note(error)
            raise
        finally:
            if batch is not None:
                try:
                    batch.finish(ledger)
                except (Exception, KeyboardInterrupt) as error:
                    print(f"종이 확인 중단 / 미확인 이력 보존: {error}")

''' + source[end:]


def patch_support(source):
    source = replace(
        source, "def confirm_paper(entries):",
        "def confirm_paper(entries, errors=(), deferred=None):",
    )
    source = replace(source, '''    if not entries:
        return
    entries = sorted''', '''    entries = sorted''')
    source = replace(source, '''        print(f"{index} | {data['excel_row']} | {data['number']} | {site}")

    while True:''', '''        if data.get("batch_missing_after_error"):
            site = "미확인 (오류발생)"
        elif data.get("known_markany_errors") or any(
            event.get("event") == "batch_print_error" for event in data.get("recovery_log", [])
        ):
            site += " (오류발생)"
        print(f"{index} | {data['excel_row']} | {data['number']} | {site}")

    if errors:
        print("오류종류 | 오류 발생 행 번호 | 오류 발생 부동산 고유번호")
        for kind, row, number in sorted(errors):
            print(f"{kind} | {str(row) + '행' if row else '-'} | {number}")
    if deferred:
        print("출력 보류 행:", ", ".join(str(row) for row in sorted(deferred)))
    if not entries:
        return

    while True:''')
    source = replace(
        source, "def reconcile(pages, ledger, start, end):",
        "def reconcile(pages, ledger, start, end, batch=None):",
    )
    source = replace(source, '''            if not auto.retry_prepared(number, record):
                target_page = positions[number]''', '''            if batch is not None and data.get("automatic_reprints", 0) >= auto.MAX_REPRINTS:
                continue
            if not auto.retry_prepared(number, record):
                target_page = positions[number]''')
    source = replace(source, '''        if data.get("mouse_click_attempts"):
            answer = input(''', '''        if data.get("mouse_click_attempts"):
            if batch is not None:
                continue
            answer = input(''')
    return replace(
        source, "    confirm_paper([(path, data) for _, path, data in confirmed])",
        "    if batch is None:\n        confirm_paper([(path, data) for _, path, data in confirmed])",
    )


def patch_auto(source):
    source = replace(source, '''        data.get("known_markany_errors", 0) > 0,
        "확인된 동일 오류 기록이 없습니다.",''', '''        data.get("known_markany_errors", 0) > 0 or data.get("batch_validated_retry") is True,
        "확인된 인쇄 오류 기록이 없습니다.",''')
    return replace(
        source, '    data.pop("retry_before", None)',
        '    data.pop("retry_before", None)\n'
        '    data.pop("batch_site_remaining", None)\n'
        '    data.pop("batch_missing_after_error", None)\n'
        '    data.pop("batch_validated_retry", None)',
    )


def patch_loading(source):
    source = replace(
        source, '        snapshot["total"] == total,\n        "복구 후 전체 건수가',
        '        snapshot["total"] in (total if isinstance(total, tuple) else (total,)),\n'
        '        "복구 후 전체 건수가',
    )
    source = replace(source, '''            if attempt:
                print(''', '''            if attempt:
                batch = getattr(pages, "_print_batch", None)
                if batch is not None:
                    batch.consume()
                print(''')
    return replace(source, '''            if not retryable(error):
                raise

            active''', '''            if not retryable(error):
                raise
            batch = getattr(pages, "_print_batch", None)
            if batch is not None:
                batch.note(error)

            active''')


def install(folder):
    patches = {
        "iros_print_range.py": patch_range,
        "iros_print_support.py": patch_support,
        "iros_auto_recovery.py": patch_auto,
        "iros_print_loading_fix.py": patch_loading,
    }
    originals = {}
    updates = {}
    for name, patch in patches.items():
        path = folder / name
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
        try:
            updates[path] = patch(text).encode("utf-8")
            compile(updates[path], str(path), "exec")
        except (ValueError, SyntaxError) as error:
            raise ValueError(f"{name} / {error}") from error
        originals[path] = raw

    backup = folder / "print_navigation_backups" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup.mkdir(parents=True)
    for path, raw in originals.items():
        (backup / path.name).write_bytes(raw)

    with TemporaryDirectory(dir=folder) as scratch:
        staging = Path(scratch)
        for path, raw in updates.items():
            (staging / path.name).write_bytes(raw)
        if any(path.read_bytes() != raw for path, raw in originals.items()):
            raise ValueError("설치 중 원본이 변경됐습니다.")

        written = []
        try:
            for path in updates:
                (staging / path.name).replace(path)
                written.append(path)
        except OSError:
            for path in reversed(written):
                saved = staging / path.name
                saved.write_bytes(originals[path])
                saved.replace(path)
            raise

    print(f"일괄 인쇄 복구 적용 완료. 원본 백업 {backup}")


if __name__ == "__main__":
    try:
        if sys.argv[1:] != ["--install"]:
            raise ValueError("--install 옵션으로 실행하세요.")
        install(Path(__file__).resolve().parent)
    except (OSError, ValueError) as error:
        raise SystemExit(f"설치 중단. {error}") from error
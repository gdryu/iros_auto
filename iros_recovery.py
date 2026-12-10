"""복구 실행창. 기존 프로그램 파일과 같은 폴더에 둡니다."""

import builtins
import re
import time
import uuid
from datetime import datetime
from urllib.parse import urlsplit

import iros_app as app
import iros_session_recovery as session_recovery
import iros_search_retry as search_retry
from iros_browser import Site, TIMEOUT
import iros_notice_recovery as notice_recovery
import iros_missing_registration_fix as missing_registration_fix
import iros_workbook_session as workbook_session
from iros_store import (
    StopWork,
    require,
    read_json,
    save_json,
    now,
)
from playwright.sync_api import (
    sync_playwright,
    TimeoutError as PWTimeout,
)


class RecoveryTimeout(StopWork):
    pass


def records():
    # 실행 중에는 처음 선택한 엑셀의 기록만 대조합니다.
    selection = getattr(
        app,
        "_recovery_selected_excel",
        None,
    )

    if selection is None:
        print(
            "\n복구·대조할 실제 주소목록 엑셀을 선택하세요."
        )

        selected = app.choose_excel()

        require(
            bool(selected),
            "엑셀 선택을 취소했습니다.",
        )

        ledger_path, ledger = app.STORE.load_excel(selected)

        selection = {
            "excel": str(selected),
            "ledger_path": ledger_path,
            "fingerprint": ledger["fingerprint"],
        }

        app._recovery_selected_excel = selection

        print("대조 대상:", selection["excel"])
        print("예전 다른 엑셀의 기록은 대조에서 제외합니다.")

    path = selection["ledger_path"]

    # 아직 기록이 없는 새 엑셀입니다.
    if not path.exists():
        return []

    ledger = read_json(path)

    require(
        ledger.get("fingerprint") == selection["fingerprint"],
        "선택한 엑셀과 기록 파일이 다릅니다.",
    )

    result = []

    for record in ledger.get("records", []):
        if record.get("status") == "등록 진행 중" or (
            record.get("status") == "등록 확인"
            and record.get("payment_status") != "결제 확인"
        ):
            result.append((path, ledger, record))

    return result

def check_item(record, item):
    require(
        record.get("payment_status") != "결제 확인",
        "등록 상태와 결제 상태가 충돌합니다.",
    )

    require(
        item["purpose"] == "발급"
        and item["quantity"] == 1
        and item["fee"] == 1000
        and item["record_type"] == "말소사항포함(전부)"
        and item["privacy"] == "미공개",
        "목록의 발급 설정이 다릅니다.",
    )

    app.verify_original_address(
        record["address"],
        item["address"],
    )


def check_snapshot(items):
    current = records()
    owners = {}

    for path, ledger, record in current:
        number = record.get("property_number")

        require(
            number and number not in owners,
            "결제 전 기록의 고유번호가 없거나 중복됩니다.",
        )

        owners[number] = record

    require(
        len(items) <= 10,
        "결제대상이 10건을 초과했습니다. "
        "자동 결제하지 않습니다.",
    )

    seen = set()

    for item in items:
        number = item["number"]

        require(
            number not in seen and number in owners,
            "기록에 없거나 중복된 결제대상이 있습니다. "
            "자동 복구하지 않습니다.",
        )

        seen.add(number)
        check_item(owners[number], item)

    expected = {
        number
        for number, record in owners.items()
        if record["status"] == "등록 확인"
    }

    return expected <= seen


_old_basket = Site.basket
_active = None


def track(name, method):
    def wrapped(self, *args, **kwargs):
        workbook_session.check_active()
        if _active is not None:
            journal, state = _active

            state.update(
                stage=name,
                updated_at=now(),
            )

            if name == "등록":
                record = args[3]

                state.update(
                    row=record["row"],
                    property_number=args[5],
                )

            save_json(journal, state)

        result = method(self, *args, **kwargs)
        session_recovery.note_registered_progress(name, args, _active)
        return result

    return wrapped


def stable_basket(self):
    deadline = time.monotonic() + 60
    previous = None
    repeats = 0
    last_items = []

    while time.monotonic() < deadline:
        self.guard()
        items = _old_basket(self)
        last_items = items

        if check_snapshot(items):
            repeats = repeats + 1 if items == previous else 1

            if repeats >= 3:
                return items
        else:
            repeats = 0

        previous = items
        self.page.wait_for_timeout(500)

    # 타임아웃 원인을 읽기만 해서 표시합니다.
    current = records()
    actual = {
        item["number"]
        for item in last_items
    }

    print("\n=== 목록·기록 불일치 진단 ===")
    print("사이트에서 읽은 결제대상:", len(last_items), "건")

    confirmed = [
        (path, record)
        for path, ledger, record in current
        if record["status"] == "등록 확인"
    ]

    print("기록상 등록 확인·결제 전:", len(confirmed), "건")

    missing = [
        (path, record)
        for path, record in confirmed
        if record.get("property_number") not in actual
    ]

    print("\n기록에는 있지만 사이트 목록에서 못 찾은 항목:")

    if not missing:
        print("없음")

    for path, record in missing:
        print(
            f"엑셀 {record['row']}행 / "
            f"고유번호 {record.get('property_number')} / "
            f"기록 파일 {path.name}"
        )

    print("\n사이트 목록에서 읽은 항목:")

    for item in last_items:
        matches = [
            record
            for path, ledger, record in current
            if record.get("property_number") == item["number"]
        ]

        rows = [
            record["row"]
            for record in matches
        ]

        print(
            f"고유번호 {item['number']} / "
            f"연결된 엑셀 행 {rows}"
        )

    print("\n조회만 했습니다. 기록을 수정하지 않았습니다.")

    raise RecoveryTimeout(
        "목록·기록 불일치로 중단했습니다. "
        "위 진단 결과를 확인하세요."
    )
def typed_click(self, locator, label, allowed_after=None):
    workbook_session.check_active()
    self.guard()

    locator.wait_for(
        state="visible",
        timeout=TIMEOUT,
    )

    require(
        locator.count() == 1 and locator.is_enabled(),
        f"{label}: 사용할 수 없는 요소입니다.",
    )

    if label == "부동산 열람·발급":
        locator.focus(timeout=TIMEOUT)

        require(
            locator.is_visible() and locator.is_enabled(),
            "메뉴 표시 상태가 바뀌었습니다.",
        )

        locator.press("Enter", timeout=TIMEOUT)
    else:
        locator.click(timeout=TIMEOUT)

    self.guard(allowed=allowed_after)


def is_timeout(error):
    # 승인 후 완료창 정리 실패: 재결제 없이 결과 대조
    # 화면 인식 실패도 기존 기록 대조 복구로 연결
    if isinstance(error, StopWork) and str(error) == '간편검색·결제대상·미발급 목록 중 한 화면을 열어주세요.':
        return True
    if isinstance(error, StopWork) and any(
        message in str(error) for message in (
            '결제는 승인됐지만 완료창 닫기 결과가 불확실합니다.',
            '결제 후 완료창 닫기 또는 신청결과 이동을 확인하지 못했습니다.',
            '승인 완료창의 확인 버튼을 사용할 수 없습니다.',
        )
    ):
        return True
    if isinstance(error, (PWTimeout, RecoveryTimeout)):
        return True

    return isinstance(error, StopWork) and any(
        text in str(error)
        for text in (
            "화면 전환 대기 시간 초과",
            "선불전자지급수단 탭 확인 실패",
            "결제 요청 결과 불확실",
            "결제 완료 안내를 확인하지 못했습니다",
            "결제한 묶음 전체를 미발급 목록에서 찾지 못했습니다",
            "실제 결제대상 표에서 등록 결과를 확인하지 못했습니다",
        )
    )


def reconcile(site, test=False):
    return missing_registration_fix.reconcile(_reconcile_without_missing_retry, site, test=test)

def _reconcile_without_missing_retry(site, test=False):
    items = site.basket()

    require(
        check_snapshot(items),
        "등록 확인 기록과 실제 목록이 다릅니다.",
    )

    by_number = {
        item["number"]: item
        for item in items
    }

    documents = {}
    changes = []

    for path, ledger, record in records():
        if path not in documents:
            documents[path] = ledger

        ledger = documents[path]

        record = next(
            r
            for r in ledger["records"]
            if r["row"] == record["row"]
        )

        if record["status"] != "등록 진행 중":
            continue

        item = by_number.get(record.get("property_number"))

        require(
            item is not None,
            f"{record['row']}행 등록 결과가 불확실합니다. "
            "목록에 없다는 이유만으로 재등록하지 않습니다.",
        )

        check_item(record, item)
        changes.append((record, item))

    require(
        site.basket() == items,
        "대조 중 결제대상목록이 변경되었습니다.",
    )

    for path, ledger in documents.items():
        require(
            read_json(path) == ledger,
            "대조 중 기록이 변경되었습니다.",
        )

    if not test:
        for record, item in changes:
            record.setdefault(
                "registration_checks", []
            ).append(
                {
                    "checked_at": now(),
                    "previous_status": record["status"],
                    "method": "새로고침 후 실제 목록 전체 대조",
                    "evidence": dict(item),
                }
            )

            record.update(
                status="등록 확인",
                registered_site_address=item["address"],
                updated_at=now(),
            )

        for path, ledger in documents.items():
            save_json(path, ledger)

    label = "복구 예정" if test else "등록 복구"

    print(
        f"목록 전체 대조 완료: {len(items)}건 / "
        f"{label} {len(changes)}건"
    )


def fresh_page(browser):
    return notice_recovery.fresh_page(browser)


def recover_state(test=False, refresh=True):
    with app.STORE.locked():
        if not test:
            app.STORE.replay_confirmed()

        with sync_playwright() as p:
            browser = app.connect_browser(p); notice_recovery.handle_browser(browser, recovering=True)
            if not test:
                search_retry.clear_initial_notice(browser)

            if refresh:
                fresh_page(browser)

            unresolved = app.STORE.unresolved()

            if unresolved:
                require(
                    not test,
                    "미확인 결제가 있습니다. "
                    "테스트에서는 기록을 바꾸지 않습니다.",
                )

                require(
                    len(unresolved) == 1
                    and unresolved[0][1].get("version") == 2,
                    "미확인 결제가 여러 건이거나 예전 형식입니다. "
                    "메뉴 6·7에서 확인하세요.",
                )

                path, batch = unresolved[0]

                app.navigate_site(browser, "results")
                site = Site(browser)

                # 결제를 다시 요청하지 않고 승인 내역만 확인합니다.
                evidence = site.issue_evidence(batch)

                created = datetime.fromisoformat(
                    batch["created_at"]
                )
                floor = created.strftime("%Y%m%d%H%M")

                for item in evidence.values():
                    digits = re.sub(
                        r"\D",
                        "",
                        item["payment_time"],
                    )

                    require(
                        len(digits) >= 12
                        and digits[:12] >= floor,
                        "결제 시도 이후의 승인 내역인지 "
                        "확인하지 못했습니다. "
                        "재결제하지 않습니다.",
                    )

                require(
                    read_json(path) == batch,
                    "대조 중 결제 기록이 변경되었습니다.",
                )

                app.STORE.finish_batch(
                    path,
                    batch,
                    evidence,
                )

                print(
                    "미발급 목록 대조로 "
                    "결제 완료 기록을 복구했습니다."
                )

            app.navigate_site(browser, "search")

            site = Site(browser)
            site.ensure_basket()

            reconcile(site, test=test)


class Inputs:
    def __init__(self):
        self.values = {}
        self.approved = False
        self.excel = None
        self.original_choose = app.choose_excel
        self.original_ask = app.ask_key

    def input(self, prompt=""):
        for key in (
            "시작 행",
            "마지막 행",
            "모드 [",
            "검색 최소 간격",
        ):
            if key not in prompt:
                continue

            if key not in self.values:
                value = builtins.input(prompt)

                if not value.strip():
                    match = re.search(
                        r"기본\s+([^\]]+)",
                        prompt,
                    )

                    require(
                        match is not None,
                        "기본 입력값을 확인하지 못했습니다.",
                    )

                    value = match.group(1)

                self.values[key] = value
            else:
                print(
                    prompt
                    + self.values[key]
                    + " (기존 설정 유지)"
                )

            return self.values[key]

        return builtins.input(prompt)

    def choose(self):
        return workbook_session.session_choose(self)

    def ask(self, message, *args, **kwargs):
        if message == "위 범위와 방식으로 시작할까요?":
            if self.approved:
                print("처음 승인한 범위·모드로 이어갑니다.")
                return "승인"

            answer = self.original_ask(
                message,
                *args,
                **kwargs,
            )

            self.approved = answer == "승인"
            return answer

        return self.original_ask(
            message,
            *args,
            **kwargs,
        )


def print_unissued_work_report(session):
    from pathlib import Path

    selection = getattr(app, "_recovery_selected_excel", None)
    require(isinstance(selection, dict) and session.excel,
            "작업 엑셀 선택 정보를 확인하지 못했습니다.")
    require(Path(selection["excel"]).resolve() == Path(session.excel).resolve(),
            "작업 엑셀과 대조 대상 엑셀이 다릅니다.")
    start = int(session.values["시작 행"])
    end = int(session.values["마지막 행"])
    require(1 <= start <= end, "요약할 행 범위를 확인하지 못했습니다.")
    ledger = read_json(selection["ledger_path"])
    require(ledger.get("fingerprint") == selection["fingerprint"],
            "작업 기록의 엑셀 식별값이 다릅니다.")
    reasons = {
        "해당 주소 없음": "검색 결과 없음",
        "온라인 발급 불가": "등기명의인 500명 초과·등기소 방문 필요",
    }
    rows = [
        record for record in ledger["records"]
        if start <= record["row"] <= end
        and record.get("status") in reasons
        and record.get("payment_status") != "결제 확인"
    ]
    print(f"\n[발급불가 목록: {start}~{end}행 / {len(rows)}건]")
    if not rows:
        print("해당 범위에 기록된 검색 결과 없음·온라인 발급 불가 건이 없습니다.")
        return
    print("행번호 | 주소 | 발급불가 사유")
    for record in sorted(rows, key=lambda item: item["row"]):
        address = " ".join(str(record["address"]).split()).replace("|", "／")
        reason = " ".join(str(
            record.get("reason") or reasons[record["status"]]
        ).split()).replace("|", "／")
        print(f"{record['row']} | {address} | {reason}")



def run_work():
    global _active

    class SessionNotice(StopWork):
        pass

    notices = {
        "해당화면은로그인이필요한화면입니다.": "로그인 필요 안내",
        "실명확인을하셔야만열람·발급이가능합니다.": "실명확인 필요 안내",
    }

    def check_messages(messages):
        if len(messages) != 1:
            return

        text = "".join(messages[0].inner_text().split())
        label = notices.get(text)

        if label:
            raise SessionNotice(label)

    original_guard = Site.guard
    original_navigate = app.navigate_site

    def recovery_guard(site, allowed=None):
        notice_recovery.handle_site(site, allowed)
        if not site.unexpected:
            check_messages(site.messages())

        return original_guard(site, allowed=allowed)

    def check_browser_notice(browser):
        notice_recovery.handle_browser(browser)
        pages = [
            page
            for context in browser.contexts
            for page in context.pages
            if not page.is_closed()
            and urlsplit(page.url).hostname
            in ("www.iros.go.kr", "iros.go.kr")
        ]

        if len(pages) != 1:
            return

        messages = []

        for frame in pages[0].frames:
            if urlsplit(frame.url).hostname not in (
                "www.iros.go.kr",
                "iros.go.kr",
            ):
                continue

            messages.extend(
                el
                for el in frame.locator(
                    '[id$="_wframe_txt_content"]'
                ).all()
                if el.is_visible()
            )

        check_messages(messages)

    def recovery_navigate(browser, destination):
        check_browser_notice(browser)

        try:
            result = original_navigate(browser, destination)

        except StopWork:
            check_browser_notice(browser)
            raise

        check_browser_notice(browser)
        return result

    session = Inputs()
    worker = app._run_work_without_registration_recovery
    old_input = app.__dict__.get("input")

    journal = (
        app.DATA_ROOT
        / "iros_recovery"
        / (uuid.uuid4().hex + ".json")
    )

    state = {
        "started_at": now(),
        "status": "시작",
        "recoveries": 0,
    }

    _active = (journal, state)

    property_types = {
        "1": "전체",
        "2": "집합건물",
        "3": "토지",
        "4": "건물",
    }

    original_search = Site.search

    def ask_with_property(message, *args, **kwargs):
        if message == "위 범위와 방식으로 시작할까요?":
            if "부동산 구분" not in session.values:
                print("\n검색 부동산 구분")
                print(
                    "1. 전체 / 2. 집합건물 / "
                    "3. 토지 / 4. 건물"
                )

                choice = (
                    builtins.input(
                        "부동산 구분 [기본 1]: "
                    ).strip()
                    or "1"
                )

                require(
                    choice in property_types,
                    "부동산 구분은 1~4로 선택하세요.",
                )

                session.values["부동산 구분"] = choice

            category = property_types[
                session.values["부동산 구분"]
            ]

            print(
                f"검색 부동산 구분: {category} "
                "(복구 후에도 유지)"
            )

            state["property_type"] = category
            save_json(journal, state)

        return session.ask(message, *args, **kwargs)

    def selected_search(site, address, gap):
        choice = session.values.get("부동산 구분")

        require(
            choice in property_types,
            "승인한 부동산 구분이 없습니다. 검색하지 않습니다.",
        )

        category = property_types[choice]
        site.guard()

        radios = [
            radio
            for radio in site.frame.get_by_role(
                "radio",
                name=category,
                exact=True,
            ).all()
            if radio.is_visible()
        ]

        require(
            len(radios) == 1,
            f"'{category}' 부동산 구분을 한 개로 "
            "찾지 못했습니다. 검색하지 않습니다.",
        )

        radio = radios[0]

        require(
            radio.is_enabled(),
            f"'{category}' 부동산 구분을 선택할 수 없습니다.",
        )

        if not radio.is_checked():
            identifier = radio.get_attribute("id")

            require(
                identifier,
                "부동산 구분 입력 ID를 확인하지 못했습니다.",
            )

            labels = [
                label
                for label in site.frame.locator("label").all()
                if label.get_attribute("for") == identifier
                and label.is_visible()
                and label.inner_text().strip() == category
            ]

            require(
                len(labels) == 1,
                f"'{category}' 입력에 연결된 선택 글자를 "
                "한 개로 찾지 못했습니다. 검색하지 않습니다.",
            )

            # 라디오 원 대신 연결된 선택 글자를 정상 클릭합니다.
            # 강제 클릭이나 자바스크립트 클릭은 사용하지 않습니다.
            labels[0].click(timeout=5000)

        site.guard()

        require(
            radio.is_checked(),
            f"'{category}' 부동산 구분 적용 확인 실패",
        )

        print(f"검색 부동산 구분 확인: {category}")

        number = original_search(site, address, gap)

        require(
            radio.is_checked(),
            "검색 도중 부동산 구분이 바뀌었습니다. "
            "등록하지 않습니다.",
        )

        if number is not None and category != "전체":
            boxes = site.frame.locator(
                'input[name="G_mf_wfm_potal_main_wfm_content_'
                'grd_smpl_srch_rslt___checkbox_chk_sel"]'
            )

            require(
                boxes.count() == 1
                and boxes.is_visible()
                and boxes.is_checked(),
                "검색 결과의 선택 행 확인 실패. "
                "등록하지 않습니다.",
            )

            row = boxes.locator(
                "xpath=ancestor::tr[1]"
            )

            numbers = re.findall(
                r"\b\d{4}-\d{4}-\d{6}\b",
                row.inner_text(),
            )

            require(
                numbers == [number],
                "구분 검증 중 검색 결과 고유번호가 바뀌었습니다.",
            )

            types = [
                cell.inner_text().strip()
                for cell in row.locator("td").all()
                if cell.is_visible()
                and cell.inner_text().strip()
                in ("집합건물", "토지", "건물")
            ]

            require(
                types == [category],
                f"선택 구분 '{category}'과 검색 결과 구분이 "
                "다릅니다. 등록하지 않습니다.",
            )

        return number

    try:
        app.input = session.input
        app.choose_excel = session.choose
        app.ask_key = ask_with_property

        Site.search = search_retry.wrap(selected_search)
        Site.guard = recovery_guard
        app.navigate_site = recovery_navigate

        checked = False
        refresh = True

        while True:
            try:
                if state["recoveries"]:
                    require(
                        not app.STORE.stop_requested(),
                        "중단 요청으로 재개하지 않습니다.",
                    )

                if not checked:
                    recover_state(refresh=refresh)
                    checked = True

                require(
                    not app.STORE.stop_requested(),
                    "중단 요청으로 재개하지 않습니다.",
                )

                # 같은 세션에서 최초 입력과 부동산 구분을 유지합니다.
                # 처리 여부는 원래 작업 함수가 최신 기록으로 판단합니다.
                worker()

                if session.approved and not app.STORE.stop_requested():
                    try:
                        print_unissued_work_report(session)
                    except Exception as report_error:
                        print("발급불가 요약 조회 실패:", type(report_error).__name__)
                        print("작업 기록은 유지됩니다. 이 메시지만 보고 재등록·재결제하지 마세요.")

                state.update(
                    status="종료",
                    updated_at=now(),
                )

                save_json(journal, state)
                return

            except (StopWork, PWTimeout) as error:
                notice = isinstance(error, (SessionNotice, notice_recovery.NoticeRecovery))

                if not notice and not is_timeout(error) and not notice_recovery.recoverable(error):
                    if state["recoveries"]:
                        print(
                            "화면 복구 또는 목록·기록 대조에 "
                            "실패했습니다. 작업을 재개하지 않습니다."
                        )
                    raise

                reason = (
                    str(error)
                    if notice
                    else "타임아웃·응답 지연"
                )

                state.update(
                    status="복구 필요",
                    updated_at=now(),
                    error_type=type(error).__name__,
                    recovery_reason=reason,
                    settings=dict(session.values),
                )

                save_json(journal, state)

                if app.STORE.stop_requested():
                    raise StopWork(
                        "중단 요청으로 자동 복구하지 않습니다."
                    ) from None

                if state["recoveries"] >= 2:
                    raise StopWork(
                        "연속 자동 복구 한도 2회에 도달했습니다. "
                        f"현재 원인: {reason}. "
                        "작업을 중단하고 기록을 유지합니다. "
                        "로그인·실명확인 안내가 계속되면 "
                        "사이트에서 직접 확인하세요. "
                        "불확실한 등록·결제는 다시 요청하지 않습니다."
                    ) from None

                state["recoveries"] += 1
                session_recovery.note_recovery_attempt(journal, state, reason)
                save_json(journal, state)

                print(
                    f"\n{reason} → 화면 복구 "
                    f"{state['recoveries']}/2"
                )
                print(
                    "로그인 안내 정리 후 메인으로 이동하고 "
                    "사이트 목록과 기록을 대조합니다."
                )
                print(
                    "대조를 통과하면 처음 승인한 "
                    "범위·모드·부동산 구분으로 이어갑니다."
                )

                checked = False
                refresh = True

    finally:
        Site.search = original_search
        Site.guard = original_guard
        app.navigate_site = original_navigate

        app.choose_excel = session.original_choose
        app.ask_key = session.original_ask

        if old_input is None:
            app.__dict__.pop("input", None)
        else:
            app.input = old_input

        _active = None


def main():
    Site.basket = stable_basket
    Site.click = typed_click

    for method, label in (
        ("search", "검색"),
        ("add_one", "등록"),
        ("prepare_payment", "결제 준비"),
        ("execute_payment", "결제 요청"),
        ("close_success_and_wait", "결제 결과 확인"),
    ):
        setattr(
            Site,
            method,
            track(label, getattr(Site, method)),
        )

    print("T: 결제 없는 복구 테스트")
    print("R: 복구 기능을 켠 기존 메뉴")

    mode = (
        input("선택 [기본 T]: ").strip().upper()
        or "T"
    )

    if mode == "T":
        recover_state(test=True)

        print(
            "테스트 완료. "
            "새로고침·메뉴 이동·조회만 했습니다."
        )
        print(
            "등록·결제·동의·출력·"
            "진행 기록 변경은 하지 않았습니다."
        )

    elif mode == "R":
        app.run_work = run_work
        app.main()

    else:
        print("T 또는 R을 입력하세요.")


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print(
            "사용자 중단. "
            "결과가 불확실한 작업은 재시도하지 않습니다."
        )

    except StopWork as error:
        print("작업 중단:", error)

    except Exception as error:
        print(
            "복구 중단 / 오류 종류:",
            type(error).__name__,
        )
        print(
            "기록을 유지합니다. "
            "비밀값 보호를 위해 오류 원문은 출력하지 않습니다."
        )

    finally:
        input("Enter를 누르면 종료합니다: ")
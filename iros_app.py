"""인터넷등기소 통합 실행창. Windows에서 실행합니다."""
import json
import os
import re
import time
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from iros_keys import ask_key
import iros_notice_recovery as notice_recovery
import iros_popup_inspection_fix as popup_inspection_fix

import iros_workbook_session as workbook_session
from iros_store import (
    Store,
    StopWork,
    OnlineIssueUnavailable,
    now,
    read_json,
    require,
    row_ranges,
    save_json,
)

BASE = Path(__file__).resolve().parent
DATA_ROOT = BASE.parent
STORE = Store(DATA_ROOT)


def choose_excel():
    return workbook_session.selected_excel()

def _choose_excel_dialog():
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)

    try:
        return filedialog.askopenfilename(
            title="주소 목록 선택",
            filetypes=[("엑셀 파일", "*.xlsx")],
        )
    finally:
        root.destroy()


def progress(ledger):
    print("\n파일:", Path(ledger["excel_path"]).name)
    print("시트:", ledger["sheet"])

    groups = {
        "결제 확인(인쇄 여부와 별개)": [
            r["row"]
            for r in ledger["records"]
            if r.get("payment_status") == "결제 확인"
        ],
        "등록 확인·결제 전": [
            r["row"]
            for r in ledger["records"]
            if r["status"] == "등록 확인"
            and r.get("payment_status") != "결제 확인"
        ],
        "검색 결과 없음": [
            r["row"]
            for r in ledger["records"]
            if r["status"] == "해당 주소 없음"
        ],
        "온라인 발급 불가": [
            r["row"] for r in ledger["records"]
            if r["status"] == "온라인 발급 불가"
        ],
        "등록 결과 확인 필요": [
            r["row"]
            for r in ledger["records"]
            if r["status"] == "등록 진행 중"
        ],
        "미처리": [
            r["row"]
            for r in ledger["records"]
            if r["status"] == "미처리"
        ],
    }

    for label, rows in groups.items():
        print(f"{label}: {row_ranges(rows)} ({len(rows)}건)")

    unpaid = [
        r["row"]
        for r in ledger["records"]
        if r["status"] == "미처리"
        or (
            r["status"] == "등록 확인"
            and r.get("payment_status") != "결제 확인"
        )
    ]

    print("다음 작업 대상:", min(unpaid) if unpaid else "없음")
    print("최종 주소 행:", max(r["row"] for r in ledger["records"]))

    return unpaid


def address_parts(text):
    text = re.sub(r"^\[[^\]]+\]\s*", "", text.strip())
    words = text.split()

    aliases = {
        "서울": "서울",
        "서울시": "서울",
        "서울특별시": "서울",
        "경기": "경기",
        "경기도": "경기",
        "부산": "부산",
        "부산시": "부산",
        "부산광역시": "부산",
        "대구": "대구",
        "대구시": "대구",
        "대구광역시": "대구",
        "인천": "인천",
        "인천시": "인천",
        "인천광역시": "인천",
        "광주": "광주",
        "광주시": "광주",
        "광주광역시": "광주",
        "대전": "대전",
        "대전시": "대전",
        "대전광역시": "대전",
        "울산": "울산",
        "울산시": "울산",
        "울산광역시": "울산",
        "세종": "세종",
        "세종시": "세종",
        "세종특별자치시": "세종",
        "강원": "강원",
        "강원도": "강원",
        "강원특별자치도": "강원",
        "충북": "충북",
        "충청북도": "충북",
        "충남": "충남",
        "충청남도": "충남",
        "전북": "전북",
        "전라북도": "전북",
        "전북특별자치도": "전북",
        "전남": "전남",
        "전라남도": "전남",
        "경북": "경북",
        "경상북도": "경북",
        "경남": "경남",
        "경상남도": "경남",
        "제주": "제주",
        "제주도": "제주",
        "제주특별자치도": "제주",
    }

    province = aliases.get(words[0]) if words else None
    rest = " ".join(words[1:])

    regions = re.findall(
        r"(?<![가-힣])([가-힣]+(?:시|군|구))(?=\s|$)",
        rest,
    )

    roads = re.findall(
        r"([가-힣A-Za-z0-9·]+(?:대로|로|길)"
        r"(?:\s*\d+\s*번길)?)\s*(\d+(?:-\d+)?)",
        rest,
    )

    location = None

    if len(roads) == 1:
        road, number = roads[0]
        location = (
            "도로명",
            re.sub(r"\s+", "", road),
            number,
        )

    elif not roads:
        lots = re.findall(
            r"([가-힣][가-힣0-9]*(?:동|읍|면|리))"
            r"\s*(산\s*)?(\d+(?:-\d+)?)",
            rest,
        )

        if len(lots) == 1:
            place, mountain, number = lots[0]
            location = (
                "지번",
                place,
                "산" if mountain else "",
                number,
            )

    units = {}

    for suffix in ("동", "호"):
        matches = re.findall(
            r"(?<![0-9A-Za-z])(?:제\s*)?"
            r"([0-9]+|[A-Za-z]+)\s*" + suffix,
            text,
        )

        if matches:
            value = matches[-1]
            units[suffix] = (
                str(int(value))
                if value.isdigit()
                else value.upper()
            )

    return province, regions, location, units


def verify_original_address(original, site_address):
    province, regions, location, units = address_parts(original)

    (
        actual_province,
        actual_regions,
        actual_location,
        actual_units,
    ) = address_parts(site_address)

    require(
        province and location,
        "원본 주소 형식을 자동 검증하지 못했습니다. "
        "수동 확인이 필요합니다.",
    )

    require(
        province == actual_province,
        "원본과 사이트 주소의 시·도가 다릅니다.",
    )

    require(
        all(region in actual_regions for region in regions),
        "원본과 사이트 주소의 시·군·구가 다릅니다.",
    )

    if location[0] == "지번":
        lots = re.findall(
            r"([가-힣][가-힣0-9]*(?:동|읍|면|리))"
            r"\s*(산\s*)?(\d+(?:-\d+)?)",
            site_address,
        )

        actual_lots = [
            (
                "지번",
                place,
                "산" if mountain else "",
                number,
            )
            for place, mountain, number in lots
        ]

        require(
            location in actual_lots,
            "원본 지번을 사이트 주소에서 확인하지 못했습니다.",
        )

    else:
        require(
            location == actual_location,
            "원본과 사이트 주소의 도로명·건물번호가 다릅니다.",
        )

    require(
        not (set(actual_units) - set(units)),
        "사이트에만 표시된 동·호수가 있습니다. "
        "원본 확인이 필요합니다.",
    )

    for suffix, value in units.items():
        require(
            actual_units.get(suffix) == value,
            f"원본과 사이트 주소의 {suffix} 번호가 다릅니다.",
        )


def approve_payment(batch, automatic=False):
    print("\n=== 결제 대상 검증 완료 ===")
    print("엑셀 행:", row_ranges(batch["rows"]))
    print(
        "건수:", batch["count"],
        "/ 금액:", f"{batch['amount']:,}원",
    )

    for item in batch["basket"]:
        print(item["number"], item["address"])

    if STORE.stop_requested():
        return False

    if automatic:
        print("처음 승인한 범위 안에서 검증된 묶음을 자동 결제합니다.")
        return True

    print("Y를 누르면 실제 결제를 요청합니다. 발급·인쇄는 하지 않습니다.")

    return (
        ask_key("이 묶음을 결제할까요?", "승인") == "승인"
        and not STORE.stop_requested()
    )


def run_work():
    from playwright.sync_api import sync_playwright
    from iros_browser import Site

    with STORE.locked():
        STORE.replay_confirmed()

        require(
            not STORE.unresolved(),
            "미확인 결제 기록이 있습니다. "
            "메뉴 6에서 결제 결과를 먼저 대조하세요.",
        )

        STORE.known_numbers()

        selected = choose_excel()

        if not selected:
            return

        ledger_path, ledger = STORE.load_excel(selected)
        unpaid = progress(ledger)

        if not unpaid:
            return

        last_row = max(r["row"] for r in ledger["records"])

        start = int(
            input(f"\n시작 행 [기본 {min(unpaid)}]: ").strip()
            or str(min(unpaid))
        )

        default_end = min(start + 9, last_row)

        end = int(
            input(f"마지막 행 [기본 {default_end}]: ").strip()
            or str(default_end)
        )

        require(
            1 <= start <= end <= last_row,
            "행 범위를 확인하세요.",
        )

        selected_records = [
            r
            for r in ledger["records"]
            if start <= r["row"] <= end
        ]

        eligible = [
            r
            for r in selected_records
            if r["status"] == "미처리"
            or (
                r["status"] == "등록 확인"
                and r.get("payment_status") != "결제 확인"
            )
        ]

        require(eligible, "범위에 처리할 주소가 없습니다.")

        source_addresses = {
            r["row"]: r["address"]
            for r in eligible
        }
        authorized_rows = set(source_addresses)

        print("\n1. 담기만 테스트 (결제 없음)")
        print("2. 묶음마다 Y 승인 후 결제")
        print("3. 시작 시 한 번 승인 → 검증된 묶음 자동 결제")

        mode = input("모드 [기본 1]: ").strip() or "1"
        require(mode in ("1", "2", "3"), "모드를 확인하세요.")

        gap = float(
            input("검색 최소 간격(초) [기본 5]: ").strip()
            or "5"
        )

        require(
            1 <= gap <= 600,
            "검색 간격은 1~600초로 설정하세요.",
        )

        credentials = None

        if mode in ("2", "3"):
            from iros_credentials import load_credentials

            credentials = load_credentials()

            print(
                "암호화된 결제정보를 불러왔습니다. "
                "수정은 메뉴 8에서 가능합니다."
            )
            print("결제 진행에는 전체동의 항목 처리가 포함됩니다.")

        print(
            f"\n이번 범위: {start}~{end}행 / "
            f"처리 대상 {len(eligible)}건"
        )
        print("건당 1,000원. 검색 결과 없는 행은 결제에서 제외합니다.")
        print(
            "모든 대상이 처리되면 결제금액:",
            f"{len(eligible) * 1000:,}원",
        )
        print(
            "이미 담긴 건 포함 최대 10건씩, "
            "범위 밖 주소로 채우지 않습니다."
        )

        if mode == "3":
            print(
                "이번 Y는 지정 범위 내 검증된 묶음들의 "
                "자동 결제 승인입니다."
            )
            print(
                "묶음마다 추가 승인을 묻지 않습니다. "
                "발급·인쇄는 하지 않습니다."
            )

        print(
            "일반 중단: 다른 실행창의 메뉴 9 / "
            "즉시 중단: Ctrl+C"
        )

        if ask_key(
            "위 범위와 방식으로 시작할까요?",
            "승인",
        ) != "승인":
            return

        STORE.clear_stop()

        ledger["last_selected_range"] = dict(
            start=start,
            end=end,
        )
        ledger["last_payment_mode"] = mode
        save_json(ledger_path, ledger)

        requested_rows = set()
        paid_count = 0

        def approve_checked_batch(batch):
            require(
                not STORE.stop_requested(),
                "중단 요청으로 결제를 시작하지 않습니다.",
            )

            require(
                batch["fingerprint"] == ledger["fingerprint"],
                "승인한 엑셀과 결제 묶음이 다릅니다.",
            )

            rows = set(batch["rows"])

            require(
                len(rows) == batch["count"]
                and 1 <= batch["count"] <= 10,
                "결제 건수 확인 실패",
            )

            require(
                rows <= authorized_rows
                and not rows.intersection(requested_rows),
                "승인 범위 밖 또는 이번 실행에서 이미 요청한 행입니다.",
            )

            require(
                type(batch["amount"]) is int
                and batch["amount"] == batch["count"] * 1000,
                "결제금액이 건수 × 1,000원과 다릅니다.",
            )

            latest = read_json(ledger_path)

            fresh_batch = STORE.batch(
                latest,
                batch["basket"],
                start,
                end,
            )

            for key in (
                "fingerprint",
                "rows",
                "property_numbers",
                "count",
                "amount",
            ):
                require(
                    fresh_batch[key] == batch[key],
                    "결제 직전 기록 대조 결과가 달라졌습니다.",
                )

            records = {
                r["property_number"]: r
                for r in latest["records"]
                if r.get("property_number")
            }

            for item in batch["basket"]:
                record = records[item["number"]]

                require(
                    record["address"]
                    == source_addresses[record["row"]],
                    "작업 중 원본 주소 기록이 바뀌었습니다.",
                )

                if mode == "3":
                    verify_original_address(
                        source_addresses[record["row"]],
                        item["address"],
                    )

            approved = approve_payment(
                batch,
                automatic=(mode == "3"),
            )

            if approved and not STORE.stop_requested():
                requested_rows.update(rows)
                return True

            return False

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(
                "http://127.0.0.1:9222"
            )

            site = Site(browser)
            site.ensure_basket()

            pending_rows = [
                r["row"]
                for r in eligible
                if r["status"] == "미처리"
            ]
            position = 0

            while True:
                if STORE.stop_requested():
                    print(
                        "중단 요청 확인. "
                        "새 주소·결제를 시작하지 않습니다."
                    )
                    return

                basket = site.basket()

                if basket:
                    STORE.batch(
                        ledger,
                        basket,
                        start,
                        end,
                    )

                at_search = False

                while (
                    len(basket) < 10
                    and position < len(pending_rows)
                ):
                    if STORE.stop_requested():
                        print("현재 건까지 완료하고 멈췄습니다.")
                        return

                    row_number = pending_rows[position]

                    record = next(
                        r
                        for r in ledger["records"]
                        if r["row"] == row_number
                    )

                    position += 1

                    print(
                        f"\n처리 시작: {record['row']}행 / "
                        f"{record.get('name') or '이름 없음'}"
                    )
                    print("주소:", record["address"])

                    if not at_search:
                        site.open_search()
                        at_search = True

                    number = site.search(
                        record["address"],
                        gap,
                    )

                    if number is None:
                        record.update(
                            status="해당 주소 없음",
                            reason="입력한 검색조건으로 결과 없음",
                            updated_at=now(),
                        )
                        save_json(ledger_path, ledger)

                        print(
                            "결과 없음 기록:",
                            record["row"],
                            "행",
                        )
                        continue

                    try:
                        basket = site.add_one(
                            STORE, ledger_path, ledger, record, basket, number,
                        )
                    except OnlineIssueUnavailable as error:
                        require(error.number == number, '제외 대상 고유번호가 다릅니다.')
                        # 실제 목록이 유지됐는지 대조한 뒤에만 제외합니다.
                        site.ensure_basket()
                        current = site.basket()
                        require(
                            sorted(current, key=lambda item: item['number'])
                            == sorted(basket, key=lambda item: item['number']),
                            '제한 화면 확인 후 결제대상이 바뀌었습니다. 자동 제외하지 않습니다.',
                        )
                        STORE.mark_online_unavailable(
                            ledger_path, ledger, record, number, error.evidence,
                        )
                        basket = current
                        at_search = False
                        print(f"온라인 발급 불가 기록: {record['row']}행 / {number}")
                        print('등기명의인 500명 초과. 다음 행으로 넘어갑니다.')
                        continue

                    at_search = False

                    print(
                        "등록 확인:",
                        record["row"],
                        "행 / 현재",
                        len(basket),
                        "건",
                    )

                if STORE.stop_requested():
                    print(
                        "중단 요청으로 결제 단계에 "
                        "들어가지 않습니다."
                    )
                    return

                if not basket:
                    print("범위 처리 완료. 결제대상 0건입니다.")
                    return

                if at_search:
                    site.ensure_basket()
                    current = site.basket()

                    require(
                        {r["number"] for r in current}
                        == {r["number"] for r in basket},
                        "검색 화면에서 복귀한 뒤 "
                        "결제대상이 바뀌었습니다.",
                    )

                    basket = current

                if mode == "1":
                    print(
                        "담기 테스트 종료. 현재",
                        len(basket),
                        "건. 결제하지 않았습니다.",
                    )
                    return

                batch = STORE.batch(
                    ledger,
                    basket,
                    start,
                    end,
                )

                print(
                    "\n이번 묶음:",
                    row_ranges(batch["rows"]),
                    "/",
                    batch["count"],
                    "건",
                )

                if mode == "3":
                    by_number = {
                        r["property_number"]: r
                        for r in ledger["records"]
                        if r.get("property_number")
                    }

                    for item in basket:
                        record = by_number[item["number"]]

                        verify_original_address(
                            source_addresses[record["row"]],
                            item["address"],
                        )

                message = site.prepare_payment(
                    batch,
                    credentials,
                )

                journal_path = site.execute_payment(
                    STORE,
                    batch,
                    message,
                    approve_checked_batch,
                )

                success_seen = site.close_success_and_wait()

                require(
                    success_seen,
                    "결제 완료 안내를 확인하지 못했습니다. "
                    "메뉴 6에서 대조하세요. 재결제하지 않습니다.",
                )

                evidence = site.issue_evidence(batch)

                ledger = STORE.finish_batch(
                    journal_path,
                    batch,
                    evidence,
                )

                paid_count += batch["count"]

                print(
                    "결제 확인·미발급 기록 완료:",
                    row_ranges(batch["rows"]),
                )
                print(
                    "이번 실행 결제 확인:",
                    paid_count,
                    "건 /",
                    f"{paid_count * 1000:,}원",
                )

                if position >= len(pending_rows):
                    print(
                        "지정 범위 작업 완료. "
                        "발급·인쇄는 하지 않았습니다."
                    )
                    return

                if STORE.stop_requested():
                    print("결제 결과까지 기록하고 중단했습니다.")
                    return

                site.ensure_basket()
                site.find_frame()

                require(
                    not site.basket(),
                    "결제 후 목록이 비어 있지 않습니다. "
                    "다음 묶음을 시작하지 않습니다.",
                )

                site.page.wait_for_timeout(500)

# 기존 범위 지정 작업을 보관하고, 자동 대조를 먼저 실행합니다.
_run_work_without_registration_recovery = run_work


def run_work():
    from playwright.sync_api import sync_playwright
    from iros_browser import Site

    with STORE.locked():
        STORE.replay_confirmed()

        require(
            not STORE.unresolved(),
            "미확인 결제 기록이 있습니다. "
            "메뉴 6에서 결제 결과를 먼저 대조하세요.",
        )

        documents = []
        pending = []
        owners = {}

        for path in sorted(STORE.records.glob("*.json")):
            ledger = read_json(path)
            documents.append((path, ledger))

            for record in ledger.get("records", []):
                number = record.get("property_number")

                if number:
                    owners.setdefault(number, []).append(
                        (path, record)
                    )

                if record.get("status") == "등록 진행 중":
                    pending.append((path, ledger, record))

        if pending:
            print(f"\n등록 결과 자동 대조: {len(pending)}건")

            with sync_playwright() as p:
                browser = connect_browser(p)
                site = Site(browser)
                site.ensure_basket()
                basket = site.basket()

                def validate(items):
                    checked = []

                    for path, ledger, record in pending:
                        number = record.get("property_number")
                        row = record.get("row")

                        require(
                            number
                            and len(owners.get(number, [])) == 1,
                            f"{row}행: 고유번호가 없거나 "
                            "여러 기록에 중복됩니다. 기록을 유지합니다.",
                        )

                        require(
                            record.get("payment_status")
                            != "결제 확인",
                            f"{row}행: 결제 상태와 "
                            "등록 상태가 충돌합니다.",
                        )

                        matches = [
                            item
                            for item in items
                            if item["number"] == number
                        ]
                        if not matches:
                            require(
                                bool(items),
                                "결제대상목록이 비어 있습니다. "
                                "로딩 완료 여부를 확인하세요.",
                            )

                            # 현재 담긴 모든 항목이 같은 엑셀의
                            # 등록 확인·결제 전 기록인지 확인합니다.
                            for existing in items:
                                candidates = [
                                    r
                                    for r in ledger["records"]
                                    if r.get("property_number")
                                    == existing["number"]
                                    and r.get("status") == "등록 확인"
                                    and r.get("payment_status")
                                    != "결제 확인"
                                ]

                                require(
                                    len(candidates) == 1,
                                    "기존 결제대상과 기록이 일치하지 "
                                    "않습니다. 복원하지 않습니다.",
                                )

                                require(
                                    len(
                                        owners.get(
                                            existing["number"], []
                                        )
                                    ) == 1,
                                    "기존 결제대상 고유번호가 여러 "
                                    "기록에 중복됩니다.",
                                )

                                require(
                                    existing["purpose"] == "발급"
                                    and existing["quantity"] == 1
                                    and existing["fee"] == 1000
                                    and existing["record_type"]
                                    == "말소사항포함(전부)"
                                    and existing["privacy"] == "미공개",
                                    "기존 결제대상의 발급 설정이 "
                                    "다릅니다. 복원하지 않습니다.",
                                )

                                verify_original_address(
                                    candidates[0]["address"],
                                    existing["address"],
                                )

                            require(
                                site.basket() == items,
                                "목록이 변경되었습니다. "
                                "복원하지 않습니다.",
                            )

                            print(
                                f"\n기존 결제대상 {len(items)}건은 "
                                "기록과 일치합니다."
                            )
                            print(f"미등록 확인 대상: {row}행")
                            print("주소:", record["address"])
                            print("고유번호:", number)

                            if ask_key(
                                "현재 목록에 이 주소가 없는 것을 "
                                "확인했으며, 미처리로 복원할까요?",
                                "승인",
                            ) != "승인":
                                raise StopWork(
                                    "복원을 취소했습니다. "
                                    "기록을 유지합니다."
                                )

                            require(
                                site.basket() == items
                                and read_json(path) == ledger,
                                "목록 또는 기록이 변경되었습니다. "
                                "복원하지 않습니다.",
                            )

                            record.setdefault(
                                "registration_checks", []
                            ).append(
                                {
                                    "checked_at": now(),
                                    "previous_status": record["status"],
                                    "property_number": number,
                                    "method": (
                                        "기존 결제대상 전체 대조 및 "
                                        "사용자 미등록 확인"
                                    ),
                                    "basket_numbers": [
                                        x["number"] for x in items
                                    ],
                                }
                            )

                            record.update(
                                status="미처리",
                                updated_at=now(),
                            )
                            save_json(path, ledger)

                            raise StopWork(
                                f"{row}행을 미처리로 복원했습니다. "
                                "이전 시도 기록은 보존했습니다. "
                                "2번을 다시 실행하세요."
                            )
                        require(
                            len(matches) == 1,
                            f"{row}행: 실제 결제대상에서 "
                            "고유번호를 확인하지 못했습니다. "
                            "기록을 유지하고 멈춥니다. "
                            "자동 재등록하지 않습니다.",
                        )

                        item = matches[0]

                        require(
                            item["purpose"] == "발급"
                            and item["quantity"] == 1
                            and item["fee"] == 1000
                            and item["record_type"]
                            == "말소사항포함(전부)"
                            and item["privacy"] == "미공개",
                            f"{row}행: 발급 설정이 다릅니다. "
                            "기록을 유지합니다.",
                        )

                        verify_original_address(
                            record["address"],
                            item["address"],
                        )

                        checked.append(
                            (path, ledger, record, item)
                        )

                    return checked

                # 모든 대조가 통과하기 전에는 기록을 바꾸지 않습니다.
                validate(basket)

                confirmed = site.basket()

                require(
                    confirmed == basket,
                    "대조 중 결제대상목록이 바뀌었습니다. "
                    "기록을 유지합니다.",
                )

                checked = validate(confirmed)

                for path, ledger in documents:
                    require(
                        read_json(path) == ledger,
                        "대조 중 기록 파일이 변경되었습니다. "
                        "다시 실행하세요.",
                    )

                timestamp = now()
                changed = {}

                for path, ledger, record, item in checked:
                    record.setdefault(
                        "registration_checks", []
                    ).append(
                        {
                            "checked_at": timestamp,
                            "previous_status": record["status"],
                            "method": (
                                "실제 결제대상 고유번호·"
                                "원본 주소·발급 설정 자동 대조"
                            ),
                            "evidence": dict(item),
                        }
                    )

                    record.update(
                        status="등록 확인",
                        registered_site_address=item["address"],
                        updated_at=timestamp,
                    )

                    changed[path] = ledger

                for path, ledger in changed.items():
                    save_json(path, ledger)

                for path, ledger, record, item in checked:
                    print(
                        f"자동 복구 완료: {record['row']}행 / "
                        f"{item['number']}"
                    )

                print(
                    "등록 확인으로 복구했습니다. "
                    "새 등록·결제는 하지 않았습니다."
                )

    # 잠금을 해제한 뒤 기존 작업으로 이어갑니다.
    return _run_work_without_registration_recovery()

def print_print_progress(ledger):
    history_dir = DATA_ROOT / "iros_print_history"
    site_done_states = {
        "사이트 발급 처리 확인·종이 출력 미확인",
        "종이 출력 확인·사이트 발급 처리 확인",
        "수동 종이 출력 확인·사이트 발급 처리 확인",
    }
    paper_done_states = {
        "종이 출력 확인·사이트 처리 미확인",
        "종이 출력 확인·사이트 발급 처리 확인",
        "수동 종이 출력 확인·사이트 발급 처리 확인",
    }
    completed = []
    unprinted = []
    pending = []

    for record in sorted(ledger["records"], key=lambda r: r["row"]):
        row = record["row"]
        number = record.get("property_number")
        path = history_dir / f"{number}.json" if number else None

        if path is not None and path.exists():
            try:
                history = read_json(path)
                linked = (
                    bool(ledger.get("fingerprint"))
                    and history.get("fingerprint") == ledger["fingerprint"]
                    and history.get("number") == number
                    and history.get("excel_row") == row
                )
            except Exception:
                linked = False

            if not linked:
                pending.append((row, number))
                continue

            if isinstance(history.get("results_reprint"), dict):
                unprinted.append(row)
                continue

            status = history.get("status")
            if not isinstance(status, str):
                status = ""
            paper_done = status in paper_done_states or bool(history.get("paper_confirmed_at"))
            site_done = status in site_done_states or history.get("site_processing_verified") is True
            site_remaining = not site_done and history.get("site_print_status") == "발급-미인쇄"

            if paper_done:
                completed.append(row)
            if site_remaining:
                unprinted.append(row)
            if not (paper_done or site_remaining):
                pending.append((row, number))

        elif record.get("payment_status") == "결제 확인":
            if number:
                unprinted.append(row)
            else:
                pending.append((row, "고유번호 없음"))

    def ranges(rows):
        groups = []
        for row in sorted(set(rows)):
            if groups and row == groups[-1][1] + 1:
                groups[-1][1] = row
            else:
                groups.append([row, row])
        return ", ".join(
            f"{first}행" if first == last else f"{first}행~{last}행"
            for first, last in groups
        ) or "없음"

    print("\n인쇄 진행현황")
    print(f"출력 확인 완료 : {ranges(completed)} / {len(completed)}건")
    numbers = ", 고유번호 ".join(f"{number} (행번호 {row}행)" for row, number in pending)
    print(f"중단/오류 등 확인필요 : {len(pending)}건 / 고유번호 {numbers or '없음'}")
    print(f"미인쇄 : {ranges(unprinted)} / {len(unprinted)}건")


def preview():
    with STORE.locked():
        selected = choose_excel()

        if not selected:
            return

        # 조회 중에는 결제 장부 재반영이나 기록 저장을 하지 않습니다.
        _, ledger = STORE.load_excel(selected)
        progress(ledger)
        print_print_progress(ledger)

        reasons = {
            "해당 주소 없음": "검색 결과 없음",
            "온라인 발급 불가": "등기명의인 500명 초과·등기소 방문 필요",
        }

        rows = [
            record
            for record in ledger["records"]
            if record.get("status") in reasons
            and record.get("payment_status") != "결제 확인"
        ]

        print(
            f"\n[선택한 명단의 발급불가 목록: {len(rows)}건]"
        )

        if rows:
            print("행번호 | 주소 | 발급불가 사유")

            for record in sorted(
                rows,
                key=lambda item: item["row"],
            ):
                address = " ".join(
                    str(record["address"]).split()
                ).replace("|", "／")

                reason = " ".join(str(
                    record.get("reason")
                    or reasons[record["status"]]
                ).split()).replace("|", "／")

                print(
                    f"{record['row']} | {address} | {reason}"
                )

        else:
            print(
                "저장된 검색 결과 없음·온라인 발급 불가 "
                "기록이 없습니다."
            )

        print(
            "미처리·등록 대기·결제 결과 미확인 건은 "
            "이 표에 포함하지 않습니다."
        )
        print(
            "저장된 진행 기록 조회만 했습니다. "
            "검색·등록·결제·기록 저장은 하지 않았습니다."
        )


def recover():
    from playwright.sync_api import sync_playwright
    from iros_browser import Site

    with STORE.locked():
        STORE.replay_confirmed()

        items = [
            (path, batch)
            for path, batch in STORE.unresolved()
            if batch.get("version") == 2
        ]

        require(
            len(items) <= 1,
            "미확인 통합 결제가 여러 건입니다. "
            "기록을 하나씩 대조해야 합니다.",
        )

        if not items:
            with sync_playwright() as p:
                browser = connect_browser(p)
                navigate_site(browser, "results")

            print(
                "미열람·미발급 목록으로 이동했습니다. "
                "대조할 미확인 결제는 없습니다."
            )
            return

        path, batch = items[0]

        require(
            batch.get("status") in (
                "결제 진행 중",
                "결제 결과 확인 필요",
            ),
            "대조할 수 없는 결제 상태입니다.",
        )

        print("\n1. 결제 성공: 미열람·미발급으로 이동하고 대조")
        print("2. 실패 확인: 미결제 확인 후 재시도 가능 상태로 변경")

        mode = input("선택 [기본 1]: ").strip() or "1"
        require(mode in ("1", "2"), "1 또는 2를 입력하세요.")

        with sync_playwright() as p:
            browser = connect_browser(p)

            if mode == "1":
                navigate_site(browser, "results")
                site = Site(browser)
                evidence = site.issue_evidence(batch)

                print(
                    "결제 대상:",
                    row_ranges(batch["rows"]),
                    "/",
                    batch["amount"],
                    "원",
                )

                if ask_key(
                    "이 목록이 해당 결제 결과임을 "
                    "확인하고 기록할까요?",
                    "승인",
                ) == "승인":
                    STORE.finish_batch(
                        path,
                        batch,
                        evidence,
                    )
                    print(
                        "결제 확인 기록 완료. "
                        "추가 결제하지 않았습니다."
                    )

                return

            site = Site(browser)

            print("\n실패 처리는 자동 재결제가 아닙니다.")
            print(
                "대상 행:",
                row_ranges(batch["rows"]),
                "/",
                batch["count"],
                "건 /",
                batch["amount"],
                "원",
            )
            print(
                "결제내역에 해당 거래가 없고 "
                "잔액 차감도 없는지 확인하세요."
            )
            print(
                "일부라도 결제됐거나 결과가 "
                "불확실하면 N을 선택하세요."
            )

            site.ensure_basket()

            def check_basket():
                ledger = read_json(
                    STORE.records
                    / f"{batch['fingerprint']}.json"
                )

                require(
                    ledger.get("fingerprint")
                    == batch["fingerprint"],
                    "결제 기록과 엑셀 기록이 다릅니다.",
                )

                current = STORE.batch(
                    ledger,
                    site.basket(),
                    min(batch["rows"]),
                    max(batch["rows"]),
                )

                require(
                    all(
                        current[key] == batch[key]
                        for key in (
                            "property_numbers",
                            "rows",
                            "count",
                            "amount",
                        )
                    ),
                    "기존 결제대상 전체가 실패 시도와 "
                    "일치하지 않습니다. 자동으로 해제하지 않습니다.",
                )

            check_basket()

            if ask_key(
                "이 결제 시도가 미결제이며 "
                "잔액 차감도 없음을 확인했나요?",
                "승인",
            ) != "승인":
                print("기록을 변경하지 않았습니다.")
                return

            check_basket()

            require(
                read_json(path) == batch,
                "확인 도중 결제 기록이 변경됐습니다. "
                "다시 대조하세요.",
            )

            batch["review_status"] = "사용자 미결제 확인"
            batch["reviewed_at"] = now()
            batch["failure_resolution"] = (
                "사용자 결제내역·잔액 확인 및 "
                "동일 결제대상 전체 대조"
            )

            save_json(path, batch)

            print(
                "미결제 실패 확인을 기록했습니다. "
                "기존 시도는 보존하고 자동 재결제하지 않습니다."
            )
            print(
                "메뉴 8에서 결제수단 수정 후 "
                "메뉴 2에서 같은 범위를 진행하세요."
            )


def review_old_attempts():
    with STORE.locked():
        items = [
            (path, item)
            for path, item in STORE.unresolved()
            if item.get("version") != 2
        ]

        if not items:
            print("정리할 예전 미확인 결제 시도가 없습니다.")
            return

        print(
            "예전 결제 시도는 목록의 성공 거래와 "
            "자동 연결할 정보가 부족합니다."
        )
        print(
            "결제내역에 없는 실패 시도로 "
            "직접 확인한 항목만 Y로 표시하세요."
        )
        print(
            "성공했거나 결과가 불확실한 항목은 "
            "N으로 남겨두세요."
        )

        for path, item in items:
            print("\n기록:", path.name)
            print(
                "시각:",
                item.get("created_at", "미기록"),
                "/ 건수:",
                item.get("count"),
                "/ 금액:",
                item.get("amount"),
            )

            if ask_key(
                "이 시도는 결제내역에 없는 "
                "실패로 확인했나요?",
                "승인",
            ) == "승인":
                item["review_status"] = "사용자 미결제 확인"
                item["reviewed_at"] = now()
                save_json(path, item)

        print(
            "원래 상태·시도 기록은 삭제하지 않고 "
            "검토 표시만 추가했습니다."
        )


def connect_browser(playwright):
    deadline = time.monotonic() + 30

    while time.monotonic() < deadline:
        try:
            return playwright.chromium.connect_over_cdp(
                "http://127.0.0.1:9222",
                timeout=2000,
            )
        except Exception:
            time.sleep(0.5)

    raise StopWork("전용 엣지에 연결하지 못했습니다.")


def _navigate_site_before_results_period(browser, destination):
    HEADER = "mf_wfm_potal_main_wf_header_"
    CONTENT = "mf_wfm_potal_main_wfm_content_"

    EXISTING = (
        "결제할 등기사항증명서가 존재합니다."
        "결제를 원하시면 '확인' 버튼, "
        "추가를 원하시면 '취소' 버튼을 선택하시기 바랍니다."
    )

    def compact(text):
        return "".join(text.split())

    require(
        destination in ("search", "results"),
        "이동할 화면을 확인하세요.",
    )

    pages = [
        page
        for context in browser.contexts
        for page in context.pages
        if not page.is_closed()
        and urlsplit(page.url).hostname in (
            "www.iros.go.kr",
            "iros.go.kr",
        )
    ]

    require(
        len(pages) == 1,
        "전용 엣지에 인터넷등기소 탭을 하나만 열어주세요.",
    )

    page = pages[0]
    unexpected = []

    def on_dialog(dialog):
        unexpected.append(True)

    def on_popup(popup):
        unexpected.append(True)

    page.on("dialog", on_dialog)
    page.on("popup", on_popup)

    try:
        deadline = time.monotonic() + 60
        frame = None

        while time.monotonic() < deadline:
            require(
                not unexpected,
                "새 알림이나 팝업을 직접 확인하세요.",
            )

            candidates = []

            for candidate in page.frames:
                top = candidate.locator(
                    f'[id="{HEADER}'
                    'gen_depth1_0_spa_top_menu1"]'
                )

                if top.count() == 1 and top.is_visible():
                    candidates.append(candidate)

            if len(candidates) == 1:
                frame = candidates[0]
                break

            page.wait_for_timeout(200)

        require(
            frame is not None,
            "상단 메뉴를 찾지 못했습니다. "
            "로그인·로딩 상태를 확인하세요.",
        )

        def visible(locator):
            return (
                locator.count() == 1
                and locator.is_visible()
            )

        def guard():
            notice_recovery.handle_browser(browser)
            require(
                not unexpected,
                "새 알림이나 팝업이 있습니다. "
                "자동으로 닫지 않습니다.",
            )

            messages = [
                el
                for el in frame.locator(
                    '[id$="_wframe_txt_content"]'
                ).all()
                if el.is_visible()
            ]

            require(
                len(messages) <= 1,
                "여러 안내창이 떠 있습니다.",
            )

            if messages:
                message = messages[0]

                require(
                    compact(message.inner_text())
                    == compact(EXISTING),
                    "알 수 없는 안내창입니다. 직접 확인하세요.",
                )

                identifier = (
                    message.get_attribute("id")
                    .removesuffix("_txt_content")
                    + "_btn_cancel2"
                )

                cancel = frame.locator(
                    f'[id="{identifier}"]'
                )

                require(
                    visible(cancel)
                    and cancel.is_enabled()
                    and cancel.inner_text().strip() == "취소",
                    "기존 결제대상 안내의 "
                    "취소 버튼을 확인하지 못했습니다.",
                )

                cancel.click(timeout=10000)
                message.wait_for(
                    state="hidden",
                    timeout=60000,
                )

            for modal in frame.locator(
                '[role="dialog"], '
                '[role="alertdialog"], '
                '[aria-modal="true"]'
            ).all():
                require(
                    not modal.is_visible(),
                    "열린 대화상자를 직접 확인하세요.",
                )

        def activate(locator, label):
            guard()

            try:
                locator.wait_for(
                    state="visible",
                    timeout=15000,
                )

                require(
                    locator.count() == 1
                    and locator.is_enabled(),
                    f"{label}: 메뉴 확인 실패",
                )

                locator.focus(timeout=15000)

                require(
                    locator.is_visible(),
                    f"{label}: 메뉴가 닫혔습니다.",
                )

                locator.press(
                    "Enter",
                    timeout=15000,
                )

            except StopWork:
                raise

            except Exception:
                raise StopWork(
                    f"{label}: 메뉴 이동 실패. "
                    "로그인 또는 현재 화면을 확인하세요."
                ) from None

            guard()

        field = frame.locator(
            f'[id="{CONTENT}sbx_smpl_swrd___input"]'
        )
        tab = frame.locator(
            f'[id="{CONTENT}'
            'tac_view_issue_tab_tab_nview_nissue_tabHTML"]'
        )

        guard()

        if destination == "search" and visible(field):
            return page

        if destination == "results" and visible(tab):
            activate(tab, "미열람·미발급")
            return page

        if destination == "search":
            suffix = (
                "gen_depth1_0_gen_depth2_0_"
                "gen_depth3_0_btn_top_menu3a"
            )
        else:
            suffix = (
                "gen_depth1_0_gen_depth2_0_gen_depth3_6_"
                "gen_depth4_0_btn_top_menu4"
            )

        leaf = frame.locator(
            f'[id="{HEADER}{suffix}"]'
        )

        if not visible(leaf):
            top = frame.locator(
                f'[id="{HEADER}'
                'gen_depth1_0_spa_top_menu1"]'
            )

            activate(
                top.locator("xpath=ancestor::a[1]"),
                "상단 열람·발급",
            )

        if destination == "results" and not visible(leaf):
            parents = []

            for anchor in frame.locator(
                f'a[id^="{HEADER}'
                'gen_depth1_0_gen_depth2_0_gen_depth3_6"]'
            ).all():
                if (
                    anchor.is_visible()
                    and "신청결과확인"
                    in compact(anchor.inner_text())
                ):
                    parents.append(anchor)

            require(
                len(parents) == 1,
                "부동산 신청결과 확인 메뉴를 "
                "찾지 못했습니다. 화면을 확인하세요.",
            )

            activate(
                parents[0],
                "부동산 신청결과 확인",
            )

        activate(leaf, "부동산 열람·발급 메뉴")

        # 기존 Enter 동작 후 검색 화면으로 이동하지 않은 경우만 보완합니다.
        if destination == "search":
            enter_deadline = time.monotonic() + 5
            while time.monotonic() < enter_deadline:
                guard()
                if visible(field):
                    return page
                page.wait_for_timeout(250)
            guard()
            if not visible(field) and visible(leaf):
                same_target = leaf.evaluate(
                    "el => el.tagName.toUpperCase() === 'A' && el.tabIndex >= 0 "
                    "&& el === el.ownerDocument.activeElement"
                )
                if same_target:
                    require(leaf.is_enabled(), "검색 메뉴가 비활성 상태입니다.")
                    print("검색 메뉴 Enter 후 미이동 → 클릭 1회 보완")
                    try:
                        leaf.click(timeout=15000)
                    except Exception as click_error:
                        raise StopWork(
                            "검색 메뉴 클릭을 완료하지 못했습니다. 현재 화면을 확인하세요."
                        ) from click_error
                    guard()

        deadline = time.monotonic() + 60

        while time.monotonic() < deadline:
            guard()

            if destination == "search" and visible(field):
                return page

            if destination == "results" and visible(tab):
                activate(tab, "미열람·미발급")
                return page

            page.wait_for_timeout(200)

        raise StopWork(
            "화면 이동 확인 시간 초과. "
            "로그인 화면이 열렸다면 직접 로그인한 뒤 다시 선택하세요."
        )

    finally:
        page.remove_listener("dialog", on_dialog)
        page.remove_listener("popup", on_popup)


def navigate_site(browser, destination):
    page = _navigate_site_before_results_period(browser, destination)
    if destination == "results":
        from iros_results_period import ensure_page_period

        ensure_page_period(page)
    return page


def launch_edge():
    import urllib.request

    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:9222/json/version",
            timeout=2,
        ):
            print("전용 브라우저가 이미 열려 있습니다.")
            return
    except Exception:
        pass

    candidates = [
        Path(os.environ.get(key, ""))
        / "Microsoft/Edge/Application/msedge.exe"
        for key in (
            "ProgramFiles(x86)",
            "ProgramFiles",
            "LOCALAPPDATA",
        )
        if os.environ.get(key)
    ]

    edge = next(
        (path for path in candidates if path.is_file()),
        None,
    )

    require(
        edge is not None,
        "설치된 엣지 경로를 찾지 못했습니다.",
    )

    profile = (
        Path(os.environ["LOCALAPPDATA"])
        / "IrosAutomationProfile"
    )

    subprocess.Popen([
        str(edge),
        "--remote-debugging-port=9222",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
        "--start-maximized",
        "https://www.iros.go.kr/index.jsp",
    ])

    print("전용 엣지를 열었습니다.")


def open_edge():
    from playwright.sync_api import sync_playwright

    with STORE.locked():
        launch_edge()

        with sync_playwright() as p:
            navigate_site(
                connect_browser(p),
                "search",
            )

        print(
            "부동산 열람·발급 간편검색 화면으로 이동했습니다."
        )
        print(
            "로그인이 필요하면 직접 로그인하세요. "
            "등록·결제는 실행하지 않았습니다."
        )


def archive_old():
    with STORE.locked():
        names = {
            "iros_test.py",
            "iros_excel_test.py",
            "iros_safety_test.py",
            "iros_recovery_test.py",
            "iros_real_test.py",
            "iros_no_result_test.py",
            "iros_search_diag.py",
            "iros_update_search.py",
            "iros_add_diag.py",
            "iros_menu_diag.py",
            "iros_update_menu.py",
            "iros_update_keys.py",
            "iros_payment_diag.py",
            "iros_payment_fill_test.py",
            "iros_payment_agree_test.py",
            "iros_payment_popup_diag.py",
            "iros_payment_summary_diag.py",
            "iros_payment_execute_test.py",
            "iros_payment_retry_test.py",
            "iros_payment_watch.py",
            "iros_payment_response_watch.py",
            "iros_issue_diag.py",
            "iros_record_paid.py",
            "iros_check_basket.py",
            "iros_main.py",
            "iros_common.py",
            "iros_range_test.py",
            "iros_keys.py",
            "iros_credentials.py",
        }

        files = {
            DATA_ROOT / name
            for name in names
            if (DATA_ROOT / name).is_file()
        }

        files.update(
            DATA_ROOT.glob("iros_*_backup_*.py")
        )

        if not files:
            print("옮길 예전 파일이 없습니다.")
            return

        print("보관할 파일:", len(files), "개")

        if ask_key(
            "예전 파일을 삭제하지 않고 "
            "보관 폴더로 옮길까요?",
            "승인",
        ) != "승인":
            return

        destination = (
            DATA_ROOT
            / "iros_archive"
            / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        )
        destination.mkdir(parents=True)

        for path in sorted(files):
            shutil.move(
                str(path),
                str(destination / path.name),
            )

        print("보관 완료:", destination)
        print(
            "iros_records·iros_payments·iros_private는 "
            "그대로 유지했습니다."
        )


# ===== 사용자 문구 수정 시작 =====
# 아래 따옴표 안의 글자만 수정하세요. 따옴표·쉼표·괄호는 유지하세요.
# MENU_ITEMS의 줄 순서와 개수는 유지하세요. 문구를 바꿔도 실행 기능은 같습니다.
MENU_TITLE = "인터넷등기소 통합 프로그램"
MENU_NOTICE = (
    "일년에 한번쯤 유용한 프로그램",
    "전용엣지 필수로 키기 1번 / 발급·결제 메뉴 2번 / 인쇄 메뉴 3번",
    "인쇄: 선택한 발급·결제 명단 / 발급순·빠른 인쇄 선택",
    ""


)
MENU_ITEMS = (
    "전용 엣지 열기",
    "등기 발급·결제",
    "인쇄(순서대로/빠르게)",
    "진행 현황 조회",
    "미열람·미발급 목록 대조",
    "예전 미확인 결제 시도 검토",
    "선불지급수단 정보 입력",
    "실행 중 작업에 일반 중단 요청",
    "예전 테스트 파일 보관 정리",
)
# ===== 사용자 문구 수정 끝 =====
# 아래 함수·메뉴 번호 연결·자료 경로·복구 연결 코드는 수정하지 마세요.


def run_printing():
    import ctypes
    import traceback

    require(
        bool(ctypes.windll.shell32.IsUserAnAdmin()),
        "인쇄는 관리자 권한 실행이 필요합니다. "
        "기존 배치파일을 관리자 권한으로 다시 실행하세요.",
    )
    import iros_print_range as printing

    require(
        printing.core.ROOT.resolve() == DATA_ROOT.resolve(),
        "등록·결제와 인쇄의 자료 폴더가 다릅니다. 실행하지 않습니다.",
    )
    print("\n기존 인쇄 시도 기록을 유지한 채 검증된 인쇄 기능을 실행합니다.")
    print("선택한 명단의 결제 기록·사이트 목록·기존 인쇄 이력을 대조합니다.")
    try:
        printing.main()
    except (StopWork, KeyboardInterrupt):
        raise
    except Exception:
        traceback.print_exc()
        raise StopWork(
            "인쇄 오류로 중단했습니다. 시도 기록을 보존합니다. "
            "다시 출력하지 말고 오류 내용을 확인하세요."
        ) from None


def results_audit_menu():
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


def main():
    if not workbook_session.start():
        return
    while True:
        notice_recovery.show_pending()
        try:
            print("\n" + "=" * 50)
            print(MENU_TITLE)
            print("기존 자료 위치:", DATA_ROOT)
            workbook_session.display()
            print("=" * 50)

            for notice in MENU_NOTICE:
                print(notice)

            for (number, label) in enumerate(workbook_session.menu_items(MENU_ITEMS), 1):
                print(f"{number}. {label}")
            print("0. 종료")

            choice = input("\n번호: ").strip()

            if choice == "0":
                print("프로그램을 종료합니다.")
                return

            actions = {
                '1': open_edge,
                '2': run_work,
                '3': run_printing,
                '4': preview,
                '5': workbook_session.change,
                '6': results_audit_menu,
                '7': review_old_attempts,
                '9': STORE.request_stop,
                '10': archive_old,
            }

            if choice == "8":
                with STORE.locked():
                    from iros_credentials import (
                        main as credentials_main,
                    )
                    credentials_main()

            elif choice in actions:
                actions[choice]()

                if choice == "9":
                    print(
                        "중단 요청 완료. 현재 건 확인·기록 후 "
                        "새 주소 또는 결제 전에 멈춥니다."
                    )

            else:
                print("메뉴 번호를 확인하세요.")
                continue

            print("\n메인 메뉴로 돌아갑니다.")

        except KeyboardInterrupt:
            print("\n현재 작업을 중단하고 메뉴로 돌아갑니다.")
            print(
                "등록·결제·인쇄 도중이었다면 결과를 먼저 확인하세요. "
                "자동 재시도하지 않습니다."
            )

        except StopWork as error:
            print("\n작업 중단:", error)
            print("자동 재등록·재결제·재출력하지 않습니다.")
            print("기록을 지우지 말고 현재 화면을 확인하세요.")

        except Exception as error:
            popup_inspection_fix.report(error)
            print("\n작업을 완료하지 못했습니다.")
            print("오류 종류:", type(error).__name__)
            print(
                "현재 화면·진행 기록을 확인하세요. "
                "자동 재시도하지 않습니다."
            )
            print(
                "비밀값 보호를 위해 오류 원문은 출력하지 않습니다."
            )


if __name__ == "__main__":
    import sys

    # 복구 모듈이 현재 실행 중인 프로그램을 그대로 사용합니다.
    sys.modules["iros_app"] = sys.modules[__name__]

    import iros_recovery as recovery

    recovery.Site.basket = recovery.stable_basket
    recovery.Site.click = recovery.typed_click

    for method, label in (
        ("search", "검색"),
        ("add_one", "등록"),
        ("prepare_payment", "결제 준비"),
        ("execute_payment", "결제 요청"),
        ("close_success_and_wait", "결제 결과 확인"),
    ):
        setattr(
            recovery.Site,
            method,
            recovery.track(
                label,
                getattr(recovery.Site, method),
            ),
        )

    def integrated_run_work():
        # 2번 작업을 시작할 때마다 선택한 엑셀을 기준으로 대조합니다.
        workbook_session.selected_excel()
        return recovery.run_work()

    run_work = integrated_run_work

    main()
"""결제 이력 없는 누락 등록을 이력 보존 후 한 번만 재시도합니다."""

import ast
import copy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys

from iros_store import require, read_json, save_json, now


def payment_snapshot(store):
    return {
        str(path): (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            read_json(path),
        )
        for path in store.payment_files()
    }


def check_unpaid(store, path, ledger, record, payments):
    number = record.get("property_number")

    require(number, "미확인 등록의 고유번호가 없습니다.")

    require(
        not record.get("registration_retry_history"),
        f"{record['row']}행은 자동 등록 재시도를 이미 사용했습니다. "
        "기록을 확인하세요.",
    )

    require(
        not any(
            record.get(key)
            for key in (
                "registered_site_address",
                "registered_at",
                "payment_status",
                "payment_batch_id",
                "payment_confirmed_at",
                "site_payment_time",
                "paid_site_address",
            )
        ),
        "등록 확인 또는 결제 관련 기록이 있습니다. "
        "자동 복원하지 않습니다.",
    )

    require(
        not store.unresolved(),
        "미확인 결제가 있습니다. 승인 대조가 먼저 필요합니다.",
    )

    for _, batch in payments.values():
        referenced = number in json.dumps(
            batch, ensure_ascii=False
        )
        same_row = (
            batch.get("fingerprint") == ledger.get("fingerprint")
            and record["row"] in batch.get("rows", [])
        )

        require(
            not referenced and not same_row,
            f"{record['row']}행과 관련된 결제 시도 기록이 있습니다. "
            "재등록하지 않습니다.",
        )

    for other_path in store.records.glob("*.json"):
        other = read_json(other_path)

        require(
            isinstance(other.get("records"), list),
            "진행 기록 형식이 다릅니다.",
        )

        for candidate in other["records"]:
            if (
                other_path.resolve() == path.resolve()
                and candidate.get("row") == record["row"]
            ):
                continue

            require(
                candidate.get("property_number") != number,
                "다른 행 또는 엑셀 기록에도 같은 고유번호가 있습니다. "
                "자동 복원하지 않습니다.",
            )


def reconcile(original, site, test=False):
    if test:
        return original(site, test=True)

    import iros_app as app
    import iros_recovery as recovery

    # 기존 recover_state의 업무 잠금 안에서 호출됩니다.
    items = site.basket()

    require(
        recovery.check_snapshot(items),
        "실제 결제대상목록과 기록이 다릅니다.",
    )

    numbers = {item["number"] for item in items}

    missing = [
        (path, ledger, record)
        for path, ledger, record in recovery.records()
        if record.get("status") == "등록 진행 중"
        and record.get("property_number") not in numbers
    ]

    if not missing:
        return original(site, test=False)

    require(
        len(missing) == 1,
        "미확인 등록이 여러 건입니다. 자동 복원하지 않습니다.",
    )

    path, ledger, record = missing[0]

    require(
        read_json(path) == ledger,
        "대조 중 진행 기록이 바뀌었습니다.",
    )

    payments = payment_snapshot(app.STORE)
    check_unpaid(app.STORE, path, ledger, record, payments)

    # 로딩 중 잠깐 사라진 항목을 미등록으로 판단하지 않도록 재확인합니다.
    for _ in range(3):
        require(
            not app.STORE.stop_requested(),
            "중단 요청으로 등록 복원을 멈춥니다.",
        )
        site.page.wait_for_timeout(1000)

        if site.basket() != items:
            return original(site, test=False)

    require(
        read_json(path) == ledger,
        "대조 중 진행 기록이 바뀌었습니다.",
    )
    require(
        payment_snapshot(app.STORE) == payments,
        "대조 중 결제 기록이 바뀌었습니다.",
    )

    check_unpaid(app.STORE, path, ledger, record, payments)

    require(
        site.basket() == items,
        "복원 직전 결제대상목록이 바뀌었습니다.",
    )

    backup = (
        app.DATA_ROOT
        / "iros_recovery"
        / "registration_retry_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    backup.mkdir(parents=True)

    raw = path.read_bytes()

    require(
        json.loads(raw.decode("utf-8-sig")) == ledger,
        "복원 직전 기록이 바뀌었습니다.",
    )

    (backup / path.name).write_bytes(raw)
    previous = copy.deepcopy(record)

    record.setdefault("registration_retry_history", []).append({
        "at": now(),
        "reason": (
            "결제 시도 이력 없음·"
            "실제 결제대상목록 반복 대조 후 부재"
        ),
        "previous_record": previous,
        "basket_numbers": sorted(numbers),
        "backup": str(backup / path.name),
    })

    record.update(status="미처리", updated_at=now())
    save_json(path, ledger)

    print(
        f"{record['row']}행 / {record['property_number']} → "
        "기존 이력 보존, 등록 재시도 1회 허용"
    )
    print("기존 기록 백업:", backup)

    # 실제 등록·결제는 기존 작업 함수가 승인된 범위 안에서 수행합니다.
    return original(site, test=False)


def install():
    path = Path(__file__).resolve().with_name("iros_recovery.py")
    raw = path.read_bytes()
    source = raw.decode("utf-8-sig").replace("\r\n", "\n")

    marker = "missing_registration_fix.reconcile("

    if marker in source:
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    tree = ast.parse(source)
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "reconcile"
    ]

    require(
        len(functions) == 1,
        "등록 대조 함수 구조가 다릅니다. 파일을 변경하지 않습니다.",
    )

    node = functions[0]
    lines = source.splitlines(keepends=True)

    require(
        lines[node.lineno - 1].strip()
        == "def reconcile(site, test=False):",
        "등록 대조 함수 형식이 다릅니다.",
    )

    lines[node.lineno - 1:node.lineno] = [
        "def reconcile(site, test=False):\n",
        "    return missing_registration_fix.reconcile("
        "_reconcile_without_missing_retry, site, test=test)\n\n",
        "def _reconcile_without_missing_retry(site, test=False):\n",
    ]

    updated = "".join(lines)

    imports = [
        node
        for node in ast.parse(updated).body
        if isinstance(node, ast.ImportFrom)
        and node.module == "iros_store"
    ]

    require(len(imports) == 1, "가져오기 구조가 다릅니다.")

    lines = updated.splitlines(keepends=True)
    index = imports[0].lineno - 1
    lines[index:index] = [
        "import iros_missing_registration_fix "
        "as missing_registration_fix\n"
    ]

    updated = "".join(lines)
    compile(updated, str(path), "exec")

    backup = (
        path.parent
        / "missing_registration_fix_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    backup.mkdir(parents=True)
    (backup / path.name).write_bytes(raw)

    require(
        path.read_bytes() == raw,
        "확인 중 파일이 바뀌었습니다.",
    )

    temporary = path.with_name(path.name + ".missing_tmp")
    temporary.write_text(updated, encoding="utf-8")
    os.replace(temporary, path)

    print("결제 이력 없는 누락 등록의 1회 복구 연결 완료.")
    print("원본 백업:", backup)
    print("설치 단계에서는 기존 업무 기록을 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_missing_registration_fix.py --install"
        )
"""대상 확인 후 탐색 종료와 정상 인쇄 후 위치 계산."""

import ast
from datetime import datetime
import math
import os
from pathlib import Path
import sys

import iros_print_loading_fix as print_loading_fix
from iros_store import require, StopWork


def collect(pages, total, wanted):
    return print_loading_fix.scan(pages, total, wanted)


def prepare(pages, targets, total, verify, finder, recovered=None):
    wanted = [record["property_number"] for record in targets]
    items = None

    if recovered is not None:
        import iros_print_one as core

        fingerprint, dates, saved_total, saved_items = recovered
        page, observed = pages.read()
        offset = (page - 1) * 10
        saved_page = list(saved_items.items())[offset:offset + 10]
        if (
            fingerprint == core.FINGERPRINT
            and dates == tuple(pages.dates)
            and saved_total == observed["total"] == total == len(saved_items)
            and saved_page == list(observed["items"].items())
            and all(number in saved_items for number in wanted)
        ):
            items = saved_items
            print(f"복구 탐색 결과 재사용: 인쇄 대상 {len(wanted)}건")
        else:
            print("복구 탐색 결과를 대조하지 못해 이번 대상을 탐색합니다.")

    if items is None:
        items = collect(pages, total, wanted)

    for record in targets:
        number = record["property_number"]
        verify(number, items[number], record)

    _, observed = pages.read()

    require(
        observed["total"] == total,
        "대상 확인 후 전체 건수가 바뀌었습니다.",
    )

    finder.numbers = list(items)
    finder.known_total = total
    finder.last_target = None

    return items


def find(finder, pages, targets, number, expected_total, verify):
    selected = [
        record["property_number"]
        for record in targets
    ]

    require(
        selected.count(number) == 1,
        "승인한 인쇄 대상에 고유번호가 없거나 중복됩니다.",
    )

    remaining = targets[selected.index(number):]
    numbers = getattr(finder, "numbers", None)
    known_total = getattr(finder, "known_total", None)
    previous = getattr(finder, "last_target", None)

    if numbers is not None:
        if known_total is None:
            numbers = None

        elif (
            expected_total == known_total - 1
            and previous in numbers
        ):
            # 정상 처리된 항목을 제거하면 뒤의 위치가 자동으로 당겨집니다.
            numbers.remove(previous)
            finder.known_total = expected_total
            finder.last_target = None

        elif expected_total != known_total:
            numbers = None

        elif previous is not None and previous != number:
            raise StopWork(
                "이전 인쇄의 전체 1건 감소를 확인하지 못했습니다. "
                "다음 건을 인쇄하지 않습니다."
            )

    finder.numbers = numbers

    for attempt in range(2):
        if numbers is None:
            prepare(
                pages,
                remaining,
                expected_total,
                verify,
                finder,
            )
            numbers = finder.numbers

        require(
            number in numbers,
            f"{number}: 확인된 대상 위치가 없습니다. "
            "인쇄하지 않습니다.",
        )

        position = numbers.index(number)
        destination = position // 10 + 1
        snapshot = pages.go(destination, expected_total)

        start = (destination - 1) * 10
        expected = numbers[start:start + 10]
        actual = list(snapshot["items"])

        # 미탐색 항목이 페이지 끝으로 들어오는 정상적인 이동은 허용합니다.
        if (
            snapshot["total"] == expected_total
            and expected
            and actual[:len(expected)] == expected
            and number in snapshot["items"]
        ):
            finder.last_target = number
            finder.known_total = expected_total

            print(
                f"대상 위치: {position + 1}/{expected_total}번째 / "
                f"{destination}페이지 / 고유번호 {number}"
            )
            return destination, snapshot

        numbers = None
        finder.numbers = None
        finder.last_target = None

        if attempt == 0:
            print(
                "예상 위치와 실제 목록 불일치 → "
                "남은 대상 위치 재탐색"
            )

    raise StopWork(
        "위치 재탐색 후에도 실제 목록과 다릅니다. "
        "인쇄하지 않습니다."
    )


def install():
    path = Path(__file__).resolve().with_name("iros_print_range.py")
    raw = path.read_bytes()
    source = raw.decode("utf-8-sig").replace("\r\n", "\n")

    if "early_scan.find(find_backwards" in source:
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    tree = ast.parse(source)

    main = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "main"
    )

    finders = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.FunctionDef)
        and node.name == "find_backwards"
    ]

    require(
        len(finders) == 1,
        "발급순 위치 탐색 구조가 다릅니다. "
        "파일을 변경하지 않습니다.",
    )

    finder = finders[0]

    require(
        [arg.arg for arg in finder.args.args]
        == ["number", "expected_total"],
        "위치 탐색 함수 인수가 다릅니다.",
    )

    scan_expression = ast.dump(
        ast.parse("pages.scan(total)", mode="eval").body
    )
    start_expression = ast.dump(
        ast.parse(
            "pages.go(math.ceil(total / 10), total)",
            mode="eval",
        ).body
    )

    inspection = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "items"
        and ast.dump(node.value) == scan_expression
    ]

    starts = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.Expr)
        and ast.dump(node.value) == start_expression
    ]

    require(
        len(inspection) == 1 and len(starts) == 1,
        "검사·실제 인쇄 시작 구조가 다릅니다. "
        "파일을 변경하지 않습니다.",
    )

    imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.module == "iros_store"
    ]

    require(len(imports) == 1, "가져오기 구조가 다릅니다.")

    indent = " " * finder.col_offset

    changes = [(
        finder.lineno - 1,
        finder.end_lineno,
        indent + "def find_backwards(number, expected_total):\n"
        + indent
        + "    return early_scan.find("
        "find_backwards, pages, targets, number, "
        "expected_total, verify_target)\n",
    )]

    node = inspection[0]
    changes.append((
        node.lineno - 1,
        node.end_lineno,
        " " * node.col_offset
        + "items = early_scan.collect(pages, total, "
        '[record["property_number"] for record in targets])\n',
    ))

    node = starts[0]
    changes.append((
        node.lineno - 1,
        node.end_lineno,
        " " * node.col_offset
        + "early_scan.prepare("
        "pages, targets, total, verify_target, find_backwards)\n",
    ))

    changes.append((
        imports[0].lineno - 1,
        imports[0].lineno - 1,
        "import iros_print_early_scan as early_scan\n",
    ))

    lines = source.splitlines(keepends=True)

    for first, last, replacement in sorted(changes, reverse=True):
        lines[first:last] = replacement.splitlines(keepends=True)

    updated = "".join(lines).replace(
        "빠른 검사: 전체 목록을 한 번만 읽습니다.",
        "대상 검사: 이번 대상이 모두 확인되면 탐색을 종료합니다.",
    )

    compile(updated, str(path), "exec")

    backup = (
        path.parent
        / "print_early_scan_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    backup.mkdir(parents=True)
    (backup / path.name).write_bytes(raw)

    require(
        path.read_bytes() == raw,
        "확인 중 파일이 바뀌었습니다.",
    )

    temporary = path.with_name(path.name + ".early_scan_tmp")
    temporary.write_text(updated, encoding="utf-8")
    os.replace(temporary, path)

    print("대상 확인 후 탐색 종료·인쇄 후 위치 계산 설치 완료.")
    print("원본 백업:", backup)
    print("기존 인쇄 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_print_early_scan.py --install"
        )
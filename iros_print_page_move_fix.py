"""실제 페이지 번호와 목록 변경으로 페이지 이동을 확인합니다."""

import ast
from datetime import datetime
import math
import os
from pathlib import Path
import sys
import time

from iros_store import require, StopWork


def group_button(frame, forward):
    name = "다음 목록 페이지" if forward else "이전 목록 페이지"
    named = frame.get_by_role("link", name=name, exact=True).or_(
        frame.get_by_role("button", name=name, exact=True)
    )
    # 버튼 이름이 아이콘의 대체 텍스트나 툴팁으로 제공될 수 있습니다.
    for tag in ("a", "button"):
        named = named.or_(frame.locator(
            f'{tag}[title="{name}"], '
            f'{tag}:has(img[alt="{name}"]), '
            f'{tag}:has(img[title="{name}"])'
        ))

    visible = [control for control in named.all() if control.is_visible()]
    require(len(visible) <= 1, f"{name} 버튼이 여러 개입니다.")
    if visible:
        control = visible[0]
        if control.is_enabled() and control.get_attribute("aria-disabled") != "true":
            return control
    return None


def move(pages, target, total, program, core):
    import iros_print_loading_fix as loading

    last = max(1, math.ceil(total / 10))
    require(1 <= target <= last, "페이지 범위 오류")
    seen = set()

    for _ in range(last * 2 + 5):
        loading.wait_ready(pages, program, core)
        current, before = pages.read()

        require(
            before["total"] == total,
            "이동 중 전체 건수가 변경됐습니다.",
        )

        if current == target:
            return before

        labels = pages.labels()
        group = tuple(sorted(labels))
        state = (current, group)

        require(
            group and current in labels and state not in seen,
            "페이지 번호 묶음이 없거나 이동이 반복됐습니다. "
            "인쇄하지 않습니다.",
        )
        seen.add(state)

        forward = target > current
        goal = None

        if target in labels:
            goal = target
            control = labels[target]

        else:
            control = None
            if abs(target - current) > 1:
                control = group_button(pages.frame, forward)
            if control is None:
                edge = max(group) if forward else min(group)

                if (
                    (forward and edge > current)
                    or (not forward and edge < current)
                ):
                    # 묶음 이동 버튼을 찾지 못하면 기존 이동을 사용합니다.
                    goal = edge
                    control = labels[edge]

                else:
                    suffix = "next_btn" if forward else "prev_btn"
                    identifier = (
                        core.PREFIX
                        + "pgl_nview_nissue_list_"
                        + suffix
                    )

                    control = pages.frame.locator(
                        f'li[id="{identifier}"]'
                    )

                    require(
                        control.count() == 1 and control.is_visible(),
                        "이동 버튼 확인 실패",
                    )

                    children = [
                        item
                        for item in control.locator("a, button").all()
                        if item.is_visible()
                    ]

                    require(
                        len(children) <= 1,
                        "이동 버튼 구조가 다릅니다.",
                    )

                    if children:
                        control = children[0]

        require(
            control.is_enabled()
            and control.get_attribute("aria-disabled") != "true",
            "이동 버튼을 사용할 수 없습니다.",
        )

        started = time.monotonic()
        warned = False

        def progress():
            nonlocal warned
            elapsed = time.monotonic() - started
            if elapsed >= loading.WAIT_SECONDS:
                raise loading.LoadingTimeout(f"{current}/{target} 페이지 이동 30초 초과")
            if elapsed >= 10 and not warned:
                print(f"사이트 로딩 대기… {current}/{target} (10/30초)")
                warned = True

        loading.click(pages, control, program, core, progress=progress)

        while True:
            progress()
            program.check_running(pages.frame, pages.events)

            require(
                pages.date_values() == pages.dates,
                "조회 날짜가 변경됐습니다.",
            )

            actual, after = pages.read(progress=progress)
            progress()

            require(
                after["total"] == total,
                "이동 중 전체 건수가 변경됐습니다.",
            )

            if (
                actual != current
                and list(after["items"]) != list(before["items"])
            ):
                require(
                    1 <= actual <= last
                    and (actual > current if forward else actual < current),
                    "실제 페이지가 요청 방향 또는 전체 범위와 일치하지 않습니다.",
                )
                require(
                    goal is None or actual == goal,
                    "선택한 페이지 번호와 실제 이동 결과가 다릅니다.",
                )

                denominator = last if getattr(pages, "_active_scan", None) else target
                scanning = getattr(pages, "_active_scan", None) is not None
                label = "스캔중" if scanning else "이동중"
                denominator = last if scanning else target
                print(f"{label} {actual}/{denominator}")
                if actual == target:
                    return after

                break

            pages.frame.page.wait_for_timeout(500)


    raise StopWork(
        "목표 페이지까지의 이동 횟수를 초과했습니다. "
        "인쇄하지 않습니다."
    )


def install():
    path = Path(__file__).resolve().with_name("iros_print_range.py")
    raw = path.read_bytes()
    source = raw.decode("utf-8-sig").replace("\r\n", "\n")

    if "page_move_fix.move(self, target, total" in source:
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    require(
        "print_loading_fix.go(" in source,
        "먼저 iros_print_loading_fix.py --install을 적용해주세요.",
    )

    tree = ast.parse(source)

    cls = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == "Pages"
    )

    methods = [
        node
        for node in cls.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_go_without_loading_recovery"
    ]

    require(
        len(methods) == 1,
        "페이지 이동 함수 구조가 다릅니다. 파일을 변경하지 않습니다.",
    )

    method = methods[0]

    require(
        [arg.arg for arg in method.args.args]
        == ["self", "target", "total"],
        "페이지 이동 함수 인수가 다릅니다.",
    )

    replacement = (
        "    def _go_without_loading_recovery(self, target, total):\n"
        "        return page_move_fix.move("
        "self, target, total, program, core)\n"
    )

    lines = source.splitlines(keepends=True)
    lines[method.lineno - 1:method.end_lineno] = (
        replacement.splitlines(keepends=True)
    )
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
        "import iros_print_page_move_fix as page_move_fix\n"
    ]

    updated = "".join(lines)
    compile(updated, str(path), "exec")

    backup = (
        path.parent
        / "print_page_move_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    backup.mkdir(parents=True)
    (backup / path.name).write_bytes(raw)

    require(
        path.read_bytes() == raw,
        "확인 중 파일이 바뀌었습니다.",
    )

    temporary = path.with_name(path.name + ".page_move_tmp")
    temporary.write_text(updated, encoding="utf-8")
    os.replace(temporary, path)

    print("실제 페이지 번호·목록 기준 이동 확인 설치 완료.")
    print("원본 백업:", backup)
    print("탐색 체크포인트와 기존 인쇄 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_print_page_move_fix.py --install"
        )
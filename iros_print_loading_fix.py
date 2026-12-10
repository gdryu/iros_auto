"""인쇄 목록 로딩 대기·화면 복구·성공 페이지 체크포인트."""

import ast
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from urllib.parse import urlsplit

from iros_store import require, StopWork
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import TimeoutError as BrowserTimeout


WAIT_SECONDS = 30
LOADER = '[id^="___processbar"], .w2modal[id*="processbar"]'


class LoadingTimeout(StopWork):
    pass


class CheckpointChanged(StopWork):
    pass


class FrameRef:
    def __init__(self, frame):
        self.current = frame

    def __getattr__(self, name):
        return getattr(self.current, name)


def frame_ref(frame):
    return frame if isinstance(frame, FrameRef) else FrameRef(frame)


def wait_ready(pages, program, core, progress=None):
    started = time.monotonic()
    seen = False
    clear = 0
    next_log = 10

    while True:
        if progress is not None:
            progress()
        program.check_running(pages.frame, pages.events)
        busy = False

        for frame in pages.frame.page.frames:
            if (
                frame.is_detached()
                or urlsplit(frame.url).hostname not in core.HOSTS
            ):
                continue

            if any(
                item.is_visible()
                for item in frame.locator(LOADER).all()
            ):
                busy = True

        if not busy:
            if not seen:
                return
            clear += 1
            if clear >= 2:
                return
        else:
            seen = True
            clear = 0

        elapsed = time.monotonic() - started

        if elapsed >= WAIT_SECONDS:
            raise LoadingTimeout(
                "사이트 로딩막이 제한 시간 안에 사라지지 않았습니다."
            )

        if progress is None and elapsed >= next_log:
            print(
                f"사이트 로딩 대기… "
                f"{int(elapsed)}/{WAIT_SECONDS}초"
            )
            next_log = elapsed + 10

        pages.frame.page.wait_for_timeout(250)


def click(pages, control, program, core, progress=None):
    control.click(timeout=10000)
    wait_ready(pages, program, core, progress=progress)


def labels(pages, program, core):
    wait_ready(pages, program, core)
    prefix = core.PREFIX + "pgl_nview_nissue_list_page_"
    result = {}

    for item in pages.frame.locator(
        f'a[id^="{prefix}"]'
    ).all():
        if not item.is_visible():
            continue

        text = item.inner_text().strip()

        if text.isdigit():
            identifier = item.get_attribute("id")

            require(
                identifier == prefix + text,
                "페이지 번호와 이동 요소 ID가 다릅니다.",
            )
            require(
                int(text) not in result,
                "페이지 번호가 중복됩니다.",
            )

            # 순서가 바뀌는 first/nth 대신 실제 페이지 ID 사용
            result[int(text)] = pages.frame.locator(
                f'a[id="{identifier}"]'
            )

    return result


def retryable(error):
    notice = sys.modules.get("iros_notice_recovery")
    notice_type = getattr(notice, "NoticeRecovery", None)

    if isinstance(notice_type, type) and isinstance(error, notice_type):
        return True

    if isinstance(error, (LoadingTimeout, BrowserTimeout)):
        return True

    if isinstance(error, BrowserError):
        return any(
            word in str(error).lower()
            for word in (
                "execution context was destroyed",
                "frame was detached",
                "frame has been detached",
                "element is not attached",
                "cannot find context",
                "net::err_timed_out",
                "net::err_connection_reset",
                "net::err_connection_closed",
                "net::err_network_changed",
                "net::err_internet_disconnected",
            )
        )

    return isinstance(error, StopWork) and any(
        word in str(error)
        for word in (
            "화면 이동 확인 시간 초과",
            "부동산 열람·발급 메뉴: 메뉴 이동 실패.",
            "미열람·미발급: 메뉴 이동 실패.",
            "미열람·미발급 목록을 확인하지 못했습니다",
            "페이지 번호 또는 목록 갱신을 확인하지 못했습니다",
            "페이지 번호와 목록 항목 수를 안정적으로 확인하지 못했습니다",
            "30초 안에 안정된 목록을 읽지 못했습니다",
            "페이지 번호 묶음이 없거나 이동이 반복됐습니다",
        )
    )


def boundary(pages, data, navigate):
    saved = data["pages"]

    if not saved:
        return True

    for index in sorted({0, len(saved) - 1}):
        entry = saved[index]
        actual = navigate(
            entry["page"], data["context"]["total"]
        )

        if (
            actual["total"] != data["context"]["total"]
            or list(actual["items"].items())
            != list(entry["items"].items())
        ):
            return False

    return True


def select_print_three_months(pages, program, core):
    from datetime import date

    wait_ready(pages, program, core)
    buttons = [
        button for button in pages.frame.get_by_text("최근3개월", exact=True).all()
        if button.is_visible()
    ]
    require(
        len(buttons) == 1 and buttons[0].is_enabled(),
        "인쇄목록의 최근3개월 버튼을 확인하지 못했습니다.",
    )
    click(pages, buttons[0], program, core)

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        program.check_running(pages.frame, pages.events)
        dates = pages.date_values()
        try:
            start, end = (
                date.fromisoformat(value.strip().replace(".", "-"))
                for value in dates
            )
        except ValueError:
            pass
        else:
            if 88 <= (end - start).days <= 93:
                return dates
        pages.frame.page.wait_for_timeout(250)

    raise StopWork("최근3개월 선택 후 결제일자를 확인하지 못했습니다.")


def initialize_print_list(pages, program, core):
    from iros_results_period import ensure_period

    pages.dates = ensure_period(pages.frame, pages.events)


def restore(pages, total, program, core, prepare, *, handle_current_notice=True, reload_current=False):
    program.check_running(pages.frame, pages.events)

    require(
        not core.native_windows(),
        "인쇄 프로그램이 열려 있습니다. 페이지 복구를 중단합니다.",
    )

    page = pages.frame.page

    require(
        urlsplit(page.url).hostname in core.HOSTS,
        "인터넷등기소 화면이 아닙니다.",
    )

    browser = page.context.browser
    require(
        browser is not None,
        "기존 브라우저 연결을 확인하지 못했습니다.",
    )

    notice = sys.modules.get("iros_notice_recovery")

    if handle_current_notice and notice is not None:
        notice.handle_browser(browser, recovering=True)

    def reload_list(current):
        reload_or_home(current, reload_current)
        if notice is not None:
            notice.handle_browser(browser, recovering=True)

    new_frame = prepare(
        browser,
        batch=getattr(pages, "_print_batch", None),
        events=pages.events,
        recover_action=reload_list,
    )

    pages.frame.current = (
        new_frame.current
        if isinstance(new_frame, FrameRef)
        else new_frame
    )

    wait_ready(pages, program, core)

    if pages.date_values() != pages.dates:
        select_print_three_months(pages, program, core)

    for part, value in zip(("st", "ed"), pages.dates):
        field = pages.frame.locator(
            f'[id="{core.PREFIX}ica_bpay_{part}_date_input"]'
        )

        require(
            field.count() == 1 and field.is_visible(),
            "조회 기간 필드를 복구하지 못했습니다.",
        )

        if field.input_value() != value:
            require(
                field.is_editable(),
                "조회 기간을 자동 복원할 수 없습니다. "
                "기존 기간을 확인하세요.",
            )
            field.fill(value)
            field.press("Tab")

    require(
        pages.date_values() == pages.dates,
        "복구 후 조회 기간이 원래와 다릅니다.",
    )

    # 인쇄 후 콜백 대신 처음 보관한 기본 조회 함수 사용
    pages._navigation_refresh(pages.frame, pages.events)
    wait_ready(pages, program, core)

    _, snapshot = pages.read()

    require(
        snapshot["total"] in (total if isinstance(total, tuple) else (total,)),
        "복구 후 전체 건수가 변경됐습니다. "
        "이전 탐색 결과를 사용하지 않습니다.",
    )

    active = getattr(pages, "_active_scan", None)

    if active and not boundary(
        pages,
        active["data"],
        pages._go_without_loading_recovery,
    ):
        raise CheckpointChanged(
            "복구 후 저장된 페이지 내용이 변경됐습니다."
        )


def screen_action(action, batch=None, on_error=None):
    attempt = 0
    while True:
        if attempt and batch is not None:
            batch.consume()
        try:
            result = action(attempt)
        except (StopWork, BrowserError) as error:
            if not retryable(error):
                raise
            if on_error is not None:
                on_error(error)
            if batch is not None:
                batch.note(error)
                batch.record_error(error, navigation=True)
            elif attempt >= 2:
                raise
            attempt += 1
        else:
            if batch is not None:
                batch.clear_navigation_error()
            return result


def open_frame(browser, prepare, core, batch):
    def action(attempt):
        if attempt:
            require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
            require(not core.native_windows(), "기존 인쇄창 상태를 확인해야 합니다.")
            tabs = [
                page for context in browser.contexts for page in context.pages
                if not page.is_closed()
            ]
            require(
                len(tabs) == 1 and urlsplit(tabs[0].url).hostname in core.HOSTS,
                "인쇄에 사용한 인터넷등기소 탭을 확인할 수 없습니다.",
            )
            return prepare(
                browser, batch=batch,
                recover_action=lambda page: reload_or_home(page, attempt == 1),
            )
        return prepare(browser, batch=batch)

    return screen_action(action, batch)


def reload_or_home(page, reload_current):
    if reload_current:
        print("화면 복구: 현재 화면 새로고침")
        page.reload(wait_until="domcontentloaded", timeout=30000)
    else:
        print("화면 복구: 메인 복귀 후 목록 다시 열기")
        page.goto(
            "https://www.iros.go.kr/index.jsp",
            wait_until="domcontentloaded",
            timeout=60000,
        )


def restore_with_retry(
    pages, total, program, core, prepare, *, handle_current_notice=True, refresh_first=False
):
    def action(attempt):
        return restore(
            pages, total, program, core, prepare,
            handle_current_notice=handle_current_notice,
            reload_current=attempt == (0 if refresh_first else 1),
        )

    return screen_action(action, getattr(pages, "_print_batch", None))


def go(pages, target, total, original, program, core, prepare):
    batch = getattr(pages, "_print_batch", None)

    def action(attempt):
        if attempt:
            restore(pages, total, program, core, prepare, reload_current=attempt == 1)
        wait_ready(pages, program, core)
        return original(target, total)

    def failed(error):
        active = getattr(pages, "_active_scan", None)
        if active:
            active["data"]["failed_page"] = target
            active["data"]["updated_at"] = core.now()
            core.save_json(active["path"], active["data"])
        program.support.diagnose(pages.frame, "page_navigation", error)

    return screen_action(action, batch, on_error=failed)


def valid_checkpoint(data, context):
    if (
        not isinstance(data, dict)
        or data.get("context") != context
        or data.get("completed") is not False
    ):
        return False

    entries = data.get("pages")

    if (
        not isinstance(entries, list)
        or len(entries) > math.ceil(context["total"] / 10)
    ):
        return False

    seen = set()

    for number, entry in enumerate(entries, 1):
        if (
            not isinstance(entry, dict)
            or entry.get("page") != number
            or not isinstance(entry.get("items"), dict)
        ):
            return False

        items = entry["items"]

        if (
            len(items)
            != min(10, context["total"] - (number - 1) * 10)
            or seen.intersection(items)
        ):
            return False

        if not all(
            isinstance(item, dict)
            for item in items.values()
        ):
            return False

        seen.update(items)

    return True


def scan(pages, total, wanted=None, program=None, core=None):
    if program is None:
        import iros_print_run as program
    if core is None:
        import iros_print_one as core

    require(
        type(total) is int and total >= 0,
        "전체 건수 형식 오류",
    )

    selected = None if wanted is None else list(wanted)

    if selected is not None:
        require(
            all(selected)
            and len(set(selected)) == len(selected),
            "인쇄 대상 고유번호 누락·중복",
        )
        if not selected:
            return {}

    context = {
        "fingerprint": core.FINGERPRINT,
        "dates": list(pages.dates),
        "total": total,
        "targets": None if selected is None else sorted(selected),
    }

    key = hashlib.sha256(
        json.dumps(
            context, sort_keys=True, ensure_ascii=False
        ).encode()
    ).hexdigest()

    path = (
        core.ROOT
        / "iros_print_scan_checkpoints"
        / f"{key}.json"
    )

    data = None

    if path.is_file():
        try:
            candidate = core.read_json(path)
        except (ValueError, OSError):
            candidate = None

        if valid_checkpoint(candidate, context):
            data = candidate

    previous = getattr(pages, "_active_scan", None)
    pages._active_scan = None

    try:
        if data and data["pages"]:
            print(
                f"저장된 탐색 1~{len(data['pages'])}페이지를 "
                "대조합니다."
            )

            if not boundary(pages, data, pages.go):
                shutil.copy2(
                    path,
                    path.with_name(
                        path.stem
                        + ".changed_"
                        + datetime.now().strftime("%H%M%S_%f")
                        + ".json"
                    ),
                )
                data = None
                print(
                    "저장된 목록 변경 감지 → "
                    "처음부터 다시 확인합니다."
                )

        if data is None:
            data = {
                "version": 1,
                "context": context,
                "pages": [],
                "completed": False,
                "created_at": core.now(),
            }

        print("탐색 체크포인트:", path)
        restarts = 0

        while True:
            pages._active_scan = {"data": data, "path": path}
            result = {}

            for entry in data["pages"]:
                result.update(entry["items"])

            if (
                selected is not None
                and set(selected) <= result.keys()
            ):
                data.update(
                    completed=True, updated_at=core.now()
                )
                core.save_json(path, data)
                print(
                    f"인쇄 대상 {len(selected)}건 확인 → "
                    f"{len(data['pages'])}페이지에서 탐색 종료"
                )
                return result

            number = len(data["pages"]) + 1

            if number > math.ceil(total / 10):
                if selected is not None:
                    raise StopWork(
                        "목록 끝까지 찾지 못한 인쇄 대상: "
                        + ", ".join(
                            sorted(set(selected) - result.keys())
                        )
                    )

                require(
                    len(result) == total,
                    "전체 항목 수를 대조하지 못했습니다.",
                )
                data.update(
                    completed=True, updated_at=core.now()
                )
                core.save_json(path, data)
                return result

            try:
                snapshot = pages.go(number, total)

            except CheckpointChanged:
                require(
                    restarts < 1,
                    "복구 중 목록 변경이 반복됩니다. "
                    "탐색 기록을 보존합니다.",
                )
                restarts += 1

                if path.is_file():
                    shutil.copy2(
                        path,
                        path.with_name(
                            path.stem
                            + ".changed_"
                            + datetime.now().strftime("%H%M%S_%f")
                            + ".json"
                        ),
                    )

                data = {
                    "version": 1,
                    "context": context,
                    "pages": [],
                    "completed": False,
                    "created_at": core.now(),
                }
                core.save_json(path, data)
                print(
                    "복구 후 목록 변경 감지 → "
                    "탐색 위치를 다시 확인합니다."
                )
                continue

            require(
                snapshot["total"] == total,
                "탐색 중 전체 건수가 변경됐습니다.",
            )
            require(
                len(snapshot["items"])
                == min(10, total - (number - 1) * 10),
                "페이지 항목 수가 다릅니다.",
            )
            require(
                not result.keys() & snapshot["items"].keys(),
                "페이지 간 고유번호가 중복됩니다.",
            )

            data["pages"].append({
                "page": number,
                "items": snapshot["items"],
            })
            data.update(
                updated_at=core.now(), failed_page=None
            )
            core.save_json(path, data)

    finally:
        pages._active_scan = previous


def function(tree, name):
    found = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == name
    ]
    require(
        len(found) == 1,
        f"{name} 함수 구조가 다릅니다. 파일을 변경하지 않습니다.",
    )
    return found[0]


def install():
    folder = Path(__file__).resolve().parent
    paths = {
        "iros_print_range.py": folder / "iros_print_range.py"
    }

    if (folder / "iros_print_early_scan.py").is_file():
        paths["iros_print_early_scan.py"] = (
            folder / "iros_print_early_scan.py"
        )

    originals = {
        name: path.read_bytes()
        for name, path in paths.items()
    }
    sources = {
        name: raw.decode("utf-8-sig").replace("\r\n", "\n")
        for name, raw in originals.items()
    }

    if "print_loading_fix.go(" in sources["iros_print_range.py"]:
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    for name, source in sources.items():
        tree = ast.parse(source)
        edits = []

        if name == "iros_print_range.py":
            cls = next(
                node
                for node in tree.body
                if isinstance(node, ast.ClassDef)
                and node.name == "Pages"
            )
            init = function(cls, "__init__")

            assignments = [
                node
                for node in init.body
                if isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Attribute)
                and node.targets[0].attr == "frame"
            ]
            require(
                len(assignments) == 1,
                "페이지 프레임 구조가 다릅니다.",
            )

            node = assignments[0]
            edits.append((
                node.lineno - 1,
                node.end_lineno,
                "        self.frame = "
                "print_loading_fix.frame_ref(frame)\n",
            ))
            edits.append((
                init.end_lineno,
                init.end_lineno,
                "        self._navigation_refresh = "
                "program.refresh_issue_list\n",
            ))

            move = function(cls, "go")

            require(
                source.splitlines()[move.lineno - 1].strip()
                == "def go(self, target, total):",
                "페이지 이동 구조가 다릅니다.",
            )

            edits.append((
                move.lineno - 1,
                move.lineno,
                "    def go(self, target, total):\n"
                "        return print_loading_fix.go("
                "self, target, total, "
                "self._go_without_loading_recovery, "
                "program, core, prepare_issue_frame)\n\n"
                "    def _go_without_loading_recovery("
                "self, target, total):\n",
            ))

            clicks = [
                node
                for node in ast.walk(move)
                if isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "click"
                and isinstance(node.value.func.value, ast.Name)
                and node.value.func.value.id == "control"
            ]
            require(
                len(clicks) == 1,
                "페이지 이동 클릭 구조가 다릅니다.",
            )

            node = clicks[0]
            edits.append((
                node.lineno - 1,
                node.end_lineno,
                " " * node.col_offset
                + "print_loading_fix.click("
                "self, control, program, core)\n",
            ))

            for method, call in (
                (
                    "scan",
                    "print_loading_fix.scan("
                    "self, total, program=program, core=core)",
                ),
                (
                    "labels",
                    "print_loading_fix.labels(self, program, core)",
                ),
            ):
                node = function(cls, method)
                arguments = (
                    "self, total" if method == "scan" else "self"
                )
                edits.append((
                    node.lineno - 1,
                    node.end_lineno,
                    f"    def {method}({arguments}):\n"
                    f"        return {call}\n",
                ))

            prepare = function(tree, "prepare_issue_frame")
            returns = [
                node
                for node in ast.walk(prepare)
                if isinstance(node, ast.Return)
                and isinstance(node.value, ast.Name)
                and node.value.id == "frame"
            ]
            require(
                len(returns) == 2,
                "인쇄 화면 연결 구조가 다릅니다.",
            )

            for node in returns:
                edits.append((
                    node.lineno - 1,
                    node.end_lineno,
                    " " * node.col_offset
                    + "return print_loading_fix.frame_ref(frame)\n",
                ))

        else:
            node = function(tree, "collect")
            edits.append((
                node.lineno - 1,
                node.end_lineno,
                "def collect(pages, total, wanted):\n"
                "    return print_loading_fix.scan("
                "pages, total, wanted)\n",
            ))

        lines = source.splitlines(keepends=True)
        for first, last, replacement in sorted(edits, reverse=True):
            lines[first:last] = replacement.splitlines(keepends=True)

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
            "import iros_print_loading_fix as print_loading_fix\n"
        ]
        sources[name] = "".join(lines)
        compile(sources[name], name, "exec")

    backup = (
        folder
        / "print_loading_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    backup.mkdir(parents=True)

    for name, path in paths.items():
        require(
            path.read_bytes() == originals[name],
            "확인 중 파일이 바뀌었습니다.",
        )
        (backup / name).write_bytes(originals[name])

    try:
        for name, path in paths.items():
            temporary = path.with_name(path.name + ".loading_tmp")
            temporary.write_text(sources[name], encoding="utf-8")
            os.replace(temporary, path)

    except BaseException:
        for name, path in paths.items():
            path.write_bytes(originals[name])
        raise

    print("로딩 대기·페이지 복구·탐색 체크포인트 설치 완료.")
    print("원본 백업:", backup)
    print("기존 인쇄 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_print_loading_fix.py --install"
        )
import ast
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit


def result_fields(frame, core):
    tab = frame.locator(
        f'[id="{core.PREFIX}tac_view_issue_tab_tab_nview_nissue_tabHTML"]'
    )
    fields = [
        frame.locator(f'[id="{core.PREFIX}ica_bpay_{part}_date_input"]')
        for part in ("st", "ed")
    ]
    if all(
        control.count() == 1 and control.is_visible()
        for control in [tab, *fields]
    ):
        return fields
    return None


def dates_from(fields):
    return tuple(field.input_value() for field in fields)


def is_recent_week(dates, explicitly_selected=False):
    try:
        start, end = (
            date.fromisoformat(value.strip().replace(".", "-"))
            for value in dates
        )
    except ValueError:
        return False

    today = datetime.now(timezone(timedelta(hours=9))).date()
    return (end - start).days in (6, 7) and (
        explicitly_selected or end == today
    )


def ensure_period(frame, events):
    import iros_print_loading_fix as loading
    import iros_print_one as core
    import iros_print_run as program

    core.require(
        urlsplit(frame.url).hostname in core.HOSTS,
        "인터넷등기소 목록 주소를 확인하지 못했습니다.",
    )
    fields = result_fields(frame, core)
    core.require(
        fields is not None,
        "미열람·미발급 결제일자 필드를 확인하지 못했습니다.",
    )
    dates = dates_from(fields)

    week_buttons = [
        button for button in frame.get_by_text("최근일주일", exact=True).all()
        if button.is_visible()
    ]
    marked = len(week_buttons) == 1 and any(
        week_buttons[0].get_attribute(attribute) == "true"
        for attribute in ("aria-pressed", "aria-selected")
    )
    if not is_recent_week(dates, marked):
        return dates

    program.check_running(frame, events)
    core.web_guard(frame)
    core.require(
        not core.native_windows(),
        "인쇄창이 열려 있어 조회 기간을 바꿀 수 없습니다.",
    )

    pages = SimpleNamespace(
        frame=frame,
        events=events,
        date_values=lambda: dates_from(fields),
    )
    loading.wait_ready(pages, program, core)
    before = program.stable_snapshot(frame, events)
    expected = loading.select_print_three_months(pages, program, core)
    query = [
        button for button in frame.get_by_text("조회", exact=True).all()
        if button.is_visible()
    ]
    core.require(
        len(query) == 1 and query[0].is_enabled(),
        "미열람·미발급 목록의 조회 버튼을 확인하지 못했습니다.",
    )
    loading.click(pages, query[0], program, core)

    deadline = time.monotonic() + loading.WAIT_SECONDS
    while True:
        loading.wait_ready(pages, program, core)
        snapshot = program.stable_snapshot(frame, events)
        core.require(
            dates_from(fields) == expected,
            "조회 후 결제일자가 변경됐습니다.",
        )
        if snapshot != before or time.monotonic() >= deadline:
            print(
                f"미열람·미발급 최근3개월 조회: "
                f"{expected[0]} ~ {expected[1]} / {snapshot['total']}건"
            )
            return expected
        frame.page.wait_for_timeout(250)


def ensure_page_period(page):
    import iros_print_one as core

    deadline = time.monotonic() + 30
    while True:
        frames = [
            frame for frame in page.frames
            if not frame.is_detached()
            and urlsplit(frame.url).hostname in core.HOSTS
            and result_fields(frame, core) is not None
        ]
        core.require(
            len(frames) <= 1,
            "미열람·미발급 목록을 한 개로 확인하지 못했습니다.",
        )
        if frames:
            return ensure_period(frames[0], [])

        core.require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
        core.require(
            time.monotonic() < deadline,
            "미열람·미발급 목록을 확인하지 못했습니다.",
        )
        page.wait_for_timeout(250)


def find_function(source, name):
    matches = [
        node for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    if len(matches) != 1:
        raise ValueError(f"{name} 함수 위치를 확인할 수 없습니다.")
    return matches[0]


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"수정 위치 확인 실패. {old.strip().splitlines()[0]}")
    return source.replace(old, new, 1)


def patch_app(source):
    fn = find_function(source, "navigate_site")
    lines = source.splitlines(keepends=True)
    lines[fn.lineno - 1] = replace_once(
        lines[fn.lineno - 1],
        "def navigate_site(browser, destination):",
        "def _navigate_site_before_results_period(browser, destination):",
    )
    lines[fn.end_lineno:fn.end_lineno] = ['''

def navigate_site(browser, destination):
    page = _navigate_site_before_results_period(browser, destination)
    if destination == "results":
        from iros_results_period import ensure_page_period

        ensure_page_period(page)
    return page
''']
    return "".join(lines)


def patch_range(source):
    fn = find_function(source, "prepare_issue_frame")
    lines = source.splitlines(keepends=True)
    body = "".join(lines[fn.lineno - 1:fn.end_lineno])
    body = replace_once(
        body, "app.navigate_site,", "app._navigate_site_before_results_period,"
    )
    lines[fn.lineno - 1:fn.end_lineno] = [body]
    return "".join(lines)


def patch_browser(source):
    source = replace_once(
        source,
        "                    program.stable_snapshot(frame, [])",
        "                    from iros_results_period import ensure_period\n\n"
        "                    ensure_period(frame, [])\n"
        "                    program.stable_snapshot(frame, [])",
    )
    return replace_once(
        source,
        '                or "알 수 없는 안내창입니다" in text',
        '                or "알 수 없는 안내창입니다" in text\n'
        '                or text.startswith("부동산 열람·발급 메뉴: 메뉴 이동 실패.")\n'
        '                or text.startswith("미열람·미발급: 메뉴 이동 실패.")',
    )


def patch_loading(source):
    fn = find_function(source, "initialize_print_list")
    lines = source.splitlines(keepends=True)
    old = "".join(lines[fn.lineno - 1:fn.end_lineno])
    if "select_print_three_months(pages" not in old or "_navigation_refresh" not in old:
        raise ValueError("기존 최근3개월 초기화 함수를 확인할 수 없습니다.")

    lines[fn.lineno - 1:fn.end_lineno] = ['''def initialize_print_list(pages, program, core):
    from iros_results_period import ensure_period

    pages.dates = ensure_period(pages.frame, pages.events)
''']
    source = "".join(lines)
    return replace_once(
        source,
        '            "화면 이동 확인 시간 초과",',
        '            "화면 이동 확인 시간 초과",\n'
        '            "부동산 열람·발급 메뉴: 메뉴 이동 실패.",\n'
        '            "미열람·미발급: 메뉴 이동 실패.",',
    )


def patch_one(source):
    fn = find_function(source, "find_frame")
    lines = source.splitlines(keepends=True)
    lines[fn.lineno - 1] = replace_once(
        lines[fn.lineno - 1],
        "def find_frame(browser):",
        "def _find_frame_before_results_period(browser):",
    )
    lines[fn.end_lineno:fn.end_lineno] = ['''

def find_frame(browser):
    from iros_results_period import ensure_period

    frame = _find_frame_before_results_period(browser)
    ensure_period(frame, [])
    return frame
''']
    return "".join(lines)


def install():
    folder = Path(__file__).resolve().parent
    patches = {
        "iros_app.py": patch_app,
        "iros_print_range.py": patch_range,
        "iros_print_browser_recovery.py": patch_browser,
        "iros_print_loading_fix.py": patch_loading,
        "iros_print_one.py": patch_one,
    }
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

        replaced = []
        try:
            for path in updates:
                (staged / path.name).replace(path)
                replaced.append(path)
        except OSError:
            for path in reversed(replaced):
                restore = staged / path.name
                restore.write_bytes(originals[path])
                restore.replace(path)
            raise

    print(f"미열람·미발급 최근3개월 공통 조회 적용 완료. 원본 백업 {backup}")


if __name__ == "__main__":
    try:
        install()
    except (OSError, ValueError, SyntaxError) as error:
        raise SystemExit(f"설치 중단. {error}") from error
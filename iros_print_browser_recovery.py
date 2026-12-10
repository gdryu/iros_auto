import ast
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


def open_print_list(browser, core, program, loading, navigate, *,
                    batch=None, events=None, recover_action=None):
    core.require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
    core.require(not core.native_windows(), "기존 인쇄창 상태를 확인해야 합니다.")
    tabs = [
        page for context in browser.contexts for page in context.pages
        if not page.is_closed()
    ]
    core.require(
        len(tabs) == 1 and urlsplit(tabs[0].url).hostname in core.HOSTS,
        "인쇄에 사용한 인터넷등기소 탭을 확인할 수 없습니다.",
    )
    page = tabs[0]
    prior_events = len(events) if events is not None else 0
    reports = []
    observed = False
    failures = []
    recorded = 0

    def compact(text):
        return "".join(text.split())

    def log(message, *, normal=False):
        nonlocal observed
        observed = True
        print(f"인쇄 목록 안내 / {message}")
        if not normal:
            reports.append(message)

    def on_dialog(dialog):
        text = " ".join(dialog.message.split())
        requery = (
            dialog.type in {"alert", "confirm"}
            and compact(text) == compact(program.REQUERY)
        )
        log(f"브라우저 알림 [{dialog.type}] {text}", normal=requery)
        try:
            if requery:
                dialog.accept()
            else:
                dialog.dismiss()
        except loading.BrowserError as error:
            failures.append(str(error))

    def on_popup(popup):
        log("인쇄 탭에서 새 브라우저 창 발생")
        try:
            if not popup.is_closed():
                core.require(popup.opener() == page, "새 창의 소속을 확인하지 못했습니다.")
                popup.close(run_before_unload=False)
        except (core.StopWork, loading.BrowserError) as error:
            failures.append(str(error))

    def flush():
        nonlocal recorded
        while recorded < len(reports):
            issue = core.StopWork(reports[recorded])
            recorded += 1
            if batch is not None:
                batch.note(issue)
                batch.record_error(issue, navigation=True)
        if failures:
            raise core.StopWork(f"브라우저 알림 정리 실패: {failures[0]}")

    def visible(locator):
        return locator.count() == 1 and locator.is_visible()

    def is_list(frame):
        tab = frame.locator(
            f'[id="{core.PREFIX}tac_view_issue_tab_tab_nview_nissue_tabHTML"]'
        )
        fields = [
            frame.locator(f'[id="{core.PREFIX}ica_bpay_{part}_date_input"]')
            for part in ("st", "ed")
        ]
        return visible(tab) and all(visible(field) for field in fields)

    def clear_notice(frame):
        messages = [
            item for item in frame.locator('[id$="_wframe_txt_content"]').all()
            if item.is_visible()
        ]
        if not messages:
            core.web_guard(frame)
            return

        core.require(len(messages) == 1, "목록 알림이 여러 개입니다.")
        message = messages[0]
        text = " ".join(message.inner_text().split())
        requery = compact(text) == compact(program.REQUERY)
        log(f"사이트 알림 {text}", normal=requery)
        identifier = message.get_attribute("id")
        core.require(
            identifier and identifier.endswith("_txt_content"),
            "사이트 알림을 식별하지 못했습니다.",
        )
        prefix = identifier.removesuffix("_txt_content")
        buttons = [
            item for item in frame.locator(f'[id^="{prefix}_btn_"]').all()
            if item.is_visible()
        ]
        action_words = (
            "결제", "승인", "동의", "하시겠", "할까요", "하려면", "확인을누르면",
        )
        core.require(
            len(buttons) == 1
            and buttons[0].inner_text().strip() == "확인"
            and buttons[0].is_enabled()
            and (requery or (
                bool(text) and "?" not in text and "？" not in text
                and not any(word in compact(text) for word in action_words)
            )),
            "사이트 알림의 확인 동작을 검증하지 못했습니다.",
        )
        buttons[0].click(timeout=10000)
        message.wait_for(state="hidden", timeout=30000)
        flush()

    def read_list(wait):
        deadline = time.monotonic() + (30 if wait else 0)
        while True:
            flush()
            core.require(not core.STORE.stop_requested(), "중단 요청이 있습니다.")
            core.require(
                not page.is_closed() and urlsplit(page.url).hostname in core.HOSTS,
                "인쇄에 사용한 인터넷등기소 화면이 아닙니다.",
            )
            core.require(not core.native_windows(), "기존 인쇄창 상태를 확인해야 합니다.")
            active_tabs = [
                tab for context in browser.contexts for tab in context.pages
                if not tab.is_closed()
            ]
            core.require(active_tabs == [page], "정리되지 않은 브라우저 창이 있습니다.")
            frames = [
                frame for frame in page.frames
                if not frame.is_detached() and urlsplit(frame.url).hostname in core.HOSTS
            ]
            candidates = [frame for frame in frames if is_list(frame)]
            core.require(len(candidates) <= 1, "미열람·미발급 목록을 한 개로 확인하지 못했습니다.")

            if candidates:
                frame = candidates[0]
                for current in frames:
                    if current == frame:
                        clear_notice(current)
                    else:
                        core.web_guard(current)

                busy = any(
                    item.is_visible() for current in frames
                    for item in current.locator(loading.LOADER).all()
                )
                if not busy:
                    from iros_results_period import ensure_period

                    ensure_period(frame, [])
                    program.stable_snapshot(frame, [])
                    flush()
                    core.require(is_list(frame), "목록 대조 중 화면이 변경됐습니다.")
                    if events is not None:
                        events[prior_events:] = [
                            event for event in events[prior_events:]
                            if event not in {"브라우저 알림", "새 창"}
                        ]
                    print("미열람·미발급 목록 확인 완료.")
                    return loading.frame_ref(frame)

                if not wait:
                    deadline = time.monotonic() + 30
                    wait = True

            if time.monotonic() >= deadline:
                return None
            page.wait_for_timeout(250)

    page.on("dialog", on_dialog)
    page.on("popup", on_popup)
    try:
        if recover_action is not None:
            recover_action(page)

        frame = read_list(False)
        if frame is not None:
            return frame

        try:
            navigate(browser, "results")
        except core.StopWork as error:
            text = str(error)
            if not (
                ("새 알림이나 팝업" in text and observed)
                or "알 수 없는 안내창입니다" in text
                or text.startswith("부동산 열람·발급 메뉴: 메뉴 이동 실패.")
                or text.startswith("미열람·미발급: 메뉴 이동 실패.")
            ):
                raise

        frame = read_list(True)
        if frame is None:
            raise loading.LoadingTimeout("미열람·미발급 목록을 다시 확인하지 못했습니다.")
        return frame
    finally:
        page.remove_listener("dialog", on_dialog)
        page.remove_listener("popup", on_popup)


def replace(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"수정 위치 확인 실패. {old.strip().splitlines()[0]}")
    return source.replace(old, new, 1)


def patch_range(source):
    functions = [
        node for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "prepare_issue_frame"
    ]
    if len(functions) != 1:
        raise ValueError("인쇄목록 진입 함수를 확인할 수 없습니다.")

    node = functions[0]
    lines = source.splitlines(keepends=True)
    current = "".join(lines[node.lineno - 1:node.end_lineno])
    if "app.navigate_site" not in current or "def locate(" not in current:
        raise ValueError("기존 인쇄목록 진입 코드가 예상한 구조와 다릅니다.")

    lines[node.lineno - 1:node.end_lineno] = ['''def prepare_issue_frame(browser, *, batch=None, events=None, recover_action=None):
    import iros_app as app
    from iros_print_browser_recovery import open_print_list

    core.require(
        app.DATA_ROOT.resolve() == core.ROOT.resolve(),
        "등록·결제와 인쇄의 자료 위치가 다릅니다.",
    )
    return open_print_list(
        browser, core, program, print_loading_fix, app.navigate_site,
        batch=batch, events=events, recover_action=recover_action,
    )
''']
    return "".join(lines)


def patch_loading(source):
    source = replace(
        source,
        "    import iros_app as app\n\n    program.check_running",
        "    program.check_running",
    )
    start = source.index(
        "    reload_or_home(page, reload_current)", source.index("def restore(")
    )
    end = source.index("    pages.frame.current", start)
    source = source[:start] + '''    def reload_list(current):
        reload_or_home(current, reload_current)
        if notice is not None:
            notice.handle_browser(browser, recovering=True)

    new_frame = prepare(
        browser,
        batch=getattr(pages, "_print_batch", None),
        events=pages.events,
        recover_action=reload_list,
    )

''' + source[end:]
    return replace(
        source,
        '''            reload_or_home(tabs[0], attempt == 1)
        return prepare(browser)''',
        '''            return prepare(
                browser, batch=batch,
                recover_action=lambda page: reload_or_home(page, attempt == 1),
            )
        return prepare(browser, batch=batch)''',
    )


def install():
    folder = Path(__file__).resolve().parent
    originals = {}
    updates = {}

    for name, patch in (
        ("iros_print_range.py", patch_range),
        ("iros_print_loading_fix.py", patch_loading),
    ):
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

    backup = folder / "print_navigation_backups" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup.mkdir(parents=True)
    for path, raw in originals.items():
        (backup / path.name).write_bytes(raw)

    with TemporaryDirectory(dir=folder) as scratch:
        staging = Path(scratch)
        for path, raw in updates.items():
            (staging / path.name).write_bytes(raw)
        if any(path.read_bytes() != raw for path, raw in originals.items()):
            raise ValueError("설치 중 원본 파일이 변경됐습니다.")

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

    print(f"인쇄 목록 팝업 자동 복구 적용 완료. 원본 백업 {backup}")


if __name__ == "__main__":
    try:
        install()
    except (OSError, ValueError) as error:
        raise SystemExit(f"설치 중단. {error}") from error
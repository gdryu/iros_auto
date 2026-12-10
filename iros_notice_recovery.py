"""일반 웹 안내 기록·닫기, 기록 대조 복구, 메뉴 복귀 시 안내 요약."""

import ast
from datetime import datetime
import os
from pathlib import Path
import re
import sys
import uuid
from urllib.parse import urlsplit

import iros_popup_inspection_fix as popup_inspection_fix

from iros_store import StopWork, require, now, save_json


HOSTS = ("www.iros.go.kr", "iros.go.kr")
_pending = []
_log = None
_events = []
_busy = False


class NoticeRecovery(StopWork):
    pass


def compact(text):
    return "".join(text.split())


def store_event(text, page, action):
    global _log
    import iros_app as app

    if _log is None:
        _log = (
            app.DATA_ROOT
            / "iros_recovery"
            / ("notices_" + uuid.uuid4().hex + ".json")
        )

    text = re.sub(r"\b\d{13,19}\b", "[긴 숫자 숨김]", text)
    text = re.sub(
        r"((?:비밀번호|인증번호|보안코드)\s*[:：]\s*)\S+",
        r"\1[숨김]",
        text,
    )

    if action == "직접 확인" and any(
        event["text"] == text and event["action"] == action
        for event in _pending
    ):
        return

    url = urlsplit(page.url)
    event = {
        "at": now(),
        "text": text,
        "page": url.hostname + url.path,
        "action": action,
        "closed": False,
    }

    _events.append(event)
    _pending.append(event)
    save_json(_log, {"events": _events})
    return event


def show_pending():
    if not _pending:
        return

    print("\n=== 작업 중 발견한 사이트 안내 ===")

    for number, event in enumerate(_pending, 1):
        state = "닫기 확인" if event["closed"] else "닫기 미확인"
        print(
            f"{number}. {event['at']} / {state}\n"
            f"{event['text']}"
        )

    print("안내 기록:", _log)
    print(
        "안내창을 닫은 사실과 등록·결제 성공 여부는 "
        "별도로 대조합니다."
    )
    _pending.clear()


def official_page(browser):
    pages = [
        page
        for context in browser.contexts
        for page in context.pages
        if not page.is_closed()
        and urlsplit(page.url).hostname in HOSTS
    ]

    require(
        len(pages) == 1,
        "인터넷등기소 탭을 하나만 열어주세요.",
    )
    return pages[0]


def popup_items(page):
    return popup_inspection_fix.scan(page)


def button_for(frame, message, container):
    def caption(button):
        return (
            button.get_attribute("aria-label")
            or button.get_attribute("title")
            or button.inner_text().strip()
            or button.get_attribute("value")
            or ""
        ).strip()

    if container is not None:
        buttons = [
            button
            for button in container.locator(
                'button, a, input[type="button"], [role="button"]'
            ).all()
            if button.is_visible() and button.is_enabled()
        ]

        closes = [
            button
            for button in buttons
            if re.fullmatch(
                r"(?:(?:팝업|안내창|창)?\s*닫기(?:버튼)?"
                r"|Close|×|X)",
                caption(button),
                re.I,
            )
        ]

        if len(closes) == 1:
            return closes[0], "닫기"

        confirms = [
            button
            for button in buttons
            if caption(button) == "확인"
        ]

        if len(buttons) == len(confirms) == 1:
            return confirms[0], "확인"

        return None, None

    identifier = message.get_attribute("id") or ""

    if not identifier.endswith("_txt_content"):
        return None, None

    base = identifier.removesuffix("_txt_content")
    buttons = [
        button
        for button in frame.locator(
            f'[id^="{base}_btn_"]'
        ).all()
        if button.is_visible() and button.is_enabled()
    ]

    closes = [
        button
        for button in buttons
        if caption(button) in ("닫기", "×", "X")
    ]

    if len(closes) == 1:
        return closes[0], "닫기"

    if len(buttons) == 1 and caption(buttons[0]) == "확인":
        return buttons[0], "확인"

    return None, None


def handle_browser(browser, recovering=False, allowed=None):
    return popup_inspection_fix.inspect(_handle_browser_once, browser, recovering, allowed)

def _handle_browser_once(browser, recovering=False, allowed=None):
    global _busy

    import iros_app as app
    from iros_browser import EXISTING, FINAL

    if _busy:
        return False

    page = official_page(browser)
    _busy = True
    closed = False

    try:
        for _ in range(5):
            require(
                not app.STORE.stop_requested(),
                "중단 요청으로 안내 처리를 멈춥니다.",
            )

            items = popup_items(page)
            if not items:
                break

            frame, message, container = items[0]
            text = message.inner_text().strip()
            value = compact(text)

            # 기존 업무 절차가 처리하는 확인창은 유지합니다.
            if (
                (allowed and allowed(text))
                or value in (compact(EXISTING), compact(FINAL))
            ):
                break

            # 기존 간편검색 재시도 간격과 횟수를 유지합니다.
            if (
                not recovering
                and "현재간편검색서비스가원활하지않습니다" in value
            ):
                break

            risky = any(
                word in value
                for word in (
                    "하시겠",
                    "습니까?",
                    "동의",
                    "결제요청",
                    "결제를요청",
                    "재결제",
                    "재출력",
                    "삭제하시",
                    "취소하시",
                    "등록완료",
                    "결제완료",
                    "결제되었습니다",
                    "등록되었습니다",
                    "정상처리되었습니다",
                )
            )

            button, action = button_for(
                frame, message, container
            )

            if risky or button is None:
                store_event(text, page, "직접 확인")
                break

            # 닫기 전에 기록부터 저장합니다.
            event = store_event(text, page, action)

            button.click(timeout=10000)
            message.wait_for(state="hidden", timeout=10000)

            event["closed"] = True
            save_json(_log, {"events": _events})
            closed = True

        else:
            raise StopWork(
                "안내창이 계속 나타납니다. 기록을 확인하세요."
            )

    finally:
        _busy = False

    if closed and not recovering:
        raise NoticeRecovery(
            "사이트 안내 정리 후 목록·기록 대조 필요"
        )

    return closed


def handle_site(site, allowed=None):
    require(
        not site.unexpected,
        "새 브라우저 알림이 있습니다. 화면을 확인하세요.",
    )
    handle_browser(site.browser, allowed=allowed)


def recoverable(error):
    # 자료 불일치·검증 실패·사용자 중단은 재시도하지 않습니다.
    return isinstance(error, NoticeRecovery) or (
        isinstance(error, StopWork)
        and any(
            text in str(error)
            for text in (
                "클릭 또는 화면 전환 확인 실패",
                "알 수 없는 안내창",
                "예상과 다른 사이트 안내",
                "열린 대화상자",
                "확인이 필요한 대화상자",
                "상단 메뉴를 찾지 못했습니다",
            )
        )
    )


def fresh_page(browser):
    import iros_app as app
    from iros_session_recovery import check_running

    page = official_page(browser)
    unexpected = []

    def on_dialog(dialog):
        unexpected.append("브라우저 알림")

    def on_popup(popup):
        unexpected.append("새 탭")

    page.on("dialog", on_dialog)
    page.on("popup", on_popup)

    try:
        check_running(app, unexpected)
        handle_browser(browser, recovering=True)
        check_running(app, unexpected)

        page.goto(
            "https://www.iros.go.kr/index.jsp",
            wait_until="domcontentloaded",
            timeout=60000,
        )

        check_running(app, unexpected)
        handle_browser(browser, recovering=True)

        print("메인페이지 복귀 → 결제대상목록·기록 대조")
        app.navigate_site(browser, "search")
        check_running(app, unexpected)

        # 기존 recover_state가 미확인 결제 승인과
        # 등록·중복 여부를 대조합니다.

    finally:
        page.remove_listener("dialog", on_dialog)
        page.remove_listener("popup", on_popup)


def install():
    folder = Path(__file__).resolve().parent

    paths = {
        name: folder / name
        for name in ("iros_recovery.py", "iros_app.py")
    }
    originals = {
        name: path.read_bytes()
        for name, path in paths.items()
    }
    sources = {
        name: raw.decode("utf-8-sig").replace("\r\n", "\n")
        for name, raw in originals.items()
    }

    rec = sources["iros_recovery.py"]
    app = sources["iros_app.py"]

    if (
        "notice_recovery.recoverable(error)" in rec
        and "notice_recovery.show_pending()" in app
    ):
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    require(
        (folder / "iros_session_recovery.py").is_file(),
        "앞서 드린 iros_session_recovery.py를 "
        "같은 폴더에 저장해주세요.",
    )

    if "session_recovery.note_registered_progress" not in rec:
        from iros_session_recovery import install as install_session

        install_session()

        originals = {
            name: path.read_bytes()
            for name, path in paths.items()
        }
        sources = {
            name: raw.decode("utf-8-sig").replace("\r\n", "\n")
            for name, raw in originals.items()
        }

    require(
        "return session_recovery.fresh_page(browser)"
        in sources["iros_recovery.py"],
        "이전 복구 연결 구조가 다릅니다. 파일을 변경하지 않습니다.",
    )

    for name in sources:
        tree = ast.parse(sources[name])
        edits = []

        if name == "iros_recovery.py":
            run = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "run_work"
            )

            for nested_name, code in (
                (
                    "recovery_guard",
                    "notice_recovery.handle_site(site, allowed)",
                ),
                (
                    "check_browser_notice",
                    "notice_recovery.handle_browser(browser)",
                ),
            ):
                node = next(
                    node
                    for node in run.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == nested_name
                )
                edits.append((
                    node.body[0].lineno - 1,
                    "        " + code + "\n",
                ))

            target = "if not notice and not is_timeout(error):"
            require(
                sources[name].count(target) == 1,
                "복구 오류 분기 구조가 다릅니다.",
            )
            sources[name] = sources[name].replace(
                target,
                "if not notice and not is_timeout(error) "
                "and not notice_recovery.recoverable(error):",
            )

            target = "notice = isinstance(error, SessionNotice)"
            require(
                sources[name].count(target) == 1,
                "안내 오류 분류 구조가 다릅니다.",
            )
            sources[name] = sources[name].replace(
                target,
                "notice = isinstance(error, "
                "(SessionNotice, notice_recovery.NoticeRecovery))",
            )

            sources[name] = sources[name].replace(
                "return session_recovery.fresh_page(browser)",
                "return notice_recovery.fresh_page(browser)",
            )

            target = "            browser = app.connect_browser(p)\n"
            require(
                sources[name].count(target) == 1,
                "복구 연결 구조가 다릅니다.",
            )

            # 기존 AST 줄 번호를 유지하기 위해 한 줄로 연결합니다.
            sources[name] = sources[name].replace(
                target,
                "            browser = app.connect_browser(p); "
                "notice_recovery.handle_browser("
                "browser, recovering=True)\n",
            )

        else:
            navigate = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "navigate_site"
            )
            guard = next(
                node
                for node in ast.walk(navigate)
                if isinstance(node, ast.FunctionDef)
                and node.name == "guard"
            )
            edits.append((
                guard.body[0].lineno - 1,
                "            notice_recovery.handle_browser(browser)\n",
            ))

            main = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "main"
            )
            loop = next(
                node
                for node in main.body
                if isinstance(node, ast.While)
            )
            edits.append((
                loop.body[0].lineno - 1,
                "        notice_recovery.show_pending()\n",
            ))

        lines = sources[name].splitlines(keepends=True)

        for index, text in sorted(edits, reverse=True):
            lines[index:index] = [text]

        sources[name] = "".join(lines)

        target = "from iros_store import (\n"
        require(
            sources[name].count(target) == 1,
            "가져오기 구조가 다릅니다.",
        )
        sources[name] = sources[name].replace(
            target,
            "import iros_notice_recovery as notice_recovery\n"
            + target,
            1,
        )
        compile(sources[name], name, "exec")

    backup = (
        folder
        / "notice_recovery_backups"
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
            temp = path.with_name(path.name + ".notice_tmp")
            temp.write_text(sources[name], encoding="utf-8")
            os.replace(temp, path)

    except BaseException:
        for name, path in paths.items():
            path.write_bytes(originals[name])
        raise

    print("안내 기록·닫기·대조 복구·메뉴 요약 설치 완료.")
    print("원본 백업:", backup)
    print("기존 업무 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_notice_recovery.py --install"
        )
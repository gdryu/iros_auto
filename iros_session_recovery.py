"""로그인 안내 정리 → 메인 복귀 → 기존 결제·등록 기록 대조."""

import ast
from datetime import datetime
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from iros_store import require, now, save_json


LOGIN_NOTICE = "해당 화면은 로그인이 필요한 화면입니다."
HOSTS = ("www.iros.go.kr", "iros.go.kr")


def compact(text):
    return "".join(text.split())


def check_running(app, unexpected):
    require(
        not app.STORE.stop_requested(),
        "중단 요청으로 화면 복구를 멈춥니다.",
    )
    require(
        not unexpected,
        "다른 브라우저 알림이 있습니다. 자동 복구하지 않습니다.",
    )


def dismiss_login(page, app, unexpected):
    messages = []

    for frame in page.frames:
        if urlsplit(frame.url).hostname not in HOSTS:
            continue

        common = [
            item
            for item in frame.locator(
                '[id$="_wframe_txt_content"]'
            ).all()
            if item.is_visible()
        ]

        if not common:
            common = [
                item
                for item in frame.locator(
                    '[id$="_txt_content"]'
                ).all()
                if item.is_visible()
            ]

        messages.extend((frame, item) for item in common)

    if not messages:
        return

    require(
        len(messages) == 1
        and compact(messages[0][1].inner_text())
        == compact(LOGIN_NOTICE),
        "알 수 없거나 여러 안내창이 있습니다. 직접 확인하세요.",
    )

    frame, message = messages[0]
    identifier = message.get_attribute("id")

    require(
        identifier and identifier.endswith("_txt_content"),
        "로그인 안내창 ID 불일치",
    )

    base = identifier.removesuffix("_txt_content")

    buttons = [
        button
        for suffix in ("_btn_confirm1", "_btn_confirm2")
        for button in frame.locator(
            f'[id="{base}{suffix}"]'
        ).all()
        if button.is_visible()
        and button.is_enabled()
        and button.inner_text().strip() == "확인"
    ]

    require(
        len(buttons) == 1,
        "로그인 안내 확인 버튼을 한 개로 찾지 못했습니다.",
    )

    check_running(app, unexpected)
    buttons[0].click(timeout=10000)
    message.wait_for(state="hidden", timeout=10000)

    print("알려진 로그인 요구 안내 → 확인")


def fresh_page(browser):
    import iros_app as app

    pages = [
        page
        for context in browser.contexts
        for page in context.pages
        if not page.is_closed()
        and urlsplit(page.url).hostname in HOSTS
    ]

    require(
        len(pages) == 1,
        "인터넷등기소 탭을 한 개만 열어주세요.",
    )

    page = pages[0]

    require(
        len([
            item
            for item in page.context.pages
            if not item.is_closed()
        ]) == 1,
        "다른 브라우저 탭이 열려 있습니다. 자동 복구하지 않습니다.",
    )

    unexpected = []

    def on_dialog(dialog):
        unexpected.append("브라우저 알림")

    def on_popup(popup):
        unexpected.append("새 탭")

    page.on("dialog", on_dialog)
    page.on("popup", on_popup)

    try:
        check_running(app, unexpected)
        dismiss_login(page, app, unexpected)
        check_running(app, unexpected)

        print("메인페이지 복귀 → 결제대상목록 대조 준비")

        # 같은 브라우저와 탭을 사용해 기존 로그인 정보를 유지합니다.
        page.goto(
            "https://www.iros.go.kr/index.jsp",
            wait_until="domcontentloaded",
            timeout=60000,
        )

        check_running(app, unexpected)
        app.navigate_site(browser, "search")
        check_running(app, unexpected)

        # 기존 recover_state가 이어서 승인 내역 및
        # 결제대상목록을 실제 업무 기록과 대조합니다.

    finally:
        page.remove_listener("dialog", on_dialog)
        page.remove_listener("popup", on_popup)


def note_recovery_attempt(journal, state, reason):
    state["recovery_total"] = state.get("recovery_total", 0) + 1

    state.setdefault("recovery_events", []).append({
        "at": now(),
        "event": "recovery_attempt",
        "reason": reason,
        "consecutive": state["recoveries"],
        "total": state["recovery_total"],
        "row": state.get("row"),
        "property_number": state.get("property_number"),
    })

    save_json(journal, state)


def note_registered_progress(name, args, active):
    if name != "등록" or active is None or len(args) < 6:
        return

    record = args[3]

    if not (
        isinstance(record, dict)
        and record.get("status") == "등록 확인"
        and record.get("property_number") == args[5]
        and record.get("registered_site_address")
    ):
        return

    journal, state = active
    previous = state.get("recoveries", 0)

    state["recoveries"] = 0
    state["last_verified_progress"] = {
        "at": now(),
        "row": record["row"],
        "property_number": args[5],
    }

    if previous:
        state.setdefault("recovery_events", []).append({
            "at": now(),
            "event": "verified_registration_reset",
            "cleared_consecutive": previous,
            "row": record["row"],
            "property_number": args[5],
        })

        total = state.get("recovery_total", previous)
        print(
            "등록 결과 확인 → 연속 복구 횟수 초기화 "
            f"(전체 누적 {total}회 보존)"
        )

    save_json(journal, state)


def install():
    path = Path(__file__).resolve().with_name("iros_recovery.py")

    require(
        path.is_file(),
        "iros_recovery.py와 같은 폴더에 저장해주세요.",
    )

    original = path.read_bytes()
    source = original.decode("utf-8-sig").replace("\r\n", "\n")

    if (
        "session_recovery.note_registered_progress" in source
        and "session_recovery.fresh_page(browser)" in source
    ):
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    tree = ast.parse(source)

    fresh = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "fresh_page"
    ]

    tracks = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "track"
    ]

    require(
        len(fresh) == 1 and len(tracks) == 1,
        "복구 코드 구조가 예상과 다릅니다. 원본을 변경하지 않습니다.",
    )

    returns = [
        node
        for node in ast.walk(tracks[0])
        if isinstance(node, ast.Return)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "method"
    ]

    require(
        len(returns) == 1,
        "작업 완료 추적 위치 확인 실패. 원본을 변경하지 않습니다.",
    )

    ret = returns[0]

    require(
        ret.col_offset == 8,
        "작업 추적 들여쓰기 구조가 다릅니다.",
    )

    changes = [
        (
            fresh[0].lineno - 1,
            fresh[0].end_lineno,
            "def fresh_page(browser):\n"
            "    return session_recovery.fresh_page(browser)\n",
        ),
        (
            ret.lineno - 1,
            ret.end_lineno,
            "        result = method(self, *args, **kwargs)\n"
            "        session_recovery.note_registered_progress("
            "name, args, _active)\n"
            "        return result\n",
        ),
    ]

    lines = source.splitlines(keepends=True)

    for first, last, replacement in sorted(changes, reverse=True):
        lines[first:last] = replacement.splitlines(keepends=True)

    updated = "".join(lines)
    target = '                state["recoveries"] += 1\n'
    import_target = "import iros_app as app\n"

    require(
        updated.count(target) == 1
        and updated.count(import_target) == 1,
        "복구 횟수 연결 위치가 다릅니다. 원본을 변경하지 않습니다.",
    )

    updated = updated.replace(
        import_target,
        import_target
        + "import iros_session_recovery as session_recovery\n",
        1,
    )

    updated = updated.replace(
        target,
        target
        + "                session_recovery.note_recovery_attempt("
        "journal, state, reason)\n",
        1,
    )

    updated = updated.replace(
        "자동 복구 한도 2회에 도달했습니다.",
        "연속 자동 복구 한도 2회에 도달했습니다.",
    )

    updated = updated.replace(
        "새로고침 후 검색 화면으로 이동하고 ",
        "로그인 안내 정리 후 메인으로 이동하고 ",
    )

    compile(updated, str(path), "exec")

    folder = (
        path.parent
        / "session_recovery_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )

    folder.mkdir(parents=True, exist_ok=False)
    (folder / path.name).write_bytes(original)

    require(
        path.read_bytes() == original,
        "확인 중 파일이 바뀌었습니다. 중단합니다.",
    )

    temp = path.with_name(path.name + ".update_tmp")
    temp.write_text(updated, encoding="utf-8")
    os.replace(temp, path)

    print("메인페이지 복귀·기록 대조 복구 연결 완료.")
    print("원본 백업:", folder)
    print("기존 업무 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_session_recovery.py --install"
        )
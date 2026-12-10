"""간편검색 장애 복구: 재검색 2회, 메인페이지 복귀 후 재검색 1회."""
from functools import wraps
import hashlib
from pathlib import Path
import uuid

from iros_store import StopWork, require, now, save_json

NOTICE = (
    "현재 간편검색 서비스가 원활하지 않습니다. "
    "잠시 후 이용하시거나 '소재지번검색' 등 다른 검색방법을 이용하시기 바랍니다."
)

MAX_RETRIES = 2
WAIT_MS = 3000
FIELD = "sbx_smpl_swrd___input"
CATEGORIES = ("전체", "집합건물", "토지", "건물")


def normalized(text):
    return "".join(
        text.replace("‘", "'").replace("’", "'").split()
    )


def messages(site):
    common = [
        item
        for item in site.frame.locator(
            '[id$="_wframe_txt_content"]'
        ).all()
        if item.is_visible()
    ]
    if common:
        return common

    return [
        item
        for item in site.frame.locator('[id$="_txt_content"]').all()
        if item.is_visible()
    ]


def known_notice(site):
    visible = messages(site)
    matches = [
        item for item in visible
        if normalized(item.inner_text()) == normalized(NOTICE)
    ]

    if not matches:
        return None

    require(
        len(visible) == 1 and len(matches) == 1,
        "다른 안내창도 열려 있습니다. 자동 재시도하지 않습니다.",
    )
    return matches[0]


def check_stop(site):
    import iros_app as app

    require(
        not app.STORE.stop_requested(),
        "중단 요청으로 간편검색 재시도를 멈춥니다.",
    )
    require(
        not site.unexpected,
        "브라우저의 다른 알림이 있습니다. 자동 재시도하지 않습니다.",
    )


def checked_category(site):
    checked = []

    for name in CATEGORIES:
        for radio in site.frame.get_by_role(
            "radio", name=name, exact=True
        ).all():
            if radio.is_visible() and radio.is_checked():
                checked.append(name)

    require(
        len(checked) == 1,
        "실패한 검색의 부동산 구분을 한 개로 확인하지 못했습니다.",
    )
    return checked[0]


def confirm_notice(site, message):
    identifier = message.get_attribute("id")
    require(
        identifier and identifier.endswith("_txt_content"),
        "간편검색 안내창 ID 불일치",
    )

    base = identifier.removesuffix("_txt_content")
    buttons = []

    for suffix in ("_btn_confirm1", "_btn_confirm2"):
        buttons.extend(
            button
            for button in site.frame.locator(
                f'[id="{base}{suffix}"]'
            ).all()
            if button.is_visible()
            and button.is_enabled()
            and button.inner_text().strip() == "확인"
        )

    require(
        len(buttons) == 1,
        "간편검색 안내의 확인 버튼을 한 개로 확인하지 못했습니다.",
    )
    check_stop(site)
    buttons[0].click(timeout=10000)
    message.wait_for(state="hidden", timeout=10000)
    site.guard()


def select_simple_tab(site):
    for role in ("tab", "link", "button"):
        matches = [
            item
            for item in site.frame.get_by_role(
                role, name="간편검색", exact=True
            ).all()
            if item.is_visible()
        ]
        require(
            len(matches) <= 1,
            "간편검색 탭이 여러 개입니다.",
        )
        if matches:
            tab = matches[0]
            break
    else:
        matches = [
            item
            for item in site.frame.get_by_text(
                "간편검색", exact=True
            ).all()
            if item.is_visible()
        ]
        require(
            len(matches) == 1,
            "간편검색 탭을 한 개로 확인하지 못했습니다.",
        )
        tab = matches[0]

    require(tab.is_enabled(), "간편검색 탭을 선택할 수 없습니다.")
    check_stop(site)
    tab.click(timeout=10000)
    site.find_frame()
    site.item(FIELD).wait_for(state="visible", timeout=10000)
    site.guard()


def restore_category(site, category):
    radios = [
        radio
        for radio in site.frame.get_by_role(
            "radio", name=category, exact=True
        ).all()
        if radio.is_visible()
    ]
    require(
        len(radios) == 1 and radios[0].is_enabled(),
        "재검색 부동산 구분 확인 실패",
    )

    radio = radios[0]

    if not radio.is_checked():
        identifier = radio.get_attribute("id")
        require(bool(identifier), "부동산 구분 입력 ID가 없습니다.")

        labels = [
            label
            for label in site.frame.locator("label").all()
            if label.get_attribute("for") == identifier
            and label.is_visible()
            and label.inner_text().strip() == category
        ]
        require(
            len(labels) == 1,
            "부동산 구분 선택 글자를 확인하지 못했습니다.",
        )
        check_stop(site)
        labels[0].click(timeout=5000)

    require(
        radio.is_checked(),
        "부동산 구분이 기존 검색과 다릅니다.",
    )
    site.guard()


def wait_before_retry(site):
    remaining = WAIT_MS

    while remaining > 0:
        check_stop(site)
        print(f"재검색 준비 대기: {(remaining + 999) // 1000}초")
        interval = min(1000, remaining)
        site.page.wait_for_timeout(interval)
        remaining -= interval

    check_stop(site)


def restore_search(site, address, category, via_home=False):
    if via_home:
        import iros_app as app
        from urllib.parse import urlsplit

        require(
            urlsplit(site.page.url).hostname
            in ("www.iros.go.kr", "iros.go.kr"),
            "현재 페이지가 인터넷등기소가 아닙니다.",
        )
        check_stop(site)
        print("간편검색 재시도 2회 실패 → 메인페이지로 이동합니다.")

        # 같은 탭을 사용하여 기존 로그인 쿠키를 유지합니다.
        site.page.goto(
            "https://www.iros.go.kr/index.jsp",
            wait_until="domcontentloaded",
            timeout=60000,
        )
        check_stop(site)
        app.navigate_site(site.browser, "search")
        site.find_frame()

    select_simple_tab(site)
    restore_category(site, category)

    field = site.item(FIELD)
    field.fill(address)
    require(field.input_value() == address, "같은 주소 복원 실패")
    check_stop(site)


def wrap(operation):
    @wraps(operation)
    def search(site, address, gap):
        import iros_app as app

        log_path, state = None, None
        local_retries, home_recoveries = 0, 0

        while True:
            check_stop(site)

            try:
                # 사용자가 입력한 검색 최소 간격을 그대로 전달합니다.
                result = operation(site, address, gap)
                check_stop(site)

                if result is None:
                    # 뒤늦은 장애 팝업을 검색 결과 없음으로 처리하지 않도록 확인.
                    site.page.wait_for_timeout(300)

                site.guard()

            except Exception as error:
                check_stop(site)
                message = known_notice(site)

                if message is None:
                    if state is not None:
                        state.update(
                            status="다른 오류로 중단",
                            updated_at=now(),
                            exception_type=type(error).__name__,
                        )
                        save_json(log_path, state)
                    raise

                field = site.item(FIELD)
                require(
                    field.count() == 1
                    and field.is_visible()
                    and field.input_value() == address,
                    "오류창의 주소가 이번 대상과 다릅니다. 재검색하지 않습니다.",
                )
                category = checked_category(site)

                if state is None:
                    log_path = (
                        app.DATA_ROOT
                        / "iros_recovery"
                        / ("search_retry_" + uuid.uuid4().hex + ".json")
                    )
                    state = {
                        "version": 2,
                        "started_at": now(),
                        "address_sha256": hashlib.sha256(
                            address.encode("utf-8")
                        ).hexdigest(),
                        "property_type": category,
                        "events": [],
                    }

                require(
                    category == state["property_type"],
                    "실패한 검색의 부동산 구분이 바뀌었습니다.",
                )

                state["events"].append({
                    "at": now(),
                    "event": "known_search_notice",
                    "local_retries": local_retries,
                    "home_recoveries": home_recoveries,
                    "exception_type": type(error).__name__,
                })

                if home_recoveries:
                    state.update(
                        status="메인페이지 복귀 후에도 같은 장애",
                        updated_at=now(),
                    )
                    save_json(log_path, state)
                    raise StopWork(
                        "간편검색 재시도 2회와 메인페이지 복귀 후에도 "
                        "같은 오류입니다. 기록을 보존하고 중단합니다."
                    ) from error

                via_home = local_retries >= MAX_RETRIES

                if via_home:
                    home_recoveries = 1
                else:
                    local_retries += 1

                state.update(
                    status=(
                        "메인페이지 복귀 준비"
                        if via_home
                        else "같은 화면 재검색 준비"
                    ),
                    local_retries=local_retries,
                    home_recoveries=home_recoveries,
                    updated_at=now(),
                )
                save_json(log_path, state)

                try:
                    confirm_notice(site, message)
                    wait_before_retry(site)
                    restore_search(
                        site, address, category,
                        via_home=via_home,
                    )
                except Exception as restore_error:
                    state.update(
                        status="검색 화면 복원 중단",
                        updated_at=now(),
                        exception_type=type(restore_error).__name__,
                    )
                    save_json(log_path, state)
                    raise StopWork(
                        "간편검색 화면 복원에 실패했습니다. "
                        "로그인 상태·현재 화면을 확인하세요. "
                        "기록을 보존합니다."
                    ) from restore_error

                if via_home:
                    print(
                        "메인페이지 복귀 완료 → "
                        "같은 주소·같은 구분으로 마지막 재검색 1회"
                    )
                else:
                    print(
                        f"같은 주소·같은 구분 재검색 "
                        f"{local_retries}/{MAX_RETRIES}"
                    )
                continue

            if state is not None:
                state.update(
                    status="같은 주소 검색 복귀 완료",
                    updated_at=now(),
                    local_retries=local_retries,
                    home_recoveries=home_recoveries,
                )
                save_json(log_path, state)
                print("같은 주소 재검색 완료. 기존 작업을 이어갑니다.")

            return result

    return search


def clear_initial_notice(browser):
    """재실행 시 남은 같은 안내만 정리합니다. 검색·등록·결제는 하지 않습니다."""
    from urllib.parse import urlsplit
    from iros_browser import Site, HOSTS

    pages = [
        page
        for context in browser.contexts
        for page in context.pages
        if not page.is_closed()
        and urlsplit(page.url).hostname in HOSTS
    ]
    candidates = []

    for page in pages:
        for frame in page.frames:
            if urlsplit(frame.url).hostname not in HOSTS:
                continue

            probe = type("Probe", (), {"frame": frame})()
            if known_notice(probe) is not None:
                candidates.append((page, frame))

    if not candidates:
        return

    require(
        len(pages) == 1 and len(candidates) == 1,
        "여러 인터넷등기소 화면이 있습니다. 안내창을 자동 정리하지 않습니다.",
    )
    page, frame = candidates[0]
    require(
        len([
            item for item in page.context.pages
            if not item.is_closed()
        ]) == 1,
        "다른 브라우저 탭이 열려 있습니다. 자동 정리하지 않습니다.",
    )

    site = Site.__new__(Site)
    site.browser, site.page, site.frame = browser, page, frame
    site.unexpected, site.last_search = [], 0.0

    on_dialog = site.on_dialog
    on_popup = lambda popup: site.unexpected.append("새 팝업 창")
    page.on("dialog", on_dialog)
    page.on("popup", on_popup)

    try:
        check_stop(site)
        field = site.item(FIELD)
        require(
            field.count() == 1 and field.is_visible(),
            "남아 있는 검색 주소 필드 확인 실패",
        )
        address = field.input_value()
        require(
            bool(address.strip()),
            "남아 있는 검색 주소가 비어 있습니다.",
        )
        category = checked_category(site)

        confirm_notice(site, known_notice(site))
        select_simple_tab(site)
        restore_category(site, category)
        site.item(FIELD).fill(address)

        require(
            site.item(FIELD).input_value() == address,
            "기존 주소 복원 실패",
        )
        print(
            "남아 있던 간편검색 장애 안내 정리 완료. "
            "기존 기록 대조 후 같은 작업을 시작합니다."
        )

    finally:
        page.remove_listener("dialog", on_dialog)
        page.remove_listener("popup", on_popup)


def install():
    from datetime import datetime
    import os

    base = Path(__file__).resolve().parent
    path = base / "iros_recovery.py"
    require(
        path.is_file(),
        "iros_recovery.py와 같은 폴더에 저장해주세요.",
    )

    original = path.read_bytes()
    source = original.decode("utf-8-sig").replace("\r\n", "\n")
    target = "        Site.search = selected_search\n"
    replacement = (
        "        Site.search = search_retry.wrap(selected_search)\n"
    )

    if (
        replacement in source
        and "import iros_search_retry as search_retry" in source
    ):
        print("이미 설치되어 있습니다. 프로그램을 새로 실행해주세요.")
        return

    require(
        source.count(target) == 1
        and source.count("import iros_app as app\n") == 1,
        "복구 코드의 연결 위치가 다릅니다. 원본을 변경하지 않았습니다.",
    )

    updated = source.replace(
        "import iros_app as app\n",
        "import iros_app as app\n"
        "import iros_search_retry as search_retry\n",
        1,
    )
    updated = updated.replace(target, replacement, 1)

    startup = "            browser = app.connect_browser(p)\n"
    require(
        updated.count(startup) == 1,
        "시작 시 안내창 정리 연결 위치 불일치. 원본을 변경하지 않았습니다.",
    )
    updated = updated.replace(
        startup,
        startup
        + "            if not test:\n"
        + "                search_retry.clear_initial_notice(browser)\n",
        1,
    )
    compile(updated, str(path), "exec")

    folder = (
        base / "search_retry_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    folder.mkdir(parents=True, exist_ok=False)
    (folder / path.name).write_bytes(original)

    require(
        path.read_bytes() == original,
        "확인 중 원본이 바뀌었습니다. 중단합니다.",
    )

    temp = path.with_name(path.name + ".update_tmp")
    temp.write_text(updated, encoding="utf-8")
    os.replace(temp, path)

    print("간편검색 재시도 설치 완료. 원본 백업:", folder)
    print("인쇄·등록·결제 요청과 기존 작업 기록 변경은 하지 않았습니다.")


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print("설치: python -X utf8 iros_search_retry.py --install")
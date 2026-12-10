"""시작 화면 초기화와 화면 인식 대기. 기존 승인·등록 대조 유지."""

import ast
from datetime import datetime
import os
from pathlib import Path
import sys
import time

from iros_store import StopWork, require


MESSAGE = "간편검색·결제대상·미발급 목록 중 한 화면을 열어주세요."
MARKER = "# 화면 인식 실패도 기존 기록 대조 복구로 연결"


def wait_for_frame(site, probe):
    import iros_app as app

    deadline = time.monotonic() + 20

    while True:
        require(
            not app.STORE.stop_requested(),
            "중단 요청으로 화면 대기를 멈춥니다.",
        )
        require(
            not site.page.is_closed(),
            "브라우저 창이 닫혔습니다.",
        )
        require(
            not site.unexpected,
            "새 브라우저 알림이 있습니다. 화면을 확인하세요.",
        )

        try:
            return probe()

        except StopWork as error:
            if str(error) != MESSAGE:
                raise

            if time.monotonic() >= deadline:
                raise

            site.page.wait_for_timeout(250)


def install():
    folder = Path(__file__).resolve().parent
    paths = {
        name: folder / name
        for name in ("iros_recovery.py", "iros_browser.py")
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
    browser = sources["iros_browser.py"]

    if (
        MARKER in rec
        and "screen_resume_fix.wait_for_frame" in browser
    ):
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    require(
        "return notice_recovery.fresh_page(browser)" in rec,
        "앞서 드린 iros_notice_recovery.py --install을 "
        "먼저 실행해주세요.",
    )

    tree = ast.parse(rec)
    run = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "run_work"
    )

    starts = [
        node
        for node in ast.walk(run)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "refresh"
        and isinstance(node.value, ast.Constant)
        and node.value.value is False
    ]

    require(
        len(starts) == 1,
        "작업 시작 구조가 다릅니다. 파일을 변경하지 않습니다.",
    )

    lines = rec.splitlines(keepends=True)
    lines[starts[0].lineno - 1] = (
        " " * starts[0].col_offset + "refresh = True\n"
    )
    rec = "".join(lines)

    tree = ast.parse(rec)
    timeout = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "is_timeout"
    )

    extra = (
        f"    {MARKER}\n"
        "    if isinstance(error, StopWork) "
        f"and str(error) == {MESSAGE!r}:\n"
        "        return True\n"
    )

    lines = rec.splitlines(keepends=True)
    index = timeout.body[0].lineno - 1
    lines[index:index] = extra.splitlines(keepends=True)
    sources["iros_recovery.py"] = "".join(lines)

    tree = ast.parse(browser)
    site = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == "Site"
    )

    finds = [
        node
        for node in site.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "find_frame"
    ]

    require(
        len(finds) == 1
        and not any(
            getattr(node, "name", "") == "_find_frame_once"
            for node in site.body
        ),
        "화면 인식 구조가 다릅니다. 파일을 변경하지 않습니다.",
    )

    node = finds[0]
    lines = browser.splitlines(keepends=True)

    require(
        lines[node.lineno - 1].strip() == "def find_frame(self):",
        "화면 인식 함수 형식이 다릅니다.",
    )

    lines[node.lineno - 1:node.lineno] = [
        "    def find_frame(self):\n",
        "        return screen_resume_fix.wait_for_frame("
        "self, self._find_frame_once)\n",
        "\n",
        "    def _find_frame_once(self):\n",
    ]

    browser = "".join(lines)
    target = "class Site:\n"

    require(
        browser.count(target) == 1,
        "브라우저 클래스 구조가 다릅니다.",
    )

    sources["iros_browser.py"] = browser.replace(
        target,
        "import iros_screen_resume_fix as screen_resume_fix\n\n"
        + target,
        1,
    )

    for name, source in sources.items():
        compile(source, name, "exec")

    backup = (
        folder
        / "screen_resume_backups"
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
            temp = path.with_name(path.name + ".screen_tmp")
            temp.write_text(sources[name], encoding="utf-8")
            os.replace(temp, path)

    except BaseException:
        for name, path in paths.items():
            path.write_bytes(originals[name])
        raise

    print("시작 시 메인 복귀·화면 인식 대기·기록 대조 복구 연결 완료.")
    print("원본 백업:", backup)
    print("등록·결제 요청과 기존 업무 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_screen_resume_fix.py --install"
        )
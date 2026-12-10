"""팝업 검사 안정화와 오류 원문 없는 발생 위치 기록."""

import ast
from datetime import datetime
import os
from pathlib import Path
import sys
import traceback
import uuid
from urllib.parse import urlsplit

from iros_store import save_json, now, require
from playwright.sync_api import Error as BrowserError


HOSTS = ("www.iros.go.kr", "iros.go.kr")

SNAPSHOT = r"""() => {
  const shown = el =>
    el.isConnected &&
    el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden';

  const selector = el => {
    if (!el) return null;
    if (el.id) return '#' + CSS.escape(el.id);

    const parts = [];

    while (el && el.nodeType === 1) {
      const tag = el.tagName.toLowerCase();
      const siblings = el.parentElement
        ? Array.from(el.parentElement.children)
            .filter(e => e.tagName === el.tagName)
        : [el];

      parts.unshift(
        tag + ':nth-of-type(' +
        (siblings.indexOf(el) + 1) + ')'
      );
      el = el.parentElement;
    }

    return parts.join(' > ');
  };

  const modalSelector =
    '[role="dialog"], [role="alertdialog"], [aria-modal="true"]';

  let messages = Array.from(
    document.querySelectorAll('[id$="_wframe_txt_content"]')
  ).filter(shown);

  if (!messages.length) {
    messages = Array.from(
      document.querySelectorAll('[id$="_txt_content"]')
    ).filter(shown);
  }

  const containers = messages
    .map(m => m.closest(modalSelector))
    .filter(Boolean);

  const result = messages.map(m => ({
    message: selector(m),
    container: selector(m.closest(modalSelector))
  }));

  for (const modal of document.querySelectorAll(modalSelector)) {
    if (!shown(modal)) continue;

    if (containers.some(c =>
      c === modal || c.contains(modal) || modal.contains(c)
    )) continue;

    if (messages.some(m => modal.contains(m))) continue;

    const key = selector(modal);
    result.push({message: key, container: key});
  }

  return result;
}"""


def category(error):
    text = str(error).lower()
    checks = (
        ("execution context was destroyed", "context-destroyed"),
        ("frame was detached", "frame-detached"),
        ("frame has been detached", "frame-detached"),
        ("element is not attached", "element-detached"),
        ("element was detached", "element-detached"),
        ("cannot find context", "context-missing"),
        ("strict mode violation", "multiple-elements"),
        (
            "not a checkbox or radio button",
            "not-checkbox-or-radio",
        ),
        (
            "target page, context or browser has been closed",
            "browser-closed",
        ),
    )

    return next(
        (label for fragment, label in checks if fragment in text),
        "unclassified",
    )


def report(error):
    """오류 원문·지역변수·소스 내용·페이지 본문은 저장하지 않습니다."""
    try:
        import iros_app as app

        recovery = sys.modules.get("iros_recovery")
        active = getattr(recovery, "_active", None)
        state = active[1] if active else {}

        data = {
            "at": now(),
            "error_type": type(error).__name__,
            "category": category(error),
            "stage": state.get("stage"),
            "row": state.get("row"),
            "property_number": state.get("property_number"),
            "stack": [
                {
                    "file": Path(frame.filename).name,
                    "line": frame.lineno,
                    "function": frame.name,
                }
                for frame in traceback.extract_tb(error.__traceback__)
            ],
        }

        path = (
            app.DATA_ROOT
            / "iros_recovery"
            / ("error_location_" + uuid.uuid4().hex + ".json")
        )

        save_json(path, data)
        print("오류 위치 기록:", path)
        print("오류 구분:", data["category"])

    except Exception:
        print(
            "오류 위치 기록에 실패했습니다. "
            "기존 업무 기록은 유지합니다."
        )


def transient(error):
    return category(error) in (
        "context-destroyed",
        "frame-detached",
        "element-detached",
        "context-missing",
    )


def scan(page):
    found = []

    for frame in page.frames:
        if (
            frame.is_detached()
            or urlsplit(frame.url).hostname not in HOSTS
        ):
            continue

        try:
            items = frame.evaluate(SNAPSHOT)

        except BrowserError:
            if frame.is_detached():
                continue
            raise

        for item in items:
            message = frame.locator(item["message"])
            container = (
                frame.locator(item["container"])
                if item["container"]
                else None
            )
            found.append((frame, message, container))

    return found


def inspect(original, browser, recovering=False, allowed=None):
    try:
        return original(
            browser,
            recovering=recovering,
            allowed=allowed,
        )

    except BrowserError as error:
        report(error)

        if transient(error):
            from iros_notice_recovery import NoticeRecovery

            raise NoticeRecovery(
                "화면 전환 중 안내 검사 실패 → 기록 대조 후 복구"
            ) from None

        raise


def install():
    folder = Path(__file__).resolve().parent
    paths = {
        name: folder / name
        for name in ("iros_notice_recovery.py", "iros_app.py")
    }
    originals = {
        name: path.read_bytes()
        for name, path in paths.items()
    }
    sources = {
        name: raw.decode("utf-8-sig").replace("\r\n", "\n")
        for name, raw in originals.items()
    }

    if (
        "popup_inspection_fix.scan(page)"
        in sources["iros_notice_recovery.py"]
    ):
        require(
            "popup_inspection_fix.report(error)"
            in sources["iros_app.py"],
            "진단 설치 상태가 다릅니다.",
        )
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    for name in sources:
        tree = ast.parse(sources[name])
        edits = []

        if name == "iros_notice_recovery.py":
            scan_node = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "popup_items"
            )
            handler = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "handle_browser"
            )

            edits.append((
                scan_node.lineno - 1,
                scan_node.end_lineno,
                "def popup_items(page):\n"
                "    return popup_inspection_fix.scan(page)\n",
            ))

            signature = sources[name].splitlines()[
                handler.lineno - 1
            ]

            require(
                signature
                == "def handle_browser(browser, recovering=False, allowed=None):",
                "팝업 검사 구조가 다릅니다.",
            )

            edits.append((
                handler.lineno - 1,
                handler.lineno,
                "def handle_browser(browser, recovering=False, allowed=None):\n"
                "    return popup_inspection_fix.inspect("
                "_handle_browser_once, browser, recovering, allowed)\n\n"
                "def _handle_browser_once("
                "browser, recovering=False, allowed=None):\n",
            ))

        else:
            main = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "main"
            )
            handlers = [
                node
                for node in ast.walk(main)
                if isinstance(node, ast.ExceptHandler)
                and isinstance(node.type, ast.Name)
                and node.type.id == "Exception"
                and node.name == "error"
            ]

            require(
                len(handlers) == 1,
                "메뉴 오류 처리 구조가 다릅니다.",
            )

            node = handlers[0].body[0]
            edits.append((
                node.lineno - 1,
                node.lineno - 1,
                " " * node.col_offset
                + "popup_inspection_fix.report(error)\n",
            ))

        lines = sources[name].splitlines(keepends=True)

        for first, last, replacement in sorted(edits, reverse=True):
            lines[first:last] = replacement.splitlines(keepends=True)

        source = "".join(lines)

        imports = [
            node
            for node in ast.parse(source).body
            if isinstance(node, ast.ImportFrom)
            and node.module == "iros_store"
        ]

        require(
            len(imports) == 1,
            "가져오기 구조가 다릅니다.",
        )

        lines = source.splitlines(keepends=True)
        index = imports[0].lineno - 1
        lines[index:index] = [
            "import iros_popup_inspection_fix "
            "as popup_inspection_fix\n\n"
        ]

        sources[name] = "".join(lines)
        compile(sources[name], name, "exec")

    backup = (
        folder
        / "popup_inspection_backups"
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
            temporary = path.with_name(
                path.name + ".inspection_tmp"
            )
            temporary.write_text(sources[name], encoding="utf-8")
            os.replace(temporary, path)

    except BaseException:
        for name, path in paths.items():
            path.write_bytes(originals[name])
        raise

    print("팝업 검사 안정화·오류 위치 기록 설치 완료.")
    print("원본 백업:", backup)
    print("등록·결제·인쇄 요청과 기존 업무 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_popup_inspection_fix.py --install"
        )
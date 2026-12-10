"""작업 엑셀을 한 번 선택해 발급·인쇄·조회에서 공유합니다."""

import ast
from datetime import datetime
import hashlib
import os
from pathlib import Path
import sys

from iros_store import require, read_json, StopWork


_selection = None


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def app_module():
    import iros_app
    return iros_app


def publish():
    app = app_module()
    app._recovery_selected_excel = {
        "excel": str(_selection["excel"]),
        "ledger_path": _selection["ledger_path"],
        "fingerprint": _selection["fingerprint"],
    }


def validate():
    app = app_module()

    require(_selection is not None, "작업 엑셀을 먼저 선택해주세요.")
    require(
        app.DATA_ROOT.resolve() == _selection["root"],
        "자료 폴더가 변경됐습니다.",
    )
    require(
        _selection["excel"].is_file(),
        "선택한 엑셀이 없습니다. 5번에서 다시 선택하세요.",
    )
    require(
        digest(_selection["excel"]) == _selection["fingerprint"],
        "선택한 엑셀이 변경됐습니다. 진행을 멈춥니다. "
        "5번에서 사용할 파일을 다시 선택하세요.",
    )

    publish()
    return _selection


def change():
    global _selection

    app = app_module()
    recovery = sys.modules.get("iros_recovery")

    require(
        getattr(recovery, "_active", None) is None,
        "작업 실행 중에는 엑셀을 변경하지 않습니다.",
    )

    selected = app._choose_excel_dialog()

    if not selected:
        print(
            "엑셀 변경을 취소했습니다. 기존 선택은 유지합니다."
            if _selection
            else "작업 엑셀 선택을 취소했습니다."
        )
        return False

    path = Path(selected).resolve()
    require(path.is_file(), "선택한 엑셀을 찾지 못했습니다.")

    fingerprint = digest(path)
    ledger_path, ledger = app.STORE.load_excel(path)

    require(
        ledger.get("fingerprint") == fingerprint
        and digest(path) == fingerprint,
        "선택하는 중 엑셀이 변경됐습니다. 다시 선택해주세요.",
    )
    require(
        ledger_path.resolve()
        == (app.STORE.records / f"{fingerprint}.json").resolve(),
        "엑셀과 진행 기록 경로가 다릅니다.",
    )

    _selection = {
        "excel": path,
        "fingerprint": fingerprint,
        "ledger_path": ledger_path,
        "root": app.DATA_ROOT.resolve(),
    }
    publish()

    core = sys.modules.get("iros_print_one")
    if core is not None:
        core.FINGERPRINT = None
        core._active_print_excel = None

    print("작업 엑셀 선택:", path)
    print("이후 발급·인쇄·진행 현황은 이 명단을 기준으로 합니다.")
    return True


def start():
    if _selection is not None:
        return True

    while True:
        try:
            return change()

        except StopWork as error:
            print("엑셀 선택 확인:", error)

        except KeyboardInterrupt:
            print("엑셀 선택을 취소했습니다.")
            return False

        except Exception as error:
            print(
                "엑셀 선택을 완료하지 못했습니다:",
                type(error).__name__,
            )
            return False


def selected_excel():
    if _selection is None and not start():
        return ""

    return str(validate()["excel"])


def display():
    print(
        "작업 엑셀:",
        _selection["excel"] if _selection else "선택 안 됨",
    )


def menu_items(items):
    require(len(items) == 9, "기존 메뉴 항목 수가 다릅니다.")
    return (
        tuple(items[:4])
        + ("작업 엑셀 변경",)
        + tuple(items[4:])
    )


def check_active():
    if _selection is not None:
        validate()


def session_choose(session):
    current = selected_excel()
    require(current, "엑셀 선택을 취소했습니다.")

    if session.excel is None:
        session.excel = session.original_choose()

    require(
        session.excel
        and Path(session.excel).resolve() == Path(current).resolve(),
        "실행 중 작업 명단이 변경됐습니다. 작업을 재개하지 않습니다.",
    )
    return session.excel


def bind_print(core, selected):
    core.FINGERPRINT = None
    core._active_print_excel = None

    context = validate()
    app = app_module()

    require(
        Path(selected).resolve() == context["excel"],
        "현재 작업 엑셀과 인쇄 선택이 다릅니다.",
    )
    require(
        core.ROOT.resolve() == context["root"]
        and core.STORE.records.resolve()
        == app.STORE.records.resolve(),
        "발급·결제와 인쇄의 자료 폴더가 다릅니다.",
    )

    path = context["ledger_path"]

    require(
        path.is_file(),
        "이 작업 엑셀의 발급·결제 기록이 없습니다. "
        "발급·결제를 먼저 진행하세요.",
    )

    saved = read_json(path)
    loaded_path, loaded = core.STORE.load_excel(context["excel"])

    require(
        loaded_path.resolve() == path.resolve()
        and saved.get("fingerprint") == context["fingerprint"]
        and loaded.get("records") == saved.get("records"),
        "엑셀과 발급·결제 기록이 다릅니다.",
    )

    paid = [
        record
        for record in loaded["records"]
        if record.get("payment_status") == "결제 확인"
    ]
    require(paid, "현재 작업 엑셀에 결제 확인된 항목이 없습니다.")

    validate()
    require(
        read_json(path) == saved,
        "인쇄 준비 중 결제 기록이 변경됐습니다.",
    )

    original = getattr(
        core,
        "_session_original_paid_record",
        getattr(core, "_workbook_original_paid_record", core.paid_record),
    )
    core._session_original_paid_record = original
    expected = context["fingerprint"]

    def checked_paid_record(number, item):
        require(
            validate()["fingerprint"] == expected
            and core.FINGERPRINT == expected,
            "인쇄 중 작업 명단이 변경됐습니다.",
        )
        return original(number, item)

    core.FINGERPRINT = expected
    core._active_print_excel = dict(context)
    core.paid_record = checked_paid_record

    print(
        f"인쇄 명단: {context['excel'].name} / "
        f"결제 확인 {len(paid)}건"
    )
    return loaded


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
        name: folder / name
        for name in (
            "iros_app.py",
            "iros_print_range.py",
            "iros_recovery.py",
        )
    }
    originals = {
        name: path.read_bytes()
        for name, path in paths.items()
    }
    sources = {
        name: raw.decode("utf-8-sig").replace("\r\n", "\n")
        for name, raw in originals.items()
    }

    if "workbook_session.start()" in sources["iros_app.py"]:
        require(
            "workbook_session.bind_print(core, selected)"
            in sources["iros_print_range.py"]
            and "workbook_session.session_choose(self)"
            in sources["iros_recovery.py"]
            and "workbook_session.menu_items(MENU_ITEMS)"
            in sources["iros_app.py"],
            "엑셀 선택 기능의 설치 상태가 다릅니다.",
        )
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    for name, source in sources.items():
        tree = ast.parse(source)
        edits = []

        if name == "iros_app.py":
            chooser = function(tree, "choose_excel")

            require(
                not any(
                    getattr(node, "name", "") == "_choose_excel_dialog"
                    for node in tree.body
                ),
                "엑셀 선택 함수가 이미 변경돼 있습니다.",
            )

            edits.append((
                chooser.lineno - 1,
                chooser.lineno,
                "def choose_excel():\n"
                "    return workbook_session.selected_excel()\n\n"
                "def _choose_excel_dialog():\n",
            ))

            main = function(tree, "main")
            loop = next(
                node
                for node in main.body
                if isinstance(node, ast.While)
            )
            edits.append((
                loop.lineno - 1,
                loop.lineno - 1,
                "    if not workbook_session.start():\n"
                "        return\n",
            ))

            headers = [
                node
                for node in ast.walk(main)
                if isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "print"
                and any(
                    isinstance(arg, ast.Constant)
                    and arg.value == "기존 자료 위치:"
                    for arg in node.value.args
                )
            ]
            require(len(headers) == 1, "메뉴 표시 구조가 다릅니다.")

            node = headers[0]
            edits.append((
                node.end_lineno,
                node.end_lineno,
                " " * node.col_offset
                + "workbook_session.display()\n",
            ))

            menus = [
                node
                for node in ast.walk(main)
                if isinstance(node, ast.For)
                and isinstance(node.iter, ast.Call)
                and isinstance(node.iter.func, ast.Name)
                and node.iter.func.id == "enumerate"
                and node.iter.args
                and isinstance(node.iter.args[0], ast.Name)
                and node.iter.args[0].id == "MENU_ITEMS"
            ]
            require(
                len(menus) == 1,
                "메뉴 항목 표시 구조가 다릅니다.",
            )

            node = menus[0]
            edits.append((
                node.lineno - 1,
                node.body[0].lineno - 1,
                " " * node.col_offset
                + f"for {ast.unparse(node.target)} in "
                "enumerate(workbook_session.menu_items(MENU_ITEMS), 1):\n",
            ))

            actions = [
                node
                for node in ast.walk(main)
                if isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name)
                    and target.id == "actions"
                    for target in node.targets
                )
                and isinstance(node.value, ast.Dict)
            ]
            require(
                len(actions) == 1
                and all(
                    isinstance(key, ast.Constant)
                    for key in actions[0].value.keys
                ),
                "메뉴 연결 구조가 다릅니다.",
            )

            node = actions[0]
            require(
                {key.value for key in node.value.keys}
                == {"1", "2", "3", "4", "5", "6", "8", "9"},
                "기존 메뉴 번호 연결이 다릅니다.",
            )

            entries = {
                str(int(key.value) + (1 if int(key.value) >= 5 else 0)):
                ast.unparse(value)
                for key, value in zip(
                    node.value.keys, node.value.values
                )
            }
            entries["5"] = "workbook_session.change"

            replacement = " " * node.col_offset + "actions = {\n"
            for key in sorted(entries, key=int):
                replacement += (
                    " " * (node.col_offset + 4)
                    + f"{key!r}: {entries[key]},\n"
                )
            replacement += " " * node.col_offset + "}\n"

            edits.append((
                node.lineno - 1,
                node.end_lineno,
                replacement,
            ))

            for old, new in (("7", "8"), ("8", "9")):
                branches = [
                    node
                    for node in ast.walk(main)
                    if isinstance(node, ast.If)
                    and isinstance(node.test, ast.Compare)
                    and isinstance(node.test.left, ast.Name)
                    and node.test.left.id == "choice"
                    and len(node.test.ops) == 1
                    and isinstance(node.test.ops[0], ast.Eq)
                    and len(node.test.comparators) == 1
                    and isinstance(
                        node.test.comparators[0], ast.Constant
                    )
                    and node.test.comparators[0].value == old
                ]
                require(
                    len(branches) == 1,
                    "결제정보·중단 메뉴 분기가 다릅니다.",
                )

                node = branches[0]
                edits.append((
                    node.lineno - 1,
                    node.body[0].lineno - 1,
                    " " * node.col_offset
                    + f'if choice == "{new}":\n',
                ))

            menu = [
                node
                for node in tree.body
                if isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name)
                    and target.id == "MENU_ITEMS"
                    for target in node.targets
                )
            ]
            require(
                len(menu) == 1
                and isinstance(menu[0].value, (ast.Tuple, ast.List))
                and len(menu[0].value.elts) == 9,
                "기존 메뉴 항목 수가 다릅니다. 번호 확인이 필요합니다.",
            )

            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Expr)
                    and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)
                ):
                    call = node.value
                    if (
                        call.func.attr == "pop"
                        and isinstance(call.func.value, ast.Call)
                        and isinstance(call.func.value.func, ast.Name)
                        and call.func.value.func.id == "globals"
                        and call.args
                        and isinstance(call.args[0], ast.Constant)
                        and call.args[0].value
                        == "_recovery_selected_excel"
                    ):
                        edits.append((
                            node.lineno - 1,
                            node.end_lineno,
                            " " * node.col_offset
                            + "workbook_session.selected_excel()\n",
                        ))

                if (
                    isinstance(node, ast.Expr)
                    and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name)
                    and node.value.func.id == "print"
                    and any(
                        isinstance(arg, ast.Constant)
                        and arg.value
                        == (
                            "기존 집합건물 명단 전용입니다. "
                            "새 토지 명단 인쇄에는 사용하지 마세요."
                        )
                        for arg in node.value.args
                    )
                ):
                    edits.append((
                        node.lineno - 1,
                        node.end_lineno,
                        " " * node.col_offset
                        + 'print("현재 작업 엑셀의 결제 기록·사이트 목록·'
                        '기존 인쇄 이력을 대조합니다.")\n',
                    ))

        elif name == "iros_print_range.py":
            chooser = function(tree, "choose_excel")
            edits.append((
                chooser.lineno - 1,
                chooser.end_lineno,
                "def choose_excel():\n"
                "    return workbook_session.selected_excel()\n",
            ))

            main = function(tree, "main")
            bindings = []

            for node in ast.walk(main):
                if not (
                    isinstance(node, ast.Expr)
                    and isinstance(node.value, ast.Call)
                ):
                    continue

                call = node.value
                old_check = any(
                    isinstance(value, ast.Constant)
                    and value.value
                    == "현재 검증된 기존 집합건물 명단이 아닙니다."
                    for value in ast.walk(call)
                )
                bound = (
                    isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id == "print_workbook"
                    and call.func.attr == "bind"
                )
                if old_check or bound:
                    bindings.append(node)

            require(
                len(bindings) == 1,
                "인쇄 명단 연결 구조가 다릅니다.",
            )

            node = bindings[0]
            edits.append((
                node.lineno - 1,
                node.end_lineno,
                " " * node.col_offset
                + "workbook_session.bind_print(core, selected)\n",
            ))

        else:
            classes = [
                node
                for node in tree.body
                if isinstance(node, ast.ClassDef)
                and node.name == "Inputs"
            ]
            require(len(classes) == 1, "복구 입력 구조가 다릅니다.")

            choose = function(classes[0], "choose")
            edits.append((
                choose.lineno - 1,
                choose.end_lineno,
                "    def choose(self):\n"
                "        return workbook_session.session_choose(self)\n",
            ))

            tracker = function(tree, "track")
            wrapped = function(tracker, "wrapped")
            node = wrapped.body[0]
            edits.append((
                node.lineno - 1,
                node.lineno - 1,
                " " * node.col_offset
                + "workbook_session.check_active()\n",
            ))

            click = function(tree, "typed_click")
            node = click.body[0]
            edits.append((
                node.lineno - 1,
                node.lineno - 1,
                " " * node.col_offset
                + "workbook_session.check_active()\n",
            ))

        lines = source.splitlines(keepends=True)
        for first, last, replacement in sorted(edits, reverse=True):
            lines[first:last] = replacement.splitlines(keepends=True)

        updated = "".join(lines)

        if name == "iros_app.py":
            updated = updated.replace(
                "인쇄: 기존 집합건물 명단",
                "인쇄: 현재 작업 엑셀",
            )
            for old, new in (
                (
                    "일반 중단: 다른 실행창의 메뉴 7 / ",
                    "일반 중단: 다른 실행창의 메뉴 9 / ",
                ),
                (
                    "일반 중단: 다른 실행창의 메뉴 8 / ",
                    "일반 중단: 다른 실행창의 메뉴 9 / ",
                ),
                (
                    "수정은 메뉴 5에서 가능합니다.",
                    "수정은 메뉴 8에서 가능합니다.",
                ),
                (
                    "메뉴 5에서 결제수단 수정 후 ",
                    "메뉴 8에서 결제수단 수정 후 ",
                ),
                (
                    "메뉴 3 또는 4에서 먼저 대조하세요.",
                    "메뉴 6에서 결제 결과를 먼저 대조하세요.",
                ),
                (
                    "메뉴 3에서 대조하세요. 재결제하지 않습니다.",
                    "메뉴 6에서 대조하세요. 재결제하지 않습니다.",
                ),
            ):
                updated = updated.replace(old, new)

        elif name == "iros_recovery.py":
            updated = updated.replace(
                "메뉴 3·4에서 확인하세요.",
                "메뉴 6·7에서 확인하세요.",
            )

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
            "import iros_workbook_session as workbook_session\n"
        ]
        sources[name] = "".join(lines)
        compile(sources[name], name, "exec")

    backup = (
        folder
        / "workbook_session_backups"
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
            temporary = path.with_name(path.name + ".session_tmp")
            temporary.write_text(sources[name], encoding="utf-8")
            os.replace(temporary, path)

    except BaseException:
        for name, path in paths.items():
            path.write_bytes(originals[name])
        raise

    print("시작 시 엑셀 선택·공유·5번 명단 변경 설치 완료.")
    print("원본 백업:", backup)
    print("엑셀과 기존 발급·결제·인쇄 기록은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_workbook_session.py --install"
        )
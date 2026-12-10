"""선택한 엑셀과 발급·결제 기록 연결. 기존 인쇄 이력 유지."""

import ast
from datetime import datetime
import hashlib
import os
from pathlib import Path
import sys

from iros_store import require, read_json


def fingerprint(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_active(core):
    context = getattr(core, "_active_print_excel", None)

    require(
        context is not None,
        "인쇄할 엑셀을 먼저 선택해주세요.",
    )
    require(
        core.FINGERPRINT == context["fingerprint"]
        and core.ROOT.resolve() == context["root"],
        "인쇄 명단 연결이 변경됐습니다.",
    )
    require(
        context["excel"].is_file(),
        "선택한 엑셀을 찾지 못했습니다.",
    )
    require(
        fingerprint(context["excel"]) == context["fingerprint"],
        "선택한 엑셀이 인쇄 준비 후 변경됐습니다. "
        "발급·결제에 사용한 파일을 그대로 선택하세요.",
    )


def bind(core, selected):
    import iros_app as app

    # 선택 실패 시 이전 명단을 사용하지 않도록 연결을 해제합니다.
    core.FINGERPRINT = None
    core._active_print_excel = None

    excel = Path(selected).resolve()

    require(excel.is_file(), "선택한 엑셀을 찾지 못했습니다.")
    require(
        core.ROOT.resolve() == app.DATA_ROOT.resolve()
        and core.STORE.records.resolve()
        == app.STORE.records.resolve(),
        "발급·결제와 인쇄의 자료 폴더가 다릅니다.",
    )

    digest = fingerprint(excel)
    expected = core.ROOT / "iros_records" / f"{digest}.json"

    require(
        expected.is_file(),
        "선택한 엑셀의 발급·결제 기록이 없습니다. "
        "발급·결제에 사용한 엑셀을 수정하지 않은 상태로 선택하세요.",
    )

    saved = read_json(expected)

    require(
        saved.get("fingerprint") == digest,
        "엑셀과 결제 기록의 식별값이 다릅니다.",
    )

    # 기존 검증으로 엑셀의 행·주소·이름을 대조합니다.
    # load_excel은 여기서 기록을 저장하지 않습니다.
    path, loaded = core.STORE.load_excel(excel)

    require(
        path.resolve() == expected.resolve()
        and loaded.get("fingerprint") == digest
        and loaded.get("records") == saved.get("records"),
        "선택한 엑셀의 행과 기존 발급·결제 기록이 다릅니다.",
    )

    paid = [
        record
        for record in loaded["records"]
        if record.get("payment_status") == "결제 확인"
    ]

    require(paid, "이 명단에 결제 확인된 항목이 없습니다.")

    require(
        fingerprint(excel) == digest
        and read_json(expected) == saved,
        "명단을 확인하는 중 엑셀 또는 결제 기록이 변경됐습니다.",
    )

    original = getattr(
        core,
        "_workbook_original_paid_record",
        core.paid_record,
    )
    core._workbook_original_paid_record = original

    def checked_paid_record(number, item):
        validate_active(core)
        return original(number, item)

    core._active_print_excel = {
        "excel": excel,
        "fingerprint": digest,
        "root": core.ROOT.resolve(),
    }
    core.FINGERPRINT = digest
    core.paid_record = checked_paid_record

    print("인쇄 명단:", excel.name)
    print(
        f"이 명단의 결제 확인: {len(paid)}건 / "
        "기존 인쇄 이력은 별도로 대조합니다."
    )

    return loaded


def install():
    folder = Path(__file__).resolve().parent

    paths = {
        name: folder / name
        for name in ("iros_print_range.py", "iros_app.py")
    }
    originals = {
        name: path.read_bytes()
        for name, path in paths.items()
    }
    sources = {
        name: raw.decode("utf-8-sig").replace("\r\n", "\n")
        for name, raw in originals.items()
    }

    source = sources["iros_print_range.py"]

    if "print_workbook.bind(core, selected)" in source:
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    tree = ast.parse(source)

    main = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "main"
    )

    checks = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and isinstance(node.value.func.value, ast.Name)
        and node.value.func.value.id == "core"
        and node.value.func.attr == "require"
        and any(
            isinstance(child, ast.Constant)
            and child.value
            == "현재 검증된 기존 집합건물 명단이 아닙니다."
            for child in ast.walk(node)
        )
    ]

    require(
        len(checks) == 1,
        "기존 명단 검사 구조가 다릅니다. 파일을 변경하지 않습니다.",
    )

    imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.module == "iros_store"
    ]

    require(len(imports) == 1, "가져오기 구조가 다릅니다.")

    node = checks[0]

    changes = [
        (
            node.lineno - 1,
            node.end_lineno,
            " " * node.col_offset
            + "print_workbook.bind(core, selected)\n",
        ),
        (
            imports[0].lineno - 1,
            imports[0].lineno - 1,
            "import iros_print_workbook as print_workbook\n",
        ),
    ]

    lines = source.splitlines(keepends=True)

    for first, last, text in sorted(changes, reverse=True):
        lines[first:last] = text.splitlines(keepends=True)

    sources["iros_print_range.py"] = "".join(lines).replace(
        "기존 집합건물 명단 선택",
        "인쇄할 발급·결제 명단 선택",
    )

    app = sources["iros_app.py"]
    app_tree = ast.parse(app)

    run = next(
        node
        for node in app_tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "run_printing"
    )

    old_notice = (
        "기존 집합건물 명단 전용입니다. "
        "새 토지 명단 인쇄에는 사용하지 마세요."
    )

    notices = [
        node
        for node in ast.walk(run)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "print"
        and any(
            isinstance(child, ast.Constant)
            and child.value == old_notice
            for child in ast.walk(node)
        )
    ]

    lines = app.splitlines(keepends=True)

    for node in sorted(
        notices, key=lambda item: item.lineno, reverse=True
    ):
        lines[node.lineno - 1:node.end_lineno] = [
            " " * node.col_offset
            + 'print("선택한 명단의 결제 기록·사이트 목록·'
            '기존 인쇄 이력을 대조합니다.")\n'
        ]

    sources["iros_app.py"] = "".join(lines).replace(
        "인쇄: 기존 집합건물 명단",
        "인쇄: 선택한 발급·결제 명단",
    )

    for name, content in sources.items():
        compile(content, name, "exec")

    backup = (
        folder
        / "print_workbook_backups"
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
                path.name + ".workbook_tmp"
            )
            temporary.write_text(
                sources[name], encoding="utf-8"
            )
            os.replace(temporary, path)

    except BaseException:
        for name, path in paths.items():
            path.write_bytes(originals[name])
        raise

    print("선택한 발급·결제 명단 인쇄 연결 설치 완료.")
    print("원본 백업:", backup)
    print("엑셀·결제 기록·기존 인쇄 이력은 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_print_workbook.py --install"
        )
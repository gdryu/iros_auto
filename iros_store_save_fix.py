"""변경 없는 기록 저장 생략과 파일 교체 접근 거부 재시도."""

import ast
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from iros_store import StopWork, require


DELAYS = (0.25, 0.5, 1, 2, 3, 5)


def save_json(path, data):
    path = Path(path)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)

    try:
        if path.read_text(encoding="utf-8-sig") == payload:
            return
    except (FileNotFoundError, PermissionError):
        pass

    temporary = None
    complete = False

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary = file.name
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())

        complete = True

        for attempt in range(len(DELAYS) + 1):
            try:
                os.replace(temporary, path)
                temporary = None
                return

            except PermissionError as error:
                if attempt == len(DELAYS):
                    code = (
                        getattr(error, "winerror", None)
                        or error.errno
                    )

                    raise StopWork(
                        "기록 파일 교체 접근 거부가 계속됩니다.\n"
                        f"대상 기록: {path}\n"
                        f"저장 대기 파일: {temporary}\n"
                        f"운영체제 오류 코드: {code}\n"
                        "저장 대기 파일은 보존했습니다. "
                        "임의로 덮어쓰지 마세요.\n"
                        "등록·결제를 다시 요청하지 않고 "
                        "저장을 중단했습니다."
                    ) from None

                print(
                    f"기록 파일 교체 대기 "
                    f"{attempt + 1}/{len(DELAYS)}: "
                    f"{path.name} / {DELAYS[attempt]}초"
                )
                time.sleep(DELAYS[attempt])

    finally:
        # 완전히 기록된 임시 파일은 저장 실패 시 보존합니다.
        if temporary and not complete:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def install():
    path = Path(__file__).resolve().with_name("iros_store.py")
    raw = path.read_bytes()
    source = raw.decode("utf-8-sig").replace("\r\n", "\n")

    if "iros_store_save_fix import save_json" in source:
        print("이미 설치돼 있습니다. 프로그램을 다시 실행해주세요.")
        return

    tree = ast.parse(source)
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "save_json"
    ]

    require(
        len(functions) == 1,
        "기록 저장 함수 구조가 다릅니다. 변경하지 않습니다.",
    )

    node = functions[0]

    require(
        [arg.arg for arg in node.args.args] == ["path", "data"],
        "저장 함수 인수가 다릅니다.",
    )

    replacement = (
        "def save_json(path, data):\n"
        "    from iros_store_save_fix import "
        "save_json as save_with_retry\n"
        "    return save_with_retry(path, data)\n"
    )

    lines = source.splitlines(keepends=True)
    lines[node.lineno - 1:node.end_lineno] = (
        replacement.splitlines(keepends=True)
    )
    updated = "".join(lines)
    compile(updated, str(path), "exec")

    backup = (
        path.parent
        / "store_save_backups"
        / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )
    backup.mkdir(parents=True)
    (backup / path.name).write_bytes(raw)

    require(
        path.read_bytes() == raw,
        "확인 중 파일이 바뀌었습니다.",
    )

    temporary = path.with_name(path.name + ".save_fix_tmp")
    temporary.write_text(updated, encoding="utf-8")
    os.replace(temporary, path)

    print("기록 저장 보완 설치 완료.")
    print("원본 백업:", backup)
    print("기존 업무 기록과 결제 요청 코드는 변경하지 않았습니다.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        print(
            "설치: python -X utf8 "
            "iros_store_save_fix.py --install"
        )
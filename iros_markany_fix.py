import ctypes
import sys
import time

import iros_print_one as core
import iros_auto_recovery as auto
from iros_print_support import diagnose


def close_known_markany_error(frame, number):
    return auto.close_known_markany_error(frame, number)


def recover57():
    raise core.StopWork("57행 전용 복구는 사용하지 않습니다. 기존 실물 확인 기록을 보존하고 메인 메뉴의 발급순 인쇄를 이용하세요.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--recover57"]:
        recover57()
    elif not sys.argv[1:]:
        print("이미 설치된 오류 복구용 파일입니다.")
        print("57행 복구 명령:")
        print("python -X utf8 iros_markany_fix.py --recover57")
    else:
        raise SystemExit("지원하지 않는 실행 옵션입니다.")
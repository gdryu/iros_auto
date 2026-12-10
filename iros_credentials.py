import ctypes
import getpass
import json
import os
import warnings
from ctypes import wintypes
from pathlib import Path


FOLDER = Path(__file__).resolve().parent.parent / "iros_private"
FILE = FOLDER / "payment.bin"


class BLOB(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("data", ctypes.POINTER(ctypes.c_ubyte)),
    ]


crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(BLOB),
    wintypes.LPCWSTR,
    ctypes.POINTER(BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(BLOB),
]
crypt32.CryptProtectData.restype = wintypes.BOOL

crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(BLOB),
    ctypes.c_void_p,
    ctypes.POINTER(BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(BLOB),
]
crypt32.CryptUnprotectData.restype = wintypes.BOOL

kernel32.LocalFree.argtypes = [ctypes.c_void_p]
kernel32.LocalFree.restype = ctypes.c_void_p


def transform(data, decrypt=False):
    buffer = ctypes.create_string_buffer(data)
    source = BLOB(
        len(data),
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    destination = BLOB()

    if decrypt:
        success = crypt32.CryptUnprotectData(
            ctypes.byref(source),
            None,
            None,
            None,
            None,
            1,
            ctypes.byref(destination),
        )
    else:
        # 현재 윈도우 사용자 계정에 연결해 암호화합니다.
        success = crypt32.CryptProtectData(
            ctypes.byref(source),
            "IROS payment",
            None,
            None,
            None,
            1,
            ctypes.byref(destination),
        )

    if not success:
        raise RuntimeError("윈도우 암호화 또는 복호화에 실패했습니다.")

    try:
        return ctypes.string_at(
            destination.data,
            destination.size,
        )
    finally:
        kernel32.LocalFree(
            ctypes.cast(destination.data, ctypes.c_void_p)
        )


def load_credentials():
    raw = transform(FILE.read_bytes(), decrypt=True)
    data = json.loads(raw.decode("utf-8"))

    if (
        data.get("version") != 1
        or not isinstance(data.get("code1"), str)
        or not isinstance(data.get("code2"), str)
        or not isinstance(data.get("password"), str)
        or len(data["code1"]) != 8
        or len(data["code2"]) != 4
        or not 1 <= len(data["password"]) <= 9
    ):
        raise RuntimeError("저장된 결제정보 형식이 다릅니다.")

    return data


def secret_input(prompt):
    import msvcrt

    print(prompt, end="", flush=True)
    characters = []

    while True:
        key = msvcrt.getwch()

        if key == "\x03":
            print()
            raise KeyboardInterrupt

        if key == "\r":
            print(f"  ({len(characters)}자리)")
            return "".join(characters)

        if key == "\b":
            if characters:
                characters.pop()
                print("\b \b", end="", flush=True)
            continue

        if key in ("\x00", "\xe0"):
            msvcrt.getwch()
            continue

        if key.isprintable():
            characters.append(key)
            print("*", end="", flush=True)


def main():
    from iros_keys import ask_key
    if FILE.exists():
        load_credentials()
        print("기존 암호화 파일을 불러왔습니다.")
        if ask_key("저장된 번호·비밀번호를 새로 입력해 바꿀까요?", "승인") != "승인":
            return
    data = {
        "version": 1,
        "code1": secret_input("번호 앞 8자리: "),
        "code2": secret_input("번호 뒤 4자리: "),
        "password": secret_input("비밀번호: "),
    }
    if len(data['code1']) != 8 or len(data['code2']) != 4 or not 1 <= len(data['password']) <= 9:
        raise RuntimeError("번호 또는 비밀번호 길이를 확인하세요.")
    payload = json.dumps(data).encode('utf-8')
    encrypted = transform(payload)
    if transform(encrypted, decrypt=True) != payload:
        raise RuntimeError("암호화 검증에 실패했습니다.")
    FOLDER.mkdir(exist_ok=True)
    temporary = FILE.with_suffix('.tmp')
    with temporary.open('wb') as file:
        file.write(encrypted)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(FILE)
    if load_credentials() != data:
        raise RuntimeError("저장 후 확인 실패")
    print("결제정보 암호화 저장 및 불러오기 확인 완료.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n취소했습니다.")
    except Exception:
        print("암호화 테스트를 완료하지 못했습니다.")
        print("입력 정보와 오류 원문은 출력하지 않습니다.")


def ask_key(message, approved):
    import msvcrt
    # 이전에 눌러둔 키로 실수 승인하지 않도록 비웁니다.
    while msvcrt.kbhit():
        msvcrt.getwch()

    print("\n" + message)
    print("[Y] 승인 / [N] 취소 — Enter 없이 한 번 누르세요.", flush=True)

    while True:
        key = msvcrt.getwch()

        if key == "\x03":
            raise KeyboardInterrupt

        if key in ("\x00", "\xe0"):
            msvcrt.getwch()
            continue

        if key.lower() == "y":
            print("Y — 승인")
            return approved

        if key.lower() == "n":
            print("N — 취소")
            return ""

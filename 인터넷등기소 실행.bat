@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || (
    echo 실행 폴더를 열 수 없습니다.
    pause
    exit /b 1
)
if not exist "iros_app.py" (
    echo 이 배치파일을 iros_app.py와 같은 폴더에 놓아 주세요.
    popd
    pause
    exit /b 1
)
py -3 -X utf8 "iros_app.py"
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%

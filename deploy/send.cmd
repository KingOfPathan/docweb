@echo off
rem Sends this version of DocWeb to the NAS and installs it there. Uses ssh and tar, which are part of Windows 10 and 11.
rem   deploy\send.cmd root@192.168.1.50 /mnt/tank/apps/docweb
rem   deploy\send.cmd root@192.168.1.50 /mnt/tank/apps/docweb undo
rem   deploy\send.cmd root@192.168.1.50 /mnt/tank/apps/docweb undo --to 1.8.0
rem   deploy\send.cmd root@192.168.1.50 /mnt/tank/apps/docweb history
setlocal
for %%P in (ssh tar) do where %%P >nul 2>nul || (
  echo %%P is missing on this PC. Windows 10 and 11 have it: Settings, Optional features, OpenSSH Client.
  exit /b 2
)
if "%~2"=="" (
  echo Usage: deploy\send.cmd root@NAS-ADDRESS DOCWEB-FOLDER [undo, history]
  exit /b 2
)
if not "%~3"=="" (
  ssh -t "%~1" "python3 '%~2/updates/update.py' %~3 %~4 %~5"
  exit /b
)
for %%I in ("%~dp0..") do (
  set "PARENT=%%~dpI"
  set "NAME=%%~nxI"
)
tar --exclude __pycache__ --exclude .git -C "%PARENT%." -czf - "%NAME%" | ssh "%~1" "cd '%~2/config' && mkdir -p -m 700 ../updates/packages && cd ../updates/packages && d=$(mktemp -d XXXXXXXX) && tar --no-same-owner -xzf - -C $d && python3 $d/'%NAME%'/deploy/update.py --data '%~2'"

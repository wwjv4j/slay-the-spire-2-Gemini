@echo off
setlocal
cd /d "%~dp0" || goto :failed
set "dest=G:\software\steam\steamapps\common\Slay the Spire 2\mods\HelloSpire"

"%ProgramFiles%\dotnet\dotnet.exe" build "HelloSpire.csproj" -c Release || goto :failed
if not exist "%dest%\" mkdir "%dest%" || goto :failed
copy /y "bin\Release\net9.0\HelloSpire.dll" "%dest%\" || goto :failed
copy /y "HelloSpire.json" "%dest%\" || goto :failed

echo HelloSpire installed. Start the game from Steam.
echo Log: "%APPDATA%\SlayTheSpire2\logs\godot.log"
pause
exit /b 0

:failed
echo Build or installation failed. See the error above.
pause
exit /b 1

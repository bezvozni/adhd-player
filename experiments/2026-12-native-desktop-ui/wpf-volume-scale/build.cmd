@echo off
rem Builds VolumeScale.exe with the C# compiler that ships with Windows (.NET Framework 4.x): nothing to install.
rem build.cmd        a window program (double-click run.cmd)
rem build.cmd exe    a console program that prints what it does (CI)
setlocal
cd /d "%~dp0"
set FW=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319
set TARGET=winexe
if /i "%1"=="exe" set TARGET=exe
"%FW%\csc.exe" /nologo /langversion:5 /target:%TARGET% /platform:x64 /optimize+ /out:VolumeScale.exe /win32manifest:app.manifest ^
  /reference:"%FW%\WPF\PresentationFramework.dll" /reference:"%FW%\WPF\PresentationCore.dll" ^
  /reference:"%FW%\WPF\WindowsBase.dll" /reference:"%FW%\System.Xaml.dll" ^
  /reference:System.Core.dll /reference:System.Xml.dll /reference:System.Web.Extensions.dll /reference:System.Drawing.dll ^
  VolumeScale.cs SelfTest.cs
if errorlevel 1 exit /b 1
for %%F in (VolumeScale.exe) do echo VolumeScale.exe: %%~zF bytes

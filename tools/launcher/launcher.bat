@echo off
rem Media-skills launcher (issue #210): double-click entry point for Windows.
rem Uses the installed Python only (no downloads, no admin).
py -I "%~dp0launcher.py" %*

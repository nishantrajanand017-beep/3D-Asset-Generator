@echo off
rem Same as start.bat, but with the AI chat switched off:
rem attach an image -> it generates straight away with the model picked in the dropdown.
set LLM_PROVIDERS=none
call "%~dp0start.bat"

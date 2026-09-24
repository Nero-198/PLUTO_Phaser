@echo off
cd /d "%~dp0.."
python wifi_beamformer_v2\live_gui.py
if errorlevel 1 pause

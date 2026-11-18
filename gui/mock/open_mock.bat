@echo off
rem TTL モックGUI を既定のブラウザで開く。先に別の窓で `ttl serve` を動かしておく。
start "" "%~dp0index.html"

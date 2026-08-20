#!/bin/sh
python worker.py &
python reconciler.py &
exec uvicorn main:app --host 0.0.0.0 --port ${PORT}

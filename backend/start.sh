#!/bin/sh

python -c "from database import engine, Base; import models; Base.metadata.create_all(bind=engine); print('DATABASE TABLES READY')"

python worker.py &
python reconciler.py &

exec uvicorn main:app --host 0.0.0.0 --port ${PORT}
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY __init__.py lifecycle.py main.py site_releases.py hub_config.py hub_status.py hub_control.py controller.py /app/shared_manager/
COPY templates /app/shared_manager/templates
COPY static /app/shared_manager/static
USER 65532:65532
CMD exec gunicorn --bind ":${PORT:-8080}" --workers 2 --threads 4 'shared_manager.main:create_app()'

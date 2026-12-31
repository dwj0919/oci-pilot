FROM python:3.12-slim

# VNC 图形控制台的 SSH 隧道靠系统 OpenSSH 客户端 (app/vnc.py), slim 镜像默认不带
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY web/ ./web/

ENV OCI_PILOT_DATA=/data
VOLUME /data
EXPOSE 9528

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "9528"]

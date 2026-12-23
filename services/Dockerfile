# Shared image for all Python microservices (one base layer keeps disk small).
FROM python:3.12-slim

RUN pip install --no-cache-dir \
      fastapi==0.115.6 \
      "uvicorn[standard]==0.34.0" \
      requests==2.32.3 \
      youtube-transcript-api==1.2.6 \
      PyJWT==2.10.1 \
      bcrypt==4.2.1

WORKDIR /svc
COPY common/ /svc/common/
COPY auth/ /svc/auth/
COPY catalog/ /svc/catalog/
COPY progress/ /svc/progress/
COPY media/ /svc/media/
COPY assistant/ /svc/assistant/

ENV PYTHONUNBUFFERED=1 PYTHONPATH=/svc
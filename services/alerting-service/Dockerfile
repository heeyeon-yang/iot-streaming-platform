# Build context is services/ (not services/alerting-service) so the shared iot_common
# package can be copied in. CI: docker build -f services/alerting-service/Dockerfile services
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY alerting-service/requirements.txt ./
RUN pip install -r requirements.txt

COPY common/iot_common ./iot_common
COPY alerting-service/main.py ./

# Matches runAsUser in the Deployment; no home dir or shell needed.
RUN useradd --system --uid 10001 --no-create-home app
USER 10001

EXPOSE 8080

CMD ["python", "main.py"]

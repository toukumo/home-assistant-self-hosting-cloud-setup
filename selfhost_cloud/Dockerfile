FROM python:3.14-slim@sha256:0514bc76712d64f8bb48adcb95b1ab0d88c69fee95d62fe4c18ee948bee9b1e1
RUN python -m pip install --no-cache-dir cryptography==50.0.2 PyYAML==6.0.3 \
    && python -m pip uninstall --yes pip
WORKDIR /app
COPY app/ /app/
ENV SELFHOST_APP_VERSION=1.10.0
CMD ["python", "-B", "/app/main.py"]

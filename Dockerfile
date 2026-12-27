FROM python:3.13-alpine
WORKDIR /app
COPY server.py LICENSE /app/
COPY licenses /app/licenses
COPY static /app/static
RUN adduser -D -H -u 1000 app && mkdir -p /data && chown app /data
USER app
ENV DATA_DIR=/data PORT=8090 PYTHONUNBUFFERED=1
EXPOSE 8090
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD wget -qO- "http://127.0.0.1:${PORT}/healthz" >/dev/null || exit 1
CMD ["python", "/app/server.py"]

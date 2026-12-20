FROM python:3.12-slim

# gcc + swig let pip build lgpio (Raspberry Pi 5 GPIO) if no wheel matches.
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc swig \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY arivien ./arivien
RUN pip install --no-cache-dir ".[serial]" \
 && (pip install --no-cache-dir ".[gpio]" || echo "GPIO extras unavailable on this platform; gpio driver disabled")

# Run as an unprivileged user. Access to the relay hardware (/dev/gpiochip*,
# /dev/ttyUSB*) is granted per box with group_add in compose.hailo.yml /
# compose.jetson.yml, not by running as root.
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin arivien \
 && mkdir -p /data && chown arivien:arivien /data
USER arivien

EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["python", "-m", "arivien.app", "--config", "/config/arivien.yml"]

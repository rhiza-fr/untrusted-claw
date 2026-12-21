FROM python:3.14-slim-trixie
RUN pip install --no-cache-dir devpi-server==6.21.0
RUN useradd --system --home /data devpi && mkdir /data && chown devpi:devpi /data
USER devpi
VOLUME /data
EXPOSE 3141
CMD ["sh", "-c", "[ -f /data/.serverversion ] || devpi-init --serverdir /data; exec devpi-server --serverdir /data --host 0.0.0.0 --port 3141 --request-timeout 60"]

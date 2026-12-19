# readsb, pinned to the build adsb-service runs (v3.16.16, d9a4c62) so the org
# runs one readsb. Network-only build for now: the USB dongle needs RTLSDR=yes
# and a librtlsdr built with -DDETACH_KERNEL_DRIVER=ON, which arrive with the
# dongle work (docs/DESIGN.md, build order step 4).
FROM python:3.12-slim-bookworm AS readsb

ARG READSB_COMMIT=d9a4c62655490e70d07704e207738bb9c6cffde1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential ca-certificates git pkg-config libncurses-dev zlib1g-dev libzstd-dev \
    && rm -rf /var/lib/apt/lists/*

RUN git clone https://github.com/wiedehopf/readsb.git /src \
    && git -C /src checkout --quiet "$READSB_COMMIT" \
    && make -C /src -j"$(nproc)" OPTIMIZE="-O2" readsb

FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends libncurses6 zlib1g libzstd1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=readsb /src/readsb /usr/local/bin/readsb

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY retina_adsb_node.py .

# readsb writes aircraft.json here every second; mount a tmpfs over it.
RUN mkdir -p /run/readsb

ENTRYPOINT ["python", "/app/retina_adsb_node.py"]

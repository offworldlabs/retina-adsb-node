# readsb, pinned to the build adsb-service runs (v3.16.16, d9a4c62) so the org
# runs one readsb, built with RTL-SDR support for the USB dongle.
#
# librtlsdr is built from source with -DDETACH_KERNEL_DRIVER=ON, so readsb can
# take the dongle from the kernel's TV-tuner driver (dvb_usb_rtl28xxu) on nodes
# where owl-os does not block it (docs/DESIGN.md, section 5).
FROM python:3.12-slim-bookworm AS build

ARG RTLSDR_COMMIT=797f8143266d983c56d8f35d2d442527529dd8a5
ARG READSB_COMMIT=d9a4c62655490e70d07704e207738bb9c6cffde1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential ca-certificates cmake git pkg-config \
        libusb-1.0-0-dev libncurses-dev zlib1g-dev libzstd-dev \
    && rm -rf /var/lib/apt/lists/*

# librtlsdr v2.0.3
RUN git clone https://github.com/osmocom/rtl-sdr.git /rtlsdr \
    && git -C /rtlsdr checkout --quiet "$RTLSDR_COMMIT" \
    && cmake -S /rtlsdr -B /rtlsdr/build -DCMAKE_BUILD_TYPE=Release \
        -DDETACH_KERNEL_DRIVER=ON -DINSTALL_UDEV_RULES=OFF \
    && cmake --build /rtlsdr/build -j"$(nproc)" \
    && cmake --install /rtlsdr/build

RUN git clone https://github.com/wiedehopf/readsb.git /src \
    && git -C /src checkout --quiet "$READSB_COMMIT" \
    && make -C /src -j"$(nproc)" OPTIMIZE="-O2" RTLSDR=yes readsb

FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends libncurses6 zlib1g libzstd1 libusb-1.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /usr/local/lib/librtlsdr.so* /usr/local/lib/
# rtl_test is kept for diagnosing a dongle on a node: docker exec ... rtl_test -t
COPY --from=build /src/readsb /usr/local/bin/rtl_test /usr/local/bin/
RUN ldconfig

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY retina_adsb_node/ ./retina_adsb_node/

# readsb writes aircraft.json here every second; mount a tmpfs over it.
RUN mkdir -p /run/readsb

ENTRYPOINT ["python", "-m", "retina_adsb_node"]

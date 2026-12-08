FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    dbus \
    dbus-x11 \
    fontconfig \
    libnotify-bin \
    libx11-6 \
    libxext6 \
    libxft2 \
    libxrender1 \
    libxss1 \
    openbox \
    xclip \
    xterm \
    xvfb \
    && rm -rf /var/lib/apt/lists/*

RUN curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh

ENV UV_PYTHON_INSTALL_DIR=/opt/python
RUN uv python install 3.12 \
    && uv venv --python 3.12 /opt/venv \
    && uv pip install --python /opt/venv/bin/python \
        "mcp==1.30.0" \
        "pillow==13.0.0" \
        "python-xlib==0.33" \
        "pytest>=8"

ENV PATH="/opt/venv/bin:${PATH}"
ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8
ENV XLOCALEDIR=/usr/share/X11/locale

WORKDIR /app
COPY cu /app/cu
COPY tests /app/tests
COPY docker/linux-x11 /app/docker/linux-x11

RUN chmod +x /app/docker/linux-x11/run_tests.sh /app/docker/linux-x11/tk_entry_app.py

ENTRYPOINT ["/app/docker/linux-x11/run_tests.sh"]

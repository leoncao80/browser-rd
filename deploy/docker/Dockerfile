# SPDX-License-Identifier: AGPL-3.0-or-later
# browser-rd agent container (Linux X11 host).
# The container shares the host X11 socket and DISPLAY; see docker-compose.yml.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg xclip xdotool x11-utils \
      libx11-6 libxext6 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY agent.py run.sh ./
COPY static ./static
COPY config ./config

ENV PYTHONUNBUFFERED=1 \
    RD_QUIET=1 \
    DISPLAY=:0 \
    XAUTHORITY=/host-xauth/.Xauthority

EXPOSE 8797
VOLUME ["/root/.config/rd-agent", "/root/.cache/rd-agent"]

ENTRYPOINT ["python3", "agent.py"]

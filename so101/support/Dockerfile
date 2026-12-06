# syntax=docker/dockerfile:1
FROM ubuntu:24.04@sha256:73b999393d07f2bf65a40373778a44dc9a6d54ad7718d29247d8ff9413c4d6a8

ARG LEROBOT_REVISION=410c095eacc0011d998a73383eb94abed2715af0
ARG USER_UID=10001
ARG USER_GID=10001

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    HOME=/workspace \
    XDG_CACHE_HOME=/workspace/data/cache \
    XDG_CONFIG_HOME=/workspace/.config \
    HF_HOME=/workspace/data/cache/huggingface \
    HF_LEROBOT_HOME=/workspace/data/datasets \
    HF_LEROBOT_CALIBRATION=/workspace/data/calibration

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        bash bash-completion ca-certificates curl git \
        micro nano tmux procps less \
        python3 python3-venv \
        ffmpeg libglib2.0-0t64 libgl1 libusb-1.0-0 \
        usbutils v4l-utils tini \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv \
    && python -m pip install --no-cache-dir pip==25.3 \
    && python -m pip install --no-cache-dir \
        torch==2.10.0 torchvision==0.25.0 \
        --index-url https://download.pytorch.org/whl/cpu

# Pin the source commit as well as the matching CPU torch/torchvision versions.
RUN --mount=type=cache,target=/tmp/pip-cache \
    python -m pip install --cache-dir=/tmp/pip-cache \
        "lerobot[feetech,deepdiff-dep] @ git+https://github.com/huggingface/lerobot.git@${LEROBOT_REVISION}" \
    && python -m pip check \
    && python -m pip freeze > /opt/installed-requirements.txt

# TorchCodec needs the shared Python runtime in addition to Ubuntu's FFmpeg.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libpython3.12t64 \
    && rm -rf /var/lib/apt/lists/*

# Dataset recording and viewing use the existing CPU PyTorch installation.
RUN --mount=type=cache,target=/tmp/pip-cache \
    python -m pip install --cache-dir=/tmp/pip-cache \
        --index-url https://download.pytorch.org/whl/cpu torchcodec==0.10.0 \
    && python -m pip install --cache-dir=/tmp/pip-cache 'rerun-sdk==0.33.1' 'pyzmq==27.1.0' 'lerobot[dataset,smolvla]==0.7.0' \
    && python -m pip check \
    && python -c 'import torchcodec' \
    && python -m pip freeze > /opt/installed-requirements.txt

RUN groupadd --gid "${USER_GID}" robot \
    && useradd --uid "${USER_UID}" --gid "${USER_GID}" \
        --home-dir /workspace --no-create-home --shell /bin/bash robot \
    && install -d -o robot -g robot /workspace \
    && chown -R robot:robot /workspace

COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/so101-entrypoint
COPY docker/bashrc.sh /etc/so101-bashrc
COPY --chmod=755 docker/so101_tools.py /usr/local/bin/so101_tools.py
COPY docker/so101_motors.py docker/so101_teleop.py docker/so101_dataset.py /usr/local/bin/
COPY macos/bridge.py /opt/so101/bridge.py
RUN sed -i 's/\r$//' /usr/local/bin/so101-entrypoint /etc/so101-bashrc /usr/local/bin/so101_tools.py /usr/local/bin/so101_motors.py /usr/local/bin/so101_teleop.py /usr/local/bin/so101_dataset.py /opt/so101/bridge.py \
    && ln -s /usr/local/bin/so101_tools.py /usr/local/bin/so101 \
    && printf '\n. /etc/so101-bashrc\n' >> /etc/bash.bashrc

ENV TERM=xterm-256color

# Xet needs a Linux filesystem for its cache. Keep the Hub login under HF_HOME.
ENV HF_XET_CACHE=/tmp/so101-hf-xet

LABEL org.opencontainers.image.title="SO-101 teleoperation environment" \
      org.opencontainers.image.description="SO-101 teleoperation and dataset recording; CPU only" \
      io.so101.lerobot.revision="${LEROBOT_REVISION}"
LABEL io.so101.interface="21"

WORKDIR /workspace
USER robot
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/usr/local/bin/so101-entrypoint"]
CMD ["sleep", "infinity"]

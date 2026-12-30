# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS package
WORKDIR /src
COPY pyproject.toml .
COPY fireproject fireproject
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.12-slim-bookworm AS api
WORKDIR /app
RUN --mount=from=package,source=/wheels,target=/wheels pip install --no-cache-dir --no-index --find-links=/wheels fireproject
RUN mkdir -p /app/data/projects /app/data/state && chown -R 10001:10001 /app/data
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["python","-m","fireproject","--root","/app/data/projects","--state-dir","/app/data/state","--host","0.0.0.0","--port","8202","--generate-token"]

FROM mambaorg/micromamba:2.10.0 AS mamba
FROM python:3.12-slim-bookworm AS guest
COPY --from=mamba /bin/micromamba /usr/local/bin/micromamba
RUN apt-get update && apt-get install -y --no-install-recommends bash ca-certificates git sudo busybox iproute2 util-linux procps nano curl build-essential ncurses-term openssh-client && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash fireproject \
    && echo 'fireproject ALL=(ALL) NOPASSWD:ALL' >/etc/sudoers.d/fireproject && chmod 0440 /etc/sudoers.d/fireproject \
    && mkdir -p /var/lib/fireproject/projects /var/lib/fireproject/state /home/fireproject/mamba \
    && ln -s /var/lib/fireproject/projects/workspace /home/fireproject/project \
    && chown -R fireproject:fireproject /var/lib/fireproject /home/fireproject \
    && micromamba --version
RUN --mount=from=package,source=/wheels,target=/wheels python -m venv /opt/fireproject-venv && /opt/fireproject-venv/bin/pip install --no-index --find-links=/wheels fireproject
RUN pip install --no-cache-dir pytest ruff numpy pandas scikit-learn httpx PyJWT joblib lz4 redis nats-py
COPY --chmod=755 deploy/guest-init /sbin/fireproject-init
COPY deploy/bashrc /etc/fireproject.bashrc

FROM python:3.12-slim-bookworm AS assets
ARG FC_VERSION=1.19.0
ARG FC_SHA256
ARG KERNEL_KEY
ARG KERNEL_SHA256
COPY deploy/fetch.py /fetch.py
RUN python /fetch.py
FROM debian:bookworm-slim AS archive
COPY --from=guest / /rootfs/
RUN tar --numeric-owner -C /rootfs -czf /guest.tar.gz .
FROM python:3.12-slim-bookworm AS runner
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 nftables e2fsprogs util-linux && rm -rf /var/lib/apt/lists/*
COPY --from=assets /assets/ /opt/fireproject-assets/
COPY --from=archive /guest.tar.gz /guest.tar.gz
COPY fireproject/__init__.py fireproject/version.py fireproject/health.py fireproject/vm_runner.py fireproject/vm_protocol.py fireproject/network.py /app/fireproject/
COPY --chmod=755 deploy/runner-init /runner-init
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["/runner-init"]

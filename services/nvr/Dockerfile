FROM python:3.12-slim@sha256:78387bc3881b8273120a12ebe6c1ab22b018ccc2c9adf565ae1ac9b536e184ea
# Optional Debian mirror, for hosts where deb.debian.org is unusably slow (one
# E2E host measured 21 KB/s there and 2.9 MB/s on mirrors.edge.kernel.org).
# Empty, the default, leaves the base image's sources untouched. When set, only
# the main archive moves. debian-security stays on deb.debian.org, because
# general mirrors do not carry it. Example:
#   APT_MIRROR=http://mirrors.edge.kernel.org/debian
ARG APT_MIRROR=""
RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i -E "s#https?://deb\.debian\.org/debian([[:space:]]|\$)#${APT_MIRROR}\1#" \
        /etc/apt/sources.list.d/debian.sources 2>/dev/null; \
      sed -i -E "s#https?://deb\.debian\.org/debian([[:space:]]|\$)#${APT_MIRROR}\1#" \
        /etc/apt/sources.list 2>/dev/null; \
    fi; true

# Install ffmpeg
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Create default storage directories
RUN mkdir -p /data/nvr/clips

EXPOSE 8009

ENTRYPOINT ["python", "main.py"]
CMD ["--config", "config/cameras.yaml", "--port", "8009"]

# Variphi frame broker.
#
# DELIBERATELY SMALL. This service decodes and differences; it runs no models,
# so it carries none of smartsearch's ~2.5 GB of torch and weights. Keeping it
# light is what makes it reasonable to put in front of two other services.
FROM python:3.12-slim@sha256:78387bc3881b8273120a12ebe6c1ab22b018ccc2c9adf565ae1ac9b536e184ea
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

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

# libGL and libglib are OpenCV's runtime deps even in the headless build.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --retries 10 --timeout 120 -r requirements.txt

# A build that cannot import its own dependencies is not a build.
RUN python -c "import fastapi, uvicorn, cv2, numpy, yaml, redis; \
print('image dependency check: ok')"

COPY . .
EXPOSE 8014
ENTRYPOINT ["python", "main.py"]
CMD ["--config", "config.yaml"]

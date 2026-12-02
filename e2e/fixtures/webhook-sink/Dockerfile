# stdlib only, like onvif-sim: nothing to drift, nothing to fetch on an
# air-gapped build host.
FROM python:3.11-slim@sha256:9534e5a8e315485d4061ed659af0fd78a284c015f9b73661b41d6bab25604534
COPY sink.py /sink.py
EXPOSE 8080/tcp
ENTRYPOINT ["python3", "-u", "/sink.py"]

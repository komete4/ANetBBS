ARG BASE_IMAGE
FROM ${BASE_IMAGE}
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod 755 /usr/sbin/policy-rc.d && \
    apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    clamav clamav-freshclam && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-dev.txt python-requirements-frozen.txt /build/
RUN python -m pip install --no-cache-dir -r /build/python-requirements-frozen.txt && \
    python -m pip install --no-cache-dir -c /build/python-requirements-frozen.txt -r /build/requirements.txt -r /build/requirements-dev.txt && \
    python -m pip check
WORKDIR /source/candidate
ENTRYPOINT []
CMD ["python"]

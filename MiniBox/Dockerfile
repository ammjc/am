FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        git \
        strace \
        stress-ng \
        iproute2 \
        busybox-static \
        libcap2 \
        util-linux \
        systemd \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /minibox
COPY . .

RUN python3 -m py_compile minibox.py minibox/*.py

CMD ["/bin/bash"]

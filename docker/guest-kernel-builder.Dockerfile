# Build tools only. This image is never installed in a member's guest.
FROM ubuntu:24.04@sha256:534baea6a22c03a63003dbc8dbe78fe34bc0d7e595d9a9dc9834884ff530eb55
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates \
    && apt-get --snapshot 20261030T000000Z update \
    && DEBIAN_FRONTEND=noninteractive apt-get --snapshot 20261030T000000Z install -y --no-install-recommends \
        python3 build-essential gcc-13 flex bison bc libelf-dev libssl-dev dwarves \
    && rm -rf /var/lib/apt/lists/*

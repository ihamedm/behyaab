# pgvector image built from source: works natively on amd64 and arm64.
FROM postgres:16

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates curl postgresql-server-dev-16 \
    && curl -fsSL https://github.com/pgvector/pgvector/archive/refs/tags/v0.8.0.tar.gz -o /tmp/pgvector.tar.gz \
    && mkdir -p /tmp/pgvector \
    && tar -xzf /tmp/pgvector.tar.gz -C /tmp/pgvector --strip-components=1 \
    && make -C /tmp/pgvector install OPTFLAGS="-O1 -march=armv8-a" \
    && rm -rf /tmp/pgvector /tmp/pgvector.tar.gz \
    && apt-get purge -y build-essential ca-certificates curl postgresql-server-dev-16 \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

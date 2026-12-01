FROM node:22-bookworm-slim AS node
FROM mcr.microsoft.com/playwright/python:v1.55.0-noble
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && apt-get update && apt-get install -y --no-install-recommends git build-essential ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY selfreview ./selfreview
RUN pip install --no-cache-dir .
RUN mkdir -p /data /repos && chown -R pwuser:pwuser /data
USER pwuser
ENV QA_DATA=/data QA_CONFIG=/config/config.json
EXPOSE 8765
ENTRYPOINT ["qa-selfreview"]
CMD ["--transport","http","--host","0.0.0.0"]

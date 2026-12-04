FROM alpine:3.20

COPY LICENSE.md /usr/share/licenses/pgeye/LICENSE.md

COPY dist/agents/linux-x86_64/pgeye-agent /usr/local/bin/pgeye-agent
RUN chmod +x /usr/local/bin/pgeye-agent

COPY docker/agent-entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh \
    && addgroup -g 10001 pgeye && adduser -D -u 10001 -G pgeye pgeye
USER pgeye
WORKDIR /home/pgeye

ENTRYPOINT ["/entrypoint.sh"]
CMD ["pgeye-agent", "--config", "/home/pgeye/pgeye-agent.toml"]

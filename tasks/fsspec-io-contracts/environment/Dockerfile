FROM ccr-2y3xupwh-pub.cnc.bj.baidubce.com/swe-agent-dev/swe-images-python-rebuild@sha256:a05cf6b290a5b02dd3533e39689bcbd074bcbffa422fc171deb7d63af4128c17
WORKDIR /app
COPY . /tmp/takehome-setup/
RUN bash /tmp/takehome-setup/setup.sh && rm -rf /tmp/takehome-setup
ENV PATH="/opt/fsspec-task/venv/bin:$PATH"

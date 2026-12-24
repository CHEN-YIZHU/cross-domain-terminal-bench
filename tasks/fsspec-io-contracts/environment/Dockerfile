FROM docker.io/library/python:3.12.12-bookworm@sha256:c0abd0758831ad99b7a29e0c1a875da9c4abb9a2e3f21e2eeb585dbcadfb6cd0
WORKDIR /app
COPY . /tmp/takehome-setup/
RUN bash /tmp/takehome-setup/setup.sh && rm -rf /tmp/takehome-setup
ENV PATH="/opt/fsspec-task/venv/bin:$PATH"

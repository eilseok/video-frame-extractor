# Video Frame Extractor — Apify Actor image.
# Base image ships Python 3.12 on Debian with the `myuser` account.
FROM apify/actor-python:3.12

# ffmpeg / ffprobe are installed from Debian packages and pinned by the base
# image's apt snapshot at build time. Rebuild the Actor to pick up updates.
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*
USER myuser

COPY --chown=myuser:myuser requirements.txt ./
RUN echo "Python version:" \
 && python --version \
 && echo "Pip version:" \
 && pip --version \
 && echo "Installing dependencies:" \
 && pip install --no-cache-dir -r requirements.txt \
 && echo "All installed Python packages:" \
 && pip freeze

COPY --chown=myuser:myuser . ./

RUN python -m compileall -q src/

CMD ["python", "-m", "src"]

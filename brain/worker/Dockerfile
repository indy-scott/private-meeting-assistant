FROM python:3.12-slim

# libsndfile is required by soundfile/audio decoding.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libsndfile1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/worker

# Stable heavy dependency first, in its own layer: survives requirements churn
# so app-dep changes don't re-download torch.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch

# App dependencies (see requirements.txt for the av pin rationale).
COPY worker/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# resemblyzer without its heavy optional deps (tensorboard, matplotlib, ...);
# its runtime imports are covered by requirements.txt + torch above.
RUN pip install --no-cache-dir --no-deps resemblyzer

# Shared schema module (single source of truth with the app container).
COPY app/db.py ./db.py
COPY worker/ .

CMD ["python", "pipeline.py"]

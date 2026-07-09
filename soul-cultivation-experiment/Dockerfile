# Docker sandbox for safe code execution
FROM python:3.11-slim

# Install system deps for pylint, bandit, radon, pydocstyle
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /sandbox

# Python evaluation tools
RUN pip install --no-cache-dir \
    pylint==3.2.2 \
    pydocstyle==6.3.0 \
    radon==6.0.1 \
    bandit==1.7.8 \
    pytest==8.2.0

# Non-root user for safety
RUN useradd -m -u 1000 sandbox && chown -R sandbox:sandbox /sandbox
USER sandbox

# Default timeout for code execution (seconds)
ENV EXEC_TIMEOUT=30

ENTRYPOINT ["python", "-c"]
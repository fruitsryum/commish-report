FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1

RUN useradd --create-home --uid 1000 commish
WORKDIR /app

COPY pyproject.toml README.md ./
COPY commish ./commish
RUN pip install .

USER commish
VOLUME ["/app/data"]
ENV DATA_DIR=/app/data

ENTRYPOINT ["python", "-m", "commish"]
CMD ["bot"]

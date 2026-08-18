FROM python:3.10-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client bash \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /work
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

CMD ["python", "--version"]

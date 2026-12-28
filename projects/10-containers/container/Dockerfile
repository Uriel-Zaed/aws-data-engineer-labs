# Docker Hub limits anonymous downloads, so this is its official Python image from Amazon's registry.
FROM public.ecr.aws/docker/library/python:3.13-slim

WORKDIR /app

# Each line becomes a layer. The slow one comes first, so changing the code does not repeat it.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY clean_orders.py job.py ./

ENV PYTHONUNBUFFERED=1
USER 1000
ENTRYPOINT ["python", "job.py"]
